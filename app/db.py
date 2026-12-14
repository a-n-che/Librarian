"""PostgreSQL connections, deployment migrations and application-generated IDs."""
import math
import os
import secrets
import threading
import time
import uuid
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from app.errors import check_deadline, request_deadline, timeout_error

MAX_OFFSET = (1 << 63) - 1  # PostgreSQL LIMIT/OFFSET use signed bigint.
_id_lock = threading.Lock()
_last_ms = -1
_random_tail = 0


def _reset_id_state():
    # Reinitialize both the lock and the sequence when Celery forks a child.
    global _id_lock, _last_ms, _random_tail
    _id_lock = threading.Lock()
    _last_ms = -1
    _random_tail = 0


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_id_state)


def uuid7() -> uuid.UUID:
    """Generate an RFC 9562 UUIDv7, monotonically increasing within a process."""
    global _last_ms, _random_tail
    with _id_lock:
        ms = time.time_ns() // 1_000_000
        if ms > _last_ms:
            _last_ms = ms
            _random_tail = secrets.randbits(74)
        else:
            _random_tail += 1
            if _random_tail >= 1 << 74:
                _last_ms += 1
                _random_tail = secrets.randbits(74)
        value = ((_last_ms << 80) | (7 << 76) | ((_random_tail >> 62) << 64)
                 | (2 << 62) | (_random_tail & ((1 << 62) - 1)))
    return uuid.UUID(int=value)


def _apply_deadline(raw_connection):
    """Apply the *remaining* HTTP budget before each SQL command, including COMMIT."""
    deadline = request_deadline.get()
    if deadline is None:
        return
    check_deadline()
    # PostgreSQL stores an individual statement timeout as a signed int32 in ms.
    milliseconds = min(2_147_483_647, max(1, math.ceil((deadline - time.monotonic()) * 1000)))
    with raw_connection.cursor() as cursor:
        cursor.execute(
            "SELECT set_config('statement_timeout', %s, true), set_config('lock_timeout', %s, true)",
            (str(milliseconds), str(milliseconds)),
        )


def _before_statement(conn, cursor, statement, parameters, context, executemany):
    # SET LOCAL is transaction-scoped: returning this connection to its pool
    # cannot change timeouts for workers, migrations or subsequent requests.
    _apply_deadline(cursor.connection)


def is_timeout(exc):
    return getattr(getattr(exc, "orig", None), "sqlstate", None) in {"55P03", "57014"}


@lru_cache(maxsize=4)
def _engine(pid, url):
    # A Celery child must never check out sockets pooled by the parent process.
    parsed = make_url(url)
    if parsed.drivername in {"postgres", "postgresql"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    options = parsed.query.get("options", "")
    parsed = parsed.update_query_dict({"options": f"{options} -c timezone=UTC".strip()})
    result = create_engine(parsed, pool_pre_ping=True, hide_parameters=True,
                           connect_args={"connect_timeout": 5})
    event.listen(result, "before_cursor_execute", _before_statement)
    return result


def engine():
    return _engine(os.getpid(), os.environ["LIBRARIAN_DB_URL"])


@contextmanager
def tx():
    """Commit on success, roll back if the caller or the database raises."""
    check_deadline()
    try:
        with engine().begin() as conn:
            yield conn
            if request_deadline.get() is not None:
                _apply_deadline(conn.connection.driver_connection)
    except DBAPIError as exc:
        if request_deadline.get() is not None and is_timeout(exc):
            raise timeout_error() from exc
        raise


def migrate():
    """Serialize version inspection and all migrations inside one transaction."""
    from app.config import seed_initial_models
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "migrations"))
    migration_url = os.getenv("LIBRARIAN_MIGRATION_DB_URL")
    connection = _engine(os.getpid(), migration_url).begin() if migration_url else tx()
    with connection as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(7273819401440)"))
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
        seed_initial_models(conn)
