"""Queue protocol, replay, retry and end-to-end worker checks."""

import os
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app import db, jobs, jobs_protocol as protocol


def test_protocol_and_routing():
    kb, doc = uuid4(), uuid4()
    base = dict(id=uuid4(), type="CONVERT_FILE", kb_id=kb, document_id=doc,
                retries=0, payload={"settings_snapshot": {}}, idempotency_key="test")
    assert protocol.Delivery(**base).model_dump(mode="json")["kb_id"] == str(kb)
    for changed in ({"type": "UNKNOWN"}, {"document_id": None}, {"kb_id": None},
                    {"payload": {}}, {"payload": {"kb_id": str(kb), "settings_snapshot": {}}},
                    {"type": "CLEANUP_JOBS"}):
        with pytest.raises(ValidationError):
            protocol.Delivery.model_validate({**base, **changed})
    assert len(protocol.ROUTES) == 11
    assert [protocol.retry_seconds(i) for i in range(3)] == [30, 60, 120]
    orphan = {"type": "CLEANUP_INDEX_ORPHANS", "payload": {}}
    assert protocol.route(orphan) == "index"
    orphan["payload"]["_results_pending"] = True
    assert protocol.route(orphan) == "convert"
    with pytest.raises(ValueError):
        jobs.read_events(kb, last_id="invalid")


def test_converter_start_never_imports_model_gateway():
    subprocess.run([sys.executable, "-c",
                    "import sys; from app.jobs_worker import _start_index_warmup; "
                    "_start_index_warmup(); "
                    "assert not {'app.models','torch','transformers'}.intersection(sys.modules)"],
                   env={**os.environ, "LIBRARIAN_WORKER_ROLE": "convert"}, check=True)


def test_index_warmup_waits_for_db_and_loads_embedding_only(monkeypatch):
    from sqlalchemy.exc import OperationalError
    from app import config, jobs_worker, models

    attempts = []
    warmed = []
    conn = object()
    options = {"models.embedding.mode": "local"}

    @contextmanager
    def tx():
        attempts.append(1)
        if len(attempts) == 1:
            raise OperationalError("test unavailable", {}, None)
        yield conn

    class Stop:
        def is_set(self):
            return False

        def wait(self, seconds):
            assert seconds == 5

    monkeypatch.setattr(db, "tx", tx)
    monkeypatch.setattr(config, "settings", lambda connection: options if connection is conn else {})
    monkeypatch.setattr(models, "warmup", lambda values, *, kinds: warmed.append((values, kinds)))
    monkeypatch.setattr(models, "health", lambda *_: {"state": "ok"})
    jobs_worker._warm_index_embedding(Stop())
    assert len(attempts) == 2 and warmed == [(options, ("embedding",))]


@pytest.fixture
def database(monkeypatch):
    url = os.getenv("LIBRARIAN_TEST_DB_URL")
    if not url:
        pytest.skip("Set LIBRARIAN_TEST_DB_URL for isolated PostgreSQL integration tests")
    base = make_url(url).set(drivername="postgresql+psycopg")
    database = create_engine(base)
    schema = "jobs_test_" + uuid4().hex
    scoped = base.update_query_dict({"options": f"-csearch_path={schema}"})
    with database.begin() as conn:
        conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
    monkeypatch.setenv("LIBRARIAN_DB_URL", scoped.render_as_string(hide_password=False))
    try:
        db.migrate()
        yield
    finally:
        db.engine().dispose()
        with database.begin() as conn:
            conn.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")
        database.dispose()


@pytest.fixture
def live_queue(database, monkeypatch):
    # This URL must point to a dedicated Redis logical DB with no other scheduler.
    url = os.getenv("LIBRARIAN_TEST_VALKEY_URL")
    if not url:
        pytest.skip("Set LIBRARIAN_TEST_VALKEY_URL to a dedicated Redis database")
    from app.jobs_worker import celery_app
    monkeypatch.setenv("LIBRARIAN_VALKEY_URL", url)
    original = celery_app.conf.broker_url
    celery_app.conf.broker_url = url
    protocol.broker.cache_clear()
    try:
        yield protocol.broker()
    finally:
        celery_app.conf.broker_url = original
        protocol.broker.cache_clear()


def test_idempotency_retention_and_rollback(database):
    date = datetime.now(timezone.utc).date()
    jobs._tick(date)
    jobs._tick(date)
    with db.tx() as conn:
        assert conn.exec_driver_sql("SELECT count(*) FROM jobs").scalar() == 5
        with pytest.raises(jobs.DuplicateJob):
            jobs.enqueue(conn, "CLEANUP_AUDIT", f"cleanup:audit:{date}")
        assert conn.exec_driver_sql("SELECT 1").scalar() == 1
    for _ in range(5):
        jobs._cleanup_one()
    with db.tx() as conn:
        assert conn.exec_driver_sql("SELECT count(*) FROM jobs WHERE status='SUCCEEDED'").scalar() == 5
    with pytest.raises(RuntimeError), db.tx() as conn:
        jobs.enqueue(conn, "CLEANUP_AUDIT", "rollback")
        raise RuntimeError("roll back the business operation")
    with db.tx() as conn:
        assert not conn.exec_driver_sql("SELECT 1 FROM jobs WHERE idempotency_key='rollback'").scalar()


def _kb_and_job():
    with db.tx() as conn:
        kb = db.uuid7()
        conn.execute(text("""
            INSERT INTO knowledge_bases(id,name,description,source_kind,source_path,status,indexing_settings,
                                         created_at,updated_at)
            VALUES (:id,:name,'test','SUBFOLDER','source','IN_QUEUE','{}',now(),now())
        """), {"id": kb, "name": str(kb)})
        jid = jobs.enqueue(conn, "SCAN_KB", f"scan:kb:{kb}:run:1", kb_id=kb,
                           payload={"settings_snapshot": {}, "run": "1", "kb_source": "source"})
    return kb, jid


def test_index_file_progress_reaches_sse_and_older_workers_still_work(live_queue, monkeypatch):
    from app import indexing, jobs_worker
    stream = "test:reports:" + uuid4().hex
    monkeypatch.setattr(jobs_worker, "REPORTS", stream)
    monkeypatch.setattr(jobs, "REPORTS", stream)
    monkeypatch.setattr(jobs, "_LOSS_PREFIX", "test:loss:" + uuid4().hex + ":")
    kb, _ = _kb_and_job()
    with db.tx() as conn:
        jid = jobs.enqueue(conn, "INDEX_KB", f"index:{kb}", kb_id=kb, payload={"settings_snapshot": {}, "run": "1"})
    delivery = {"id": str(jid), "kb_id": str(kb), "type": "INDEX_KB", "retries": 0, "payload": {}}
    doc = str(uuid4())
    def index(_kb, *, progress, **kwargs):
        progress(3, 8, doc, "отчёт.md")
        return {}
    monkeypatch.setattr(indexing, "index_kb", index)
    jobs_worker._run(delivery, "index", None)
    base = {"id": str(jid), "retries": 0, "phase": "index", "kind": "file",
            "document_id": doc, "file_name": "old.md", "unknown_private_field": "not forwarded"}
    for pair in ({"processed_files": 9, "total_files": 8}, {"processed_files": True, "total_files": 8},
                 {"processed_files": 3}, {}):
        live_queue.xadd(stream, {"data": protocol.wire({**base, **pair})})
    jobs._reports()
    events = [event for _, event in jobs.read_events(kb, block_ms=0)]
    assert len(events) == 2 and events[0]["document_id"] == doc
    assert (events[0]["processed_files"], events[0]["total_files"]) == (3, 8)
    assert "processed_files" not in events[1] and "unknown_private_field" not in events[1]


def test_broker_unavailable_leaves_durable_outbox(database, monkeypatch):
    from app.jobs_worker import execute
    kb, jid = _kb_and_job()

    def unavailable(**_):
        raise ConnectionError("test broker outage")

    monkeypatch.setattr(execute, "apply_async", unavailable)
    with pytest.raises(ConnectionError):
        jobs._dispatch_one()
    with db.tx() as conn:
        assert conn.exec_driver_sql("SELECT status FROM jobs").scalar() == "QUEUED"
        conn.exec_driver_sql("UPDATE jobs SET run_after=now()")
    delivered = []
    monkeypatch.setattr(execute, "apply_async", lambda **kwargs: delivered.append(kwargs))
    assert jobs._dispatch_one()
    assert len(delivered) == 1 and delivered[0]["task_id"] == str(jid)
    assert delivered[0]["args"][0]["kb_id"] == str(kb) and delivered[0]["queue"] == "convert"
    assert not jobs._dispatch_one()


def test_orphan_cleanup_checkpoint_and_outage(live_queue):
    kb = str(uuid4())
    payload = {"orphan_kb": kb}
    with db.tx() as conn:
        jid = jobs.enqueue(conn, "CLEANUP_INDEX_ORPHANS", "cleanup:idx:" + kb, payload=payload)

    def finish(phase):
        report = dict(id=str(jid), retries=0, phase=phase, kind="finished", result={})
        cur = live_queue.xadd(protocol.REPORTS, {"data": protocol.wire(report)})
        jobs._process(cur, report)

    finish("index")
    finish("index")  # replayed external-index acknowledgement
    with db.tx() as conn:
        row = conn.exec_driver_sql("SELECT * FROM jobs").mappings().one()
        assert protocol.route(row) == "convert" and row["status"] == "QUEUED"
        conn.exec_driver_sql("UPDATE jobs SET status='FAILED', finished_at=now()-interval '16 minutes'")
    jobs._recover_expired()
    with db.tx() as conn:
        row = conn.exec_driver_sql("SELECT * FROM jobs").mappings().one()
        assert protocol.route(row) == "convert" and row["status"] == "QUEUED"
    finish("convert")
    with db.tx() as conn:
        assert conn.exec_driver_sql("SELECT status FROM jobs").scalar() == "SUCCEEDED"


def test_stale_worker_grant_is_denied(live_queue):
    _, jid = _kb_and_job()
    report = dict(id=str(jid), retries=0, phase="convert", kind="started",
                  token=str(uuid4()), fingerprint="stale")
    cur = live_queue.xadd(protocol.REPORTS, {"data": protocol.wire(report)})
    jobs._process(cur, report)
    assert live_queue.lpop("librarian:grant:" + report["token"]) == "no"
    with db.tx() as conn:
        assert conn.exec_driver_sql("SELECT status FROM jobs").scalar() == "QUEUED"


def test_exact_report_is_retried_through_disconnect(live_queue, monkeypatch):
    from redis.exceptions import ConnectionError
    from app import jobs_worker

    stream = "test:reports:" + uuid4().hex
    monkeypatch.setattr(jobs_worker, "REPORTS", stream)
    job = {"id": str(uuid4()), "retries": 0}
    document = str(uuid4())
    original = live_queue.eval
    calls = []

    def flaky(*args):
        calls.append(args)
        if len(calls) == 1:
            raise ConnectionError("not sent")
        result = original(*args)
        if len(calls) == 2:
            raise ConnectionError("reply lost after XADD")
        return result

    monkeypatch.setattr(live_queue, "eval", flaky)
    monkeypatch.setattr(jobs_worker._shutdown, "wait", lambda timeout: False)
    jobs_worker._report(job, "index", "file", document_id=document, file_name="example.md")
    assert len(calls) == 3 and calls[0] == calls[1] == calls[2]
    assert live_queue.xlen(stream) == 1
    live_queue.delete(stream)


def test_undelivered_count_survives_db_and_ack_outages(live_queue, monkeypatch):
    from redis.exceptions import ConnectionError
    from sqlalchemy.exc import OperationalError

    stream = "test:reports:" + uuid4().hex
    monkeypatch.setattr(jobs, "REPORTS", stream)
    monkeypatch.setattr(jobs, "_LOSS_PREFIX", "test:loss:" + uuid4().hex + ":")
    bad = live_queue.xadd(stream, {"data": "{broken"})
    with monkeypatch.context() as patch:
        def unavailable():
            raise OperationalError("test db offline", {}, None)
        patch.setattr(db, "tx", unavailable)
        with pytest.raises(OperationalError):
            jobs._reports()
    assert live_queue.xlen(stream) == 1
    assert not live_queue.smembers(jobs._LOSS_PREFIX + "pending")

    # PostgreSQL commits the sample, then the Valkey acknowledgement is lost.
    with monkeypatch.context() as patch:
        original = live_queue.eval
        def before_ack(script, *args):
            if script == jobs._SYNCED_LOSS:
                raise ConnectionError("before ack")
            return original(script, *args)
        patch.setattr(live_queue, "eval", before_ack)
        with pytest.raises(ConnectionError):
            jobs._reports()
    with db.tx() as conn:
        jobs._reject_report(conn, bad)  # same misplaced stream acknowledgement
    jobs._sync_losses()
    jobs._sync_losses()
    assert live_queue.xlen(stream) == 0
    assert not live_queue.smembers(jobs._LOSS_PREFIX + "pending")
    with db.tx() as conn:
        assert conn.exec_driver_sql("SELECT value FROM metrics_counters WHERE name='undelivered_events'").scalar() == 1


def test_only_undelivered_progress_expires(live_queue, monkeypatch):
    stream = "test:reports:" + uuid4().hex
    monkeypatch.setattr(jobs, "REPORTS", stream)
    monkeypatch.setattr(jobs, "_LOSS_PREFIX", "test:loss:" + uuid4().hex + ":")
    kb, _ = _kb_and_job()
    with db.tx() as conn:
        jid = jobs.enqueue(conn, "INDEX_KB", f"index:kb:{kb}:run:1", kb_id=kb,
                           payload={"settings_snapshot": {}, "run": "1"})
    old = int((time.time() - protocol.REPLAY_SECONDS - 60) * 1000)
    msg = {"id": str(jid), "kind": "file", "retries": 0, "phase": "index", "document_id": str(uuid4())}
    live_queue.xadd(stream, {"data": protocol.wire(msg)}, id=f"{old}-0")
    # An old job outcome still updates PostgreSQL and emits the final UI event.
    live_queue.xadd(stream, {"data": protocol.wire({**msg, "kind": "finished", "result": {}})},
                    id=f"{old}-1")
    jobs._reports()
    assert [event["event"] for _, event in jobs.read_events(kb, block_ms=0)] == ["kb.done"]
    with db.tx() as conn:
        assert conn.execute(text("SELECT status FROM jobs WHERE id=:id"), {"id": jid}).scalar() == "SUCCEEDED"
        assert conn.exec_driver_sql("SELECT value FROM metrics_counters WHERE name='undelivered_events'").scalar() == 1


def test_retries_and_replayed_reports(live_queue):
    kb, jid = _kb_and_job()
    base = {"id": str(jid), "phase": "convert", "kind": "failure",
            "error": {"code": "FAILED", "message": "test input unavailable", "tool": "scan"}}
    for attempt in range(4):
        msg = {**base, "retries": attempt}
        for _ in range(2):
            cursor = live_queue.xadd(protocol.REPORTS, {"data": protocol.wire(msg)})
            jobs._process(cursor, msg)
        with db.tx() as conn:
            row = conn.exec_driver_sql("SELECT *,extract(epoch FROM run_after-now()) delay FROM jobs").mappings().one()
            if attempt < 3:
                assert row["status"] == "QUEUED" and row["retries"] == attempt + 1
                assert abs(float(row["delay"]) - protocol.retry_seconds(attempt)) < 3
            else:
                assert row["status"] == "FAILED" and row["finished_at"]
                assert conn.exec_driver_sql("SELECT count(*) FROM pipeline_errors").scalar() == 1
    events = jobs.read_events(kb, block_ms=0)
    assert [e["event"] for _, e in events] == ["kb.done"]
    assert not jobs.read_events(kb, events[-1][0], block_ms=0)


@pytest.mark.parametrize(("filename", "document_status", "job_status"), [
    ("handbook.md", "CONVERTED", "SUCCEEDED"),
    ("legacy.xls", "SKIPPED", "FAILED"),
])
def test_true_celery_conversion_and_sse_replay(live_queue, monkeypatch, tmp_path,
                                              filename, document_status, job_status):
    from celery.contrib.testing.worker import start_worker
    from app.jobs_worker import celery_app

    entry, results = tmp_path / "entry", tmp_path / "results"
    (entry / "source").mkdir(parents=True)
    results.mkdir()
    if os.name == "nt" and document_status == "CONVERTED":
        try:
            (tmp_path / "symlink-probe").symlink_to(results, target_is_directory=True)
        except OSError as error:
            if getattr(error, "winerror", None) != 1314:
                raise
            pytest.skip("Successful publication requires symlink support (Linux Docker or Windows Developer Mode)")
    (entry / "source" / filename).write_text("# Памятка\n\nПроверка очереди.\n", encoding="utf-8")
    monkeypatch.setenv("LIBRARIAN_ENTRY_POINT", str(entry))
    monkeypatch.setenv("LIBRARIAN_RESULTS_DIR", str(results))
    monkeypatch.setenv("LIBRARIAN_WORKER_ROLE", "convert")
    kb, jid = _kb_and_job()
    with start_worker(celery_app, perform_ping_check=False, pool="solo", queues=["convert"]):
        scheduler = jobs.start_scheduler()
        try:
            deadline = time.monotonic() + 35
            while time.monotonic() < deadline:
                with db.tx() as conn:
                    doc = conn.execute(text("SELECT * FROM documents WHERE status=:status"),
                                       {"status": document_status}).mappings().first()
                    if doc:
                        assert doc["file_name"] == filename
                        if document_status == "CONVERTED":
                            assert doc["archive_size"] > 0
                        else:
                            assert conn.exec_driver_sql("SELECT error_code FROM pipeline_errors").scalar() == "UNSUPPORTED"
                        kinds = dict(conn.exec_driver_sql(
                            "SELECT type,status FROM jobs WHERE kb_id IS NOT NULL").fetchall())
                        assert kinds == {"SCAN_KB": "SUCCEEDED", "CONVERT_FILE": job_status, "INDEX_KB": "QUEUED"}
                        break
                time.sleep(0.2)
            else:
                with db.tx() as conn:
                    states = list(conn.exec_driver_sql(
                        "SELECT type,status,error FROM jobs WHERE kb_id IS NOT NULL"))
                pytest.fail(f"Conversion report did not commit before timeout: {states}")
            # PG and Redis are separate systems; allow the post-commit SSE flush.
            events = jobs.read_events(kb, block_ms=100)
            kinds = [event["event"] for _, event in events]
            assert "kb.stage" in kinds and "kb.file" in kinds and "kb.progress" in kinds
            assert jobs.read_events(kb, events[0][0], block_ms=0) == events[1:]
        finally:
            scheduler.stop()
