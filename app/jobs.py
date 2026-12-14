"""Transactional job outbox, result coordinator and retention scheduler (C-7)."""

import json
import logging
import threading
from datetime import datetime, timezone
from uuid import UUID

from jsonschema import ValidationError
from sqlalchemy import text

from app import db
from app.contracts import validator
from app.jobs_protocol import (
    DAILY, REPORTS, REPLAY_SECONDS, ROUTES, STAGES, Delivery, broker, event_for, events_key, fingerprint, read_events,
    retry_seconds, route, wire,
)


log = logging.getLogger(__name__)
TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED"}
_LOSS_PREFIX = "librarian:undelivered:"

# Moving a rejected stream entry to an absolute daily count is one Valkey
# operation. A DB outage or a lost reply cannot count the same entry twice.
_REJECT_REPORT = """
if redis.call('XDEL', KEYS[1], ARGV[1]) == 0 then return 0 end
local previous = math.max(tonumber(redis.call('GET', KEYS[2]) or 0), tonumber(ARGV[2]))
redis.call('SET', KEYS[2], previous + 1)
redis.call('SADD', KEYS[3], ARGV[3])
return 1
"""
_SYNCED_LOSS = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  redis.call('SREM', KEYS[2], ARGV[2])
  redis.call('EXPIRE', KEYS[1], 15552000)
end
"""


def _reject_report(conn, cursor):
    day = datetime.now(timezone.utc).date()
    stored = conn.execute(text("""
        SELECT value FROM metrics_counters WHERE day=:day AND name='undelivered_events'
    """), {"day": day}).scalar() or 0
    broker().eval(_REJECT_REPORT, 3, REPORTS, _LOSS_PREFIX + day.isoformat(), _LOSS_PREFIX + "pending",
                  cursor, stored, day.isoformat())


def _sync_losses():
    # Publish absolute counts. If PostgreSQL commits before the Valkey ack, the
    # next pass writes the same value. A newer loss keeps the bucket pending.
    r = broker()
    for day in r.smembers(_LOSS_PREFIX + "pending"):
        key = _LOSS_PREFIX + day
        value = r.get(key)
        if value is None:
            continue
        with db.tx() as conn:
            conn.execute(text("""
                INSERT INTO metrics_counters(name,day,value,updated_at)
                VALUES ('undelivered_events', CAST(:day AS date), :value, now())
                ON CONFLICT (name,day) DO UPDATE SET
                    value=GREATEST(metrics_counters.value,excluded.value),updated_at=now()
            """), {"day": day, "value": int(value)})
        r.eval(_SYNCED_LOSS, 2, key, _LOSS_PREFIX + "pending", value, day)


class DuplicateJob(ValueError):
    """A job already owns the idempotency key; the caller's transaction remains usable."""


def enqueue(conn, job_type, idempotency_key, *, kb_id=None, document_id=None, payload=None):
    job_id = db.uuid7()
    data = Delivery(id=job_id, type=job_type, kb_id=kb_id, document_id=document_id,
                    retries=0, payload={} if payload is None else payload, idempotency_key=idempotency_key)
    values = data.model_dump(mode="json")
    public = {k: v for k, v in values.items() if k != "id"}
    public.update(status="QUEUED", max_retries=3, priority=ROUTES[job_type][1],
                  run_after=datetime.now(timezone.utc).isoformat())
    validator("job").validate(public)
    row = conn.execute(text("""
        INSERT INTO jobs(id,type,kb_id,document_id,payload,idempotency_key,priority,status,run_after,created_at)
        VALUES (:id,:type,:kb_id,:document_id,CAST(:payload AS jsonb),:idempotency_key,:priority,'QUEUED',now(),now())
        ON CONFLICT (idempotency_key) DO NOTHING RETURNING id
    """), {**values, "priority": public["priority"], "payload": wire(values["payload"])}).scalar_one_or_none()
    if row is None:
        raise DuplicateJob(idempotency_key)
    return row


def reactivate_conversion(conn, idempotency_key, *, kb_id, document_id, payload):
    """A scanner verified that previously seen bytes returned after an intervening version."""
    data = Delivery(id=db.uuid7(), type="CONVERT_FILE", kb_id=kb_id, document_id=document_id,
                    payload=payload, idempotency_key=idempotency_key, retries=0)
    return conn.execute(text("""
        UPDATE jobs SET id=:id, payload=CAST(:payload AS jsonb), status='QUEUED', retries=0,
            run_after=now(), created_at=now(), started_at=NULL, finished_at=NULL, error=NULL, progress=NULL
        WHERE idempotency_key=:idempotency_key AND type='CONVERT_FILE' AND kb_id=:kb_id
          AND document_id=:document_id AND status IN ('SUCCEEDED','FAILED','CANCELLED')
        RETURNING id
    """), {**data.model_dump(), "payload": wire(payload)}).scalar_one_or_none()


def _tick(day):
    with db.tx() as conn:
        for kind in DAILY:
            try:
                enqueue(conn, kind, f"cleanup:{kind[8:].lower()}:{day.isoformat()}")
            except DuplicateJob:
                continue


def _sample_queue():
    with db.tx() as conn:
        conn.execute(text("""
            INSERT INTO metrics_counters(name, day, value, updated_at)
            SELECT gauge.name, (now() AT TIME ZONE 'UTC')::date,
                (SELECT count(*) FROM jobs WHERE status=gauge.status), now()
            FROM (VALUES ('queue_depth','QUEUED'), ('jobs_active','RUNNING')) AS gauge(name,status)
            ON CONFLICT (name,day) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at
        """))


def _recover_expired():
    # The report stream is durable and drained first. An unavoidable resend after
    # a coordinator/broker crash is fenced by attempt number and the worker grant.
    with db.tx() as conn:
        conn.execute(text("""
            UPDATE jobs SET status='QUEUED',run_after=now() WHERE status='RUNNING' AND run_after<=now()
        """))
        # An orphan has no remaining KB page from which an administrator could
        # retry. Keep its checkpoint across an extended search/storage outage.
        conn.execute(text("""
            UPDATE jobs SET status='QUEUED',run_after=now(),started_at=NULL,finished_at=NULL
            WHERE type='CLEANUP_INDEX_ORPHANS' AND status='FAILED'
              AND finished_at < now()-interval '15 minutes'
        """))


_PICK = text("""
    SELECT j.* FROM jobs j WHERE j.status='QUEUED' AND j.run_after<=now()
      AND j.type NOT IN ('CLEANUP_HISTORY','CLEANUP_AUDIT','CLEANUP_JOBS','CLEANUP_ERRORS','CLEANUP_METRICS')
      AND NOT (j.type='REINDEX_KB' AND j.payload @> '{"deferred": true}' AND EXISTS(
        SELECT 1 FROM jobs other WHERE other.kb_id=j.kb_id AND other.id<>j.id
          AND ((other.status IN ('QUEUED','RUNNING')
                AND other.type IN ('SCAN_KB','CONVERT_FILE','REPROCESS_FILE','INDEX_KB'))
               OR (other.type='REINDEX_KB' AND (other.status='RUNNING'
                   OR (other.status='QUEUED' AND NOT other.payload @> '{"deferred": true}'))))))
    ORDER BY j.priority,j.run_after,j.created_at LIMIT 1 FOR UPDATE OF j SKIP LOCKED
""")


def _dispatch_one():
    from app.jobs_worker import execute
    with db.tx() as conn:
        job = conn.execute(_PICK).mappings().first()
        if not job:
            return False
        # Reserve briefly, then publish outside the database transaction. A crash
        # between these steps cannot strand the outbox row.
        conn.execute(text("UPDATE jobs SET run_after=now()+interval '30 seconds' WHERE id=:id"), {"id": job["id"]})
    data = {field: job[field] for field in Delivery.model_fields}
    args = Delivery.model_validate(data).model_dump(mode="json")
    phase = route(job)
    execute.apply_async(args=(args, phase), task_id=str(job["id"]), queue=phase,
                        priority=job["priority"], retry=False)
    with db.tx() as conn:
        conn.execute(text("""
            UPDATE jobs SET run_after=now()+interval '1 hour'
            WHERE id=:id AND status='QUEUED' AND retries=:retries AND payload=CAST(:payload AS jsonb)
        """), {"id": job["id"], "retries": job["retries"], "payload": wire(job["payload"])})
    return True


def _cleanup_one():
    from app.audit import cleanup_batch
    with db.tx() as conn:
        job = conn.execute(text("""
            SELECT id,type,retries FROM jobs WHERE type IN
              ('CLEANUP_HISTORY','CLEANUP_AUDIT','CLEANUP_JOBS','CLEANUP_ERRORS','CLEANUP_METRICS')
              AND status='QUEUED' AND run_after<=now()
            ORDER BY run_after,created_at LIMIT 1 FOR UPDATE SKIP LOCKED
        """)).mappings().first()
        if not job:
            return
        conn.execute(text("""
            UPDATE jobs SET status='RUNNING', started_at=coalesce(started_at,now()),
              run_after=now()+interval '1 minute' WHERE id=:id
        """), {"id": job["id"]})
    try:
        more = cleanup_batch(job["type"], batch_size=1000) == 1000
    except Exception as exc:
        with db.tx() as conn:
            _failed(conn, {**job, "max_retries": 3}, {"message": type(exc).__name__, "code": "FAILED"})
        return
    with db.tx() as conn:
        if more:
            conn.execute(text("UPDATE jobs SET status='QUEUED',run_after=now()+interval '0.1 seconds' WHERE id=:id"),
                         {"id": job["id"]})
        else:
            conn.execute(text("UPDATE jobs SET status='SUCCEEDED',finished_at=now() WHERE id=:id"),
                         {"id": job["id"]})


def _failed(conn, job, error):
    # Deterministic input failures will not change on a delayed retry.
    terminal = (job["retries"] >= job["max_retries"]
                or error["code"] in ("UNSUPPORTED", "PROTECTED", "CORRUPTED"))
    if terminal:
        conn.execute(text("UPDATE jobs SET status='FAILED',error=:error,finished_at=now() WHERE id=:id"),
                     {"id": job["id"], "error": error["message"][:1000]})
        from app.metrics import increment
        increment("jobs_failed", conn=conn)
    else:
        conn.execute(text("""
            UPDATE jobs SET status='QUEUED',retries=retries+1,error=:error,started_at=NULL,
              run_after=now()+make_interval(secs=>:delay) WHERE id=:id
        """), {"id": job["id"], "error": error["message"][:1000], "delay": retry_seconds(job["retries"])})
    return terminal


def _started(conn, job):
    from app.knowledge_pipeline import mark_running
    stages = []
    if job["status"] == "QUEUED" and job["type"] in STAGES:
        mark_running(conn, job)
        stages = [{"event": "kb.stage", "stage": STAGES[job["type"]]}]
    conn.execute(text("""
        UPDATE jobs SET status='RUNNING',started_at=coalesce(started_at,now()),run_after=now()+interval '1 hour'
        WHERE id=:id
    """), {"id": job["id"]})
    return stages


def _settle(conn, job, report):
    from app.knowledge_pipeline import apply_result
    from app.metrics import increment
    failure = report.get("error")
    if failure:
        if not _failed(conn, job, failure):
            return []
    elif job["type"] == "CLEANUP_INDEX_ORPHANS" and report["phase"] == "index":
        # The index worker cannot write the archive volume. Persist the checkpoint
        # before issuing the second half of the same idempotent cleanup.
        conn.execute(text("""
            UPDATE jobs SET payload=payload || '{"_results_pending": true}'::jsonb,
                status='QUEUED',run_after=now() WHERE id=:id
        """), {"id": job["id"]})
        return []
    else:
        conn.execute(text("UPDATE jobs SET status='SUCCEEDED',finished_at=now(),error=NULL WHERE id=:id"),
                     {"id": job["id"]})
    if job["type"] in ("CONVERT_FILE", "REPROCESS_FILE") and job["started_at"]:
        elapsed = max(0, (datetime.now(timezone.utc) - job["started_at"]).total_seconds())
        increment("convert_time_ms", int(1000 * elapsed), conn=conn)
    partials = apply_result(conn, job, report.get("result", {}), failure) or []
    for item in reversed(partials):
        if item.get("counters"):
            conn.execute(text("UPDATE jobs SET progress=CAST(:counts AS jsonb) WHERE id=:id"),
                         {"id": job["id"], "counts": wire(item["counters"])})
            break
    return partials


def _process(report_id, report):
    r = broker()
    staging = f"librarian:staged:{report_id}"
    grant = None
    with db.tx() as conn:
        # Match the KB manager's lock order on deletion/rescan. Re-read the job
        # after locking; a concurrent delete can detach its entity references.
        jid = UUID(report["id"])
        kb = conn.execute(text("SELECT kb_id FROM jobs WHERE id=:id"), {"id": jid}).scalar()
        if kb:
            conn.execute(text("SELECT id FROM knowledge_bases WHERE id=:kb FOR UPDATE"), {"kb": kb})
        row = conn.execute(text("SELECT * FROM jobs WHERE id=:id FOR UPDATE"),
                           {"id": jid}).mappings().first()
        valid = (row is not None and row["status"] not in TERMINAL and row["retries"] == report["retries"]
                 and route(row) == report["phase"])
        if report["kind"] == "started":
            if valid and report.get("fingerprint") != fingerprint(row):
                valid = False
                if row["status"] == "QUEUED":
                    conn.execute(text("UPDATE jobs SET run_after=now() WHERE id=:id"), {"id": jid})
            grant = "yes" if valid else "no"
        if valid:
            job = dict(row)
            if grant:
                partials = _started(conn, job)
            elif report["kind"] == "file":
                # The UI can replay file notifications for the lifetime of its
                # stream. Job outcomes and database updates have no such expiry.
                age = datetime.now(timezone.utc).timestamp() - int(report_id.split("-")[0]) / 1000
                if age > REPLAY_SECONDS and not r.exists(staging):
                    _reject_report(conn, report_id)
                    return
                partials = [{"event": "kb.file", "document_id": str(UUID(report["document_id"])),
                             "file_name": report.get("file_name"), "file_status": "indexed", "stage": "index",
                             **{key: report[key] for key in ("processed_files", "total_files") if key in report}}]
            else:
                partials = _settle(conn, job, report)
            events = [event_for(job, partial) for partial in partials if job["kb_id"]]
            for event in events:
                validator("job_progress").validate(json.loads(wire(event)))
            # Retain the events across a crash after database COMMIT and before
            # SSE publication. They and the incoming report disappear together.
            if events:
                r.set(staging, wire(events))
    staged = r.get(staging)
    pipe = r.pipeline(transaction=True)
    if staged:
        for event in json.loads(staged):
            key = events_key(event["kb_id"])
            pipe.xadd(key, {"event": wire(event)}, maxlen=4096, approximate=True)
            pipe.expire(key, REPLAY_SECONDS)
    if grant:
        key = f"librarian:grant:{UUID(report['token'])}"
        pipe.rpush(key, grant)
        pipe.expire(key, 20)
    pipe.delete(staging)
    pipe.xdel(REPORTS, report_id)
    pipe.execute()


def _reports(position=None):
    position = position if position is not None else ["-"]
    messages = broker().xrange(REPORTS, min=position[0], count=128)
    for cursor, entry in messages:
        try:
            message = json.loads(entry["data"])
            if message["kind"] not in {"started", "finished", "failure", "file"}:
                raise ValueError("Unknown report kind")
            UUID(message["id"])
            if message["phase"] not in ("convert", "index") or type(message["retries"]) is not int:
                raise ValueError("Invalid delivery")
            if message["kind"] == "finished" and not isinstance(message["result"], dict):
                raise ValueError("Invalid result")
            if message["kind"] == "failure":
                error = message["error"]
                if error["code"] not in {"FAILED", "UNSUPPORTED", "PROTECTED", "CORRUPTED", "TIMEOUT"}:
                    raise ValueError("Invalid error code")
                if not isinstance(error["message"], str):
                    raise ValueError("Invalid error message")
            if message["kind"] == "started":
                UUID(message["token"])
            if message["kind"] == "file":
                UUID(message["document_id"])
                if message.get("file_name") is not None and not isinstance(message["file_name"], str):
                    raise ValueError("Invalid file name")
                if "processed_files" in message or "total_files" in message:
                    done, total = message["processed_files"], message["total_files"]
                    if type(done) is not int or type(total) is not int or not 0 <= done <= total or total == 0:
                        raise ValueError("Invalid index progress")
        except (AttributeError, TypeError, KeyError, ValueError):
            log.warning("Malformed worker report discarded")
            with db.tx() as conn:
                _reject_report(conn, cursor)
            continue
        try:
            _process(cursor, message)
        except (ValueError, TypeError, KeyError, ValidationError):
            # A malformed success is a failed attempt, never an empty scan or
            # a partial update. The previous transaction has rolled back.
            if message["kind"] == "finished":
                _process(cursor, {**message, "kind": "failure", "error": {
                    "code": "FAILED", "message": "Некорректный отчёт исполнителя", "tool": "worker"}})
            else:
                raise
        finally:
            millis, number = cursor.split("-")
            position[0] = f"{millis}-{int(number) + 1}"
    if len(messages) < 128:
        position[0] = "-"
    _sync_losses()
    return len(messages)


class Scheduler:
    def __init__(self):
        self.stop_event = threading.Event()
        self.threads = []

    def _run(self, action, interval):
        while not self.stop_event.is_set():
            try:
                busy = action()
            except Exception as exc:
                # Retry committed rows. Do not print payloads, DSNs or credentials.
                log.warning("Job coordinator %s delayed (%s)", action.__name__, type(exc).__name__)
                self.stop_event.wait(2)
            else:
                self.stop_event.wait(0.01 if busy else interval)

    def start(self):
        last_day = None
        position = ["-"]

        def receive():
            return _reports(position)

        def maintenance():
            nonlocal last_day
            _recover_expired()
            today = datetime.now(timezone.utc).date()
            if last_day != today:
                _tick(today)
                last_day = today
            _sample_queue()

        for action, interval in ((receive, 0.15), (_dispatch_one, 0.4), (_cleanup_one, 0.5), (maintenance, 30)):
            thread = threading.Thread(target=self._run, args=(action, interval),
                                      name=f"jobs-{action.__name__}", daemon=True)
            thread.start()
            self.threads.append(thread)
        return self

    def stop(self):
        self.stop_event.set()
        for thread in self.threads:
            thread.join(timeout=2)


def start_scheduler():
    return Scheduler().start()
