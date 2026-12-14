"""Daily PostgreSQL counters shared by the API and trusted workers."""

import threading
from collections import Counter
from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app import db

_lock = threading.Lock()
_pending = Counter()
_increment = text("""
    INSERT INTO metrics_counters (name, day, value, updated_at)
    VALUES (:name, :day, :amount, now())
    ON CONFLICT (name, day) DO UPDATE SET
        value = metrics_counters.value + excluded.value, updated_at = now()
""")


def flush():
    with _lock:
        snapshot = dict(_pending)
        _pending.clear()
    if not snapshot:
        return
    try:
        with db.tx() as conn:
            conn.execute(_increment, [dict(name=k[0], day=k[1], amount=v) for k, v in snapshot.items()])
    except SQLAlchemyError:
        with _lock:
            _pending.update(snapshot)


def increment(name, amount=1, conn=None):
    day = datetime.now(timezone.utc).date()
    if conn is not None:
        conn.execute(_increment, dict(name=name, day=day, amount=amount))
        return
    with _lock:
        _pending[(name, day)] += amount
    flush()
