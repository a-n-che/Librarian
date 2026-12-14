"""Celery transport and worker entry points; database imports are limited to index work."""

import logging
import os
import socket
import threading
from pathlib import Path
from uuid import uuid4

from celery import Celery, signals
from celery.exceptions import Reject
from kombu.common import PREFETCH_COUNT_MAX
from redis.exceptions import RedisError

from app.jobs_protocol import Delivery, REPORTS, REPLAY_SECONDS, broker, fingerprint, redis_url, route, wire


log = logging.getLogger(__name__)
celery_app = Celery("librarian", broker=redis_url())
celery_app.conf.update(
    accept_content=["json"], task_serializer="json", task_ignore_result=True,
    task_acks_late=True, task_reject_on_worker_lost=True, worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True, timezone="UTC",
    broker_transport_options={"visibility_timeout": 3600, "priority_steps": list(range(10)),
                              "queue_order_strategy": "priority", "socket_connect_timeout": 3,
                              "socket_timeout": 5},
)

# The broker's visibility timeout handles a dead process. These short-lived
# markers additionally suppress concurrent deliveries and coordinate file removal.
_TAKE = """
local t = tonumber(redis.call('TIME')[1])
redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', t)
if redis.call('ZCARD', KEYS[2]) >= tonumber(ARGV[3]) then return 0 end
if not redis.call('SET', KEYS[1], ARGV[1], 'NX', 'EX', 90) then return 0 end
redis.call('ZADD', KEYS[2], t+90, ARGV[1])
redis.call('ZADD', KEYS[3], t+90, ARGV[2])
return 1
"""
_RENEW = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
local t = tonumber(redis.call('TIME')[1])
redis.call('EXPIRE', KEYS[1], 90)
redis.call('ZADD', KEYS[2], t+90, ARGV[1])
redis.call('ZADD', KEYS[3], t+90, ARGV[2])
return 1
"""
_RELEASE = """
if redis.call('GET', KEYS[1]) == ARGV[1] then redis.call('DEL', KEYS[1]) end
redis.call('ZREM', KEYS[2], ARGV[1])
redis.call('ZREM', KEYS[3], ARGV[2])
return 1
"""


def _host_key(role):
    return f"librarian:slots:{role}:{socket.gethostname()}"


def _heartbeat(role, stop):
    while not stop.is_set():
        try:
            r = broker()
            now = int(r.time()[0])
            active = r.zcount(_host_key(role), now + 1, "+inf")
            r.set(f"heartbeat:{role}:{socket.gethostname()}", wire({"ts": now, "active": active}), ex=30)
        except RedisError:
            log.warning("Worker heartbeat delayed")
        stop.wait(10)


_shutdown = threading.Event()


def _warm_index_embedding(stop):
    from app import config, db, models
    from sqlalchemy.exc import SQLAlchemyError

    while not stop.is_set():
        try:
            # Reading inside the transaction bypasses settings' offline fallback.
            # It must not start loading a large default model during DB startup.
            with db.tx() as conn:
                options = config.settings(conn)
        except SQLAlchemyError:
            stop.wait(5)
            continue
        if options["models.embedding.mode"] == "off":
            return
        models.warmup(options, kinds=("embedding",))
        if models.health("embedding", options)["state"] == "ok":
            return
        stop.wait(60)


@signals.worker_process_init.connect
def _start_index_warmup(**_):
    if os.environ.get("LIBRARIAN_WORKER_ROLE") == "index":
        # Load inside the actual forked process. The parent never retains a
        # second model, and the Celery child-start signal returns immediately.
        threading.Thread(target=_warm_index_embedding, args=(_shutdown,),
                         name="index-embedding-warmup", daemon=True).start()


@signals.worker_ready.connect
def _ready(**_):
    role = os.environ.get("LIBRARIAN_WORKER_ROLE")
    if role in ("index", "convert"):
        threading.Thread(target=_heartbeat, args=(role, _shutdown), daemon=True).start()


@signals.worker_shutdown.connect
@signals.worker_process_shutdown.connect
def _stopping(**_):
    _shutdown.set()


class Busy(Exception):
    """Capacity, broker or coordinator temporarily unavailable."""


def _cgroup_value(*paths):
    for path in paths:
        try:
            return Path(path).read_text(encoding="ascii").strip()
        except OSError:
            continue
    return ""


def _cpu_slots():
    """CPU capacity actually assigned to this replica, including fractional Docker quotas."""
    affinity = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count()
    slots = max(1, affinity or 1)
    quota = _cgroup_value("/sys/fs/cgroup/cpu.max").split()
    if not quota:
        quota = [_cgroup_value(f"/sys/fs/cgroup/cpu/cpu.cfs_{name}_us",
                               f"/sys/fs/cgroup/cpu,cpuacct/cpu.cfs_{name}_us") for name in ("quota", "period")]
    if len(quota) == 2 and all(value.isdecimal() and int(value) > 0 for value in quota):
        amount, period = map(int, quota)
        slots = min(slots, (amount + period - 1) // period)
    return slots


def _pid_limit():
    value = _cgroup_value("/sys/fs/cgroup/pids.max", "/sys/fs/cgroup/pids/pids.max")
    return int(value) if value.isdecimal() else None


def _convert_slots(job):
    requested = job["payload"].get("settings_snapshot", {}).get("pipeline.concurrency", 2)
    if type(requested) is not int or requested < 0:
        raise ValueError("Invalid conversion concurrency")
    # Zero removes the administrator's cap. Let the CPU allocation choose safe
    # parallelism for CPU-intensive OCR. Positive values permit explicit oversubscription.
    slots = min(requested or _cpu_slots(), PREFETCH_COUNT_MAX)
    pids = _pid_limit()
    if pids is not None:
        # A converting file needs at least one Celery child and its isolated parser.
        slots = min(slots, max(1, (pids - 1) // 2))
    return slots


@signals.task_received.connect
def _size_convert_pool(sender, request, **_):
    # This signal runs in the consumer parent, before Celery reserves the task.
    if os.environ.get("LIBRARIAN_WORKER_ROLE") != "convert" or request.name != "librarian.execute":
        return
    scaler = sender.controller.autoscaler
    if scaler is None or len(request.args) != 2 or request.args[1] != "convert":
        return
    try:
        allowed = _convert_slots(request.args[0])
    except (AttributeError, TypeError, KeyError, ValueError):
        return  # The execution task handles malformed envelopes.
    # Reserve capacity for this delivery and the next one. An enormous configured
    # number with a single waiting file must not fork a matching number of children.
    target = min(allowed, scaler.qty + 2)
    if target > scaler.processes:
        pids = _pid_limit()
        used = _cgroup_value("/sys/fs/cgroup/pids.current", "/sys/fs/cgroup/pids/pids.current")
        if pids is not None and used.isdecimal():
            target = min(target, scaler.processes + max(0, pids - int(used)) // 2)
    if target != scaler.max_concurrency:
        scaler.update(max=target)


class Activity:
    def __init__(self, job, role, token):
        self.token = token
        self.role = role
        self.member = f"{job['document_id'] or '-'}:{token}"
        self.kb = job["kb_id"] or job["payload"].get("orphan_kb")
        self.keys = [f"librarian:working:{job['id']}:{job['retries']}:{role}", _host_key(role),
                     f"librarian:active:{self.kb}"]
        self.limit = _convert_slots(job) if role == "convert" else 1
        self.stop = threading.Event()

    def _renew(self):
        while not self.stop.wait(10):
            try:
                if not broker().eval(_RENEW, 3, *self.keys, self.token, self.member):
                    return
            except RedisError:
                log.warning("Worker activity refresh delayed")

    def __enter__(self):
        if not broker().eval(_TAKE, 3, *self.keys, self.token, self.member, self.limit):
            raise Busy
        self.thread = threading.Thread(target=self._renew, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join(timeout=1)
        try:
            broker().eval(_RELEASE, 3, *self.keys, self.token, self.member)
        except RedisError:
            # Expiring activity markers are recoverable. Preserve the outcome
            # (or the requeue request) when only the release packet fails.
            log.warning("Worker activity release delayed")

    def ensure_idle_for_delete(self, documents):
        r = broker()
        now = r.time()[0]
        matches = None if documents is None else {str(row["id"]) for row in documents}
        for member in r.zrangebyscore(self.keys[2], now + 1, "+inf"):
            if member != self.member and (matches is None or member.split(":", 1)[0] in matches):
                raise Busy


_PUBLISH_REPORT = """
if redis.call('EXISTS', KEYS[2]) == 1 then return 0 end
redis.call('XADD', KEYS[1], '*', 'data', ARGV[1])
redis.call('SET', KEYS[2], '1', 'EX', ARGV[2])
return 1
"""


def _report(job, phase, kind, **body):
    data = {"id": job["id"], "retries": job["retries"], "phase": phase, "kind": kind, **body}
    # Reuse the exact event even if the server committed XADD but the connection
    # dropped before its reply. Replaying index_kb instead would omit documents
    # already committed as INDEXED. Control grants remain unique per invocation.
    identity = (f"{job['id']}:{job['retries']}:{phase}:file:{body['document_id']}"
                if kind == "file" else str(uuid4()))
    key = "librarian:reported:" + identity
    encoded = wire(data)
    delay = 1
    while True:
        try:
            broker().eval(_PUBLISH_REPORT, 2, REPORTS, key, encoded, REPLAY_SECONDS)
            return
        except RedisError as exc:
            if _shutdown.wait(delay):
                # The original delivery is still unacknowledged. Return it to
                # the broker, rather than acknowledging an unsent replacement.
                raise Reject("Pending worker report", requeue=True) from exc
            delay = min(delay * 2, 10)


def _authorized(job, phase, token):
    _report(job, phase, "started", token=token, fingerprint=fingerprint(job))
    # A late delivery for a deleted KB, previous attempt or cancelled job must
    # never touch files. The isolated converter obtains this decision via Valkey.
    key = f"librarian:grant:{token}"
    reply = broker().blpop(key, timeout=10)
    if not reply:
        raise Busy
    return reply[1] == "yes"


def _run(job, phase, activity):
    kind, payload = job["type"], job["payload"]
    if kind == "CLEANUP_INDEX_ORPHANS":
        docs = payload.get("orphan_documents")
        kb = payload["orphan_kb"]
        activity.ensure_idle_for_delete(docs)
        if phase == "convert":
            from app.conversion import delete_results
            delete_results(kb, docs)
        else:
            from app.indexing import delete_records
            if docs is None:
                delete_records(kb_id=kb)
            else:
                for doc in docs:
                    delete_records(kb_id=kb, document_id=doc["id"])
        return {}
    if kind == "SCAN_KB":
        from app.knowledge_files import scan_source
        return scan_source(job)
    if kind in ("CONVERT_FILE", "REPROCESS_FILE"):
        from app.conversion import convert_file
        snapshot = dict(payload["settings_snapshot"])
        if "indexing_settings" in payload:
            snapshot["indexing_settings"] = payload["indexing_settings"]
        return convert_file(kb_id=job["kb_id"], document_id=job["document_id"],
                            kb_source=payload["kb_source"], source_path=payload["source_path"],
                            settings_snapshot=snapshot,
                            checksum=payload.get("checksum") if kind == "CONVERT_FILE" else None)
    from app.indexing import index_kb

    def indexed(done, total, document_id=None, file_name=None):
        if document_id:
            _report(job, phase, "file", document_id=str(document_id), file_name=file_name,
                    processed_files=done, total_files=total)

    return index_kb(job["kb_id"], progress=indexed, reindex=kind == "REINDEX_KB",
                    pipeline_snapshot=payload.get("settings_snapshot"))


@celery_app.task(name="librarian.execute", bind=True, max_retries=None)
def execute(self, data, phase):
    job = Delivery.model_validate(data).model_dump(mode="json")
    if phase != route(job) or phase != os.environ.get("LIBRARIAN_WORKER_ROLE"):
        raise ValueError("Mismatched worker role")
    token = str(uuid4())
    try:
        with Activity(job, phase, token) as activity:
            if not _authorized(job, phase, token):
                return
            try:
                result = _run(job, phase, activity)
            except (Busy, RedisError, Reject):
                raise
            except Exception as exc:
                code = getattr(exc, "code", "FAILED")
                tool = getattr(exc, "tool", None)
                if code not in {"TIMEOUT", "UNSUPPORTED", "PROTECTED", "CORRUPTED", "FAILED"}:
                    code = "FAILED"
                message = str(exc)[:1000] if tool or isinstance(exc, OSError) else type(exc).__name__
                _report(job, phase, "failure", error={"code": code, "message": message, "tool": tool})
            else:
                _report(job, phase, "finished", result=result or {})
    except (Busy, RedisError) as exc:
        # Infrastructure retries do not count against a file's retry budget.
        raise self.retry(exc=exc, countdown=5)


def worker_main(role):
    os.environ["LIBRARIAN_WORKER_ROLE"] = role
    options = ["worker", "--loglevel=INFO", "--queues", role, "--hostname", "celery@%h"]
    if role == "convert":
        options.extend(["--autoscale", "2,1"])
    else:
        options.extend(["--concurrency", "1"])
    celery_app.worker_main(options)
