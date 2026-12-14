"""PostgreSQL-backed acceptance checks for the KB API and worker report transaction."""

import os
import hashlib
from base64 import urlsafe_b64encode
from contextlib import contextmanager
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from starlette.responses import JSONResponse

from app import db, identity, knowledge
from app.errors import AppError
from app.knowledge_files import scan_source
from app.knowledge_pipeline import apply_result, mark_running, sql


@pytest.fixture
def env(monkeypatch, tmp_path):
    url = os.getenv("LIBRARIAN_TEST_DB_URL") or os.getenv("LIBRARIAN_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set LIBRARIAN_TEST_DB_URL for transactional knowledge-base tests")
    parsed = make_url(url)
    if parsed.drivername in {"postgres", "postgresql"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    engine = create_engine(parsed)
    name = "knowledge_" + uuid4().hex
    with engine.begin() as conn:
        conn.exec_driver_sql(f"CREATE SCHEMA {name}")

    @contextmanager
    def transaction():
        with engine.begin() as conn:
            conn.exec_driver_sql(f"SET LOCAL search_path TO {name}")
            yield conn

    try:
        monkeypatch.setattr(db, "tx", transaction)
        monkeypatch.setattr(identity, "tx", transaction)
        monkeypatch.setenv("LIBRARIAN_SECRET_KEY", "test-only-secret")
        monkeypatch.setenv("LIBRARIAN_SETUP_TOKEN", "one-time")
        monkeypatch.setenv("LIBRARIAN_ENTRY_POINT", str(tmp_path))
        db.migrate()
        app = FastAPI()
        app.include_router(identity.router)
        app.include_router(knowledge.router)

        @app.exception_handler(AppError)
        async def handle(request, error):
            return JSONResponse(status_code=error.status, content=error.payload())

        with TestClient(app, base_url="https://kb.test") as client:
            result = client.post("/api/auth/setup", json={"username": "admin", "full_name": "Администратор",
                                                         "password": "long-password", "token": "one-time"})
            assert result.status_code == 200, result.text
            client.headers["X-CSRF-Token"] = result.json()["csrf_token"]
            yield client, transaction, tmp_path
    finally:
        with engine.begin() as conn:
            conn.exec_driver_sql(f"DROP SCHEMA {name} CASCADE")
        engine.dispose()


def _create(client, name, **options):
    return client.post("/api/admin/kbs", json={"name": name, "source_path": name,
        "source_kind": "SUBFOLDER", "description": "Описание базы", "is_public": False, **options})


def test_kb_metadata_uses_postgres_limits_and_preserves_folder_name(env):
    client, _, entry = env
    folder = " книги"
    (entry / folder).mkdir()
    (entry / "other").mkdir()
    name = "я" * 300
    desc = "подробное описание. " * 200
    uri = "/api/admin/kbs"
    saved = _create(client, name, source_path=folder, description=desc.rstrip(), start_immediately=False)
    assert saved.status_code == 200, saved.text
    assert saved.json()["name"] == name and saved.json()["description"] == desc.rstrip()
    assert saved.json()["source_path"] == folder
    assert _create(client, name, source_path="other").status_code == 409
    record = uri + "/" + saved.json()["id"]
    assert client.patch(record, json={"name": "ю" * 10000, "description": "т" * 10000}).status_code == 200
    oversized = hashlib.shake_256(b"noncompressible B-tree key").hexdigest(5000)
    rejected = client.patch(record, json={"name": oversized})
    assert rejected.status_code == 422, rejected.text
    assert "PostgreSQL" in rejected.json()["message"]
    assert _create(client, oversized, source_path="other").status_code == 422
    assert client.get(record).json()["name"] == "ю" * 10000


def test_kb_documents_page_through_all_records_and_filter_open_errors(env):
    from app.audit import pipeline_error
    client, tx, entry = env
    (entry / "large").mkdir()
    kb = _create(client, "large", start_immediately=False).json()["id"]
    with tx() as conn:
        sql(conn, """INSERT INTO documents (id,kb_id,source_path,file_name,format,checksum,size_bytes,status,created_at,updated_at)
                SELECT gen_random_uuid(),:kb,lpad(i::text,4,'0'),i::text,'MD','abc',1,'INDEXED',now(),now()
                FROM generate_series(1,502) i""", kb=kb)
        latest = sql(conn, """UPDATE documents SET status='SKIPPED',file_name='Q4_100%_Отчёт.pdf'
                    WHERE kb_id=:kb AND source_path='0502' RETURNING id""", kb=kb).scalar_one()
        pipeline_error(conn, kb_id=kb, document_id=latest, file_path="0502", stage="CONVERT", error_code="CORRUPTED", message="test")
    uri = f"/api/admin/kbs/{kb}/documents"
    first = client.get(uri, params={"limit": 500}).json()
    assert first["total"] == 502 and len(first["documents"]) == 500
    last = client.get(uri, params={"limit": 500, "offset": 500}).json()
    assert [doc["source_path"] for doc in last["documents"]] == ["0501", "0502"]
    assert last["errors"] == [] and last["documents"][1]["can_reprocess"]
    filtered = client.get(uri, params={"has_errors": True}).json()
    assert filtered["total"] == 1 and filtered["documents"][0]["status"] == "SKIPPED"
    for word in ("q4_", "%", "ТЧЁТ.", "_100%"):
        found = client.get(uri, params={"q": word, "limit": 1}).json()
        assert found["total"] == 1 and found["documents"][0]["id"] == str(latest)
    assert client.get(uri, params={"q": "q4_", "status": "INDEXED"}).json()["total"] == 0
    assert client.get(uri, params={"limit": 501}).status_code == 422
    assert client.get(uri, params={"offset": 2**63}).status_code == 422
    assert client.get(uri, params={"offset": 2**63-1}).json()["documents"] == []


def test_acl_folder_binding_publication_and_etag(env):
    client, transaction, entry = env
    (entry / "books").mkdir()
    assert _create(client, "missing").status_code == 422
    assert client.get("/api/admin/entry/folders").json()["folders"] == [{"name": "books", "file_count": 0}]
    created = _create(client, "books", start_immediately=False)
    assert created.status_code == 200, created.text
    kb = created.json()["id"]
    assert created.json()["status"] == "READY"
    assert client.get("/api/admin/entry/folders").json()["folders"] == []
    assert _create(client, "second", source_kind="FULL_PATH", source_path=str(entry / "books")).status_code == 409
    endpoint = f"/api/admin/kbs/{kb}"
    published = client.patch(endpoint, json={"is_public": True}, headers={"If-Match": created.headers["ETag"]})
    assert published.status_code == 200, published.text
    assert published.json()["last_public_change"]["action"] == "kb_publish"
    assert client.patch(endpoint, json={"name": "stale"}, headers={"If-Match": created.headers["ETag"]}).status_code == 409
    with TestClient(client.app, base_url="https://kb.test") as anonymous:
        public = anonymous.get("/api/kbs").json()
        assert [k["id"] for k in public] == [kb]
        assert "source_path" not in public[0]
        assert anonymous.get(endpoint).status_code == 401
        assert client.patch(endpoint, json={"is_public": False}).status_code == 200
        assert anonymous.get("/api/kbs").json() == []
    assert client.delete(endpoint).status_code == 200
    with transaction() as conn:
        orphan = sql(conn, "SELECT * FROM jobs WHERE type='CLEANUP_INDEX_ORPHANS'").mappings().one()
        assert orphan["kb_id"] is None and orphan["payload"]["orphan_kb"] == kb
        assert not sql(conn, "SELECT 1 FROM knowledge_bases").first()
    assert (entry / "books").is_dir()


def _finish_kind(tx, kb_id, kind, *, result=None, error=None):
    with tx() as conn:
        job = dict(sql(conn, """UPDATE jobs SET status='RUNNING',started_at=now()
             WHERE id=(SELECT id FROM jobs WHERE kb_id=:kb AND type=:kind AND status='QUEUED'
                ORDER BY created_at,id LIMIT 1 FOR UPDATE) RETURNING *""", kb=kb_id, kind=kind).mappings().one())
        mark_running(conn, job)
        if kind == "SCAN_KB" and error is None and result is None:
            result = scan_source(job)
        sql(conn, "UPDATE jobs SET status=:s,finished_at=now() WHERE id=:id",
            s="FAILED" if error else "SUCCEEDED", id=job["id"])
        return apply_result(conn, job, result or {}, error)


def test_oversized_index_entry_is_reported_without_losing_other_files(env):
    client, tx, entry = env
    (entry / "deep").mkdir()
    kb = _create(client, "deep").json()["id"]
    uri = f"/api/admin/kbs/{kb}"
    token = urlsafe_b64encode(hashlib.shake_256(b"stable path components").digest(2850)).decode()
    path = "/".join(token[i:i+230] for i in range(0, len(token), 230)) + "/file.md"
    def item(filename):
        return {"source_path": filename, "file_name": filename.rsplit("/", 1)[-1],
                "format": "MD", "size_bytes": 1, "checksum": hashlib.sha256(b"a").hexdigest()}
    inventory = {"files": [item(path), item("normal.md")]}
    first = _finish_kind(tx, kb, "SCAN_KB", result=inventory)
    assert first[-1]["counters"]["errors"] == 1 and first[-1]["counters"]["added"] == 1
    snapshot = client.get(uri + "/documents").json()
    assert [d["file_name"] for d in snapshot["documents"]] == ["normal.md"]
    assert snapshot["errors"][0]["status"] == "NEW" and path in snapshot["errors"][0]["message"]
    _finish_kind(tx, kb, "CONVERT_FILE", result={"archive_name": "normal.md.md.zip", "archive_size": 12})
    with tx() as conn:
        sql(conn, "UPDATE documents SET status='INDEXED',indexed_at=now() WHERE kb_id=:kb", kb=kb)
    _finish_kind(tx, kb, "INDEX_KB", result={"errors": 0})
    assert client.post(uri + "/rescan").status_code == 200
    _finish_kind(tx, kb, "SCAN_KB", result=inventory)
    repeated = client.get(uri + "/documents").json()["errors"]
    assert len(repeated) == 1 and repeated[0]["attempts"] == 2 and repeated[0]["status"] == "NEW"
    assert client.post(uri + "/rescan").status_code == 200
    _finish_kind(tx, kb, "SCAN_KB", result={"files": [item("normal.md")]})
    assert client.get(uri + "/documents").json()["errors"][0]["status"] == "RESOLVED"


def test_scan_convert_rescan_missing_source_and_deferred_cleanup(env):
    client, tx, entry = env
    folder = entry / "papers"
    folder.mkdir()
    filename = folder / "one.md"
    filename.write_bytes(b"A")
    response = _create(client, "papers")
    assert response.status_code == 200, response.text
    kb_id = response.json()["id"]
    uri = f"/api/admin/kbs/{kb_id}"
    assert client.post(uri + "/rescan").status_code == 409
    first = _finish_kind(tx, kb_id, "SCAN_KB")
    assert first[-1]["counters"]["added"] == 1
    def convert_and_index():
        _finish_kind(tx, kb_id, "CONVERT_FILE", result={"archive_name": "one.md.md.zip", "archive_size": 17})
        with tx() as conn:
            # This is the index worker's separate committed operation.
            sql(conn, "UPDATE documents SET status='INDEXED',indexed_at=now() WHERE kb_id=:kb", kb=kb_id)
        done = _finish_kind(tx, kb_id, "INDEX_KB", result={"indexed": 1, "errors": 0})
        assert done[-1]["event"] == "kb.done"
    convert_and_index()
    assert client.get(uri).json()["statistics"]["size_bytes"] == 17
    # Same bytes never enqueue conversion. A→B→A safely reactivates the old checksum.
    for data in (b"A", b"B", b"A"):
        filename.write_bytes(data)
        assert client.post(uri + "/rescan").status_code == 200
        events = _finish_kind(tx, kb_id, "SCAN_KB")
        if events[-1]["counters"]["changed"]:
            convert_and_index()
        else:
            with tx() as conn:
                assert sql(conn, "SELECT count(*) FROM jobs WHERE type='CONVERT_FILE' AND status='QUEUED'").scalar_one() == 0
                assert sql(conn, "SELECT count(*) FROM jobs WHERE type='INDEX_KB' AND status='QUEUED'").scalar_one() == 0
            assert events[-1]["event"] == "kb.done"
    assert client.post(uri + "/rescan").status_code == 200
    _finish_kind(tx, kb_id, "SCAN_KB", error={"code": "FAILED", "message": "Источник недоступен"})
    assert client.get(uri).json()["status"] == "ERROR"
    assert client.get(uri + "/documents").json()["total"] == 1
    filename.unlink()
    assert client.post(uri + "/rescan").status_code == 200
    events = _finish_kind(tx, kb_id, "SCAN_KB")
    assert events[-1]["counters"]["removed"] == 1
    assert client.get(uri + "/documents").json()["total"] == 0
    with tx() as conn:
        payload = sql(conn, "SELECT payload FROM jobs WHERE type='CLEANUP_INDEX_ORPHANS'").scalar_one()
        assert payload["orphan_documents"][0]["source_path"] == "one.md"


def test_reprocess_fixed_source_and_clear_error(env):
    client, tx, entry = env
    folder = entry / "manual"
    folder.mkdir()
    source = folder / "scan.pdf"
    source.write_bytes(b"broken")
    kb = _create(client, "manual").json()["id"]
    uri = f"/api/admin/kbs/{kb}"
    _finish_kind(tx, kb, "SCAN_KB")
    _finish_kind(tx, kb, "CONVERT_FILE", error={"code": "CORRUPTED", "message": "PDF повреждён", "tool": "docling"})
    _finish_kind(tx, kb, "INDEX_KB", result={"errors": 0})
    assert client.get(uri).json()["status"] == "READY_WITH_ERRORS"
    listing = client.get(uri + "/documents").json()
    doc = listing["documents"][0]["id"]
    assert listing["documents"][0]["status"] == "SKIPPED"
    assert listing["errors"][0]["status"] == "NEW"
    source.write_bytes(b"corrected")
    assert client.post(f"/api/admin/documents/{doc}/reprocess").status_code == 200
    assert client.get(uri + "/documents").json()["errors"][0]["status"] == "QUEUED_RETRY"
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    _finish_kind(tx, kb, "REPROCESS_FILE", result={"archive_name": "scan.pdf.md.zip", "archive_size": 32,
                                                   "checksum": digest, "size_bytes": 9})
    _finish_kind(tx, kb, "INDEX_KB", result={"errors": 0})
    assert client.get(uri).json()["status"] == "READY"
    assert client.get(uri + "/documents").json()["errors"][0]["status"] == "RESOLVED"
    with tx() as conn:
        assert sql(conn, "SELECT checksum FROM documents WHERE id=:id", id=doc).scalar_one() == digest


def test_deferred_reindex_and_stage_guard(env):
    from app.knowledge_pipeline import reindex_for_settings
    client, tx, entry = env
    folder = entry / "settings"
    folder.mkdir()
    kb = _create(client, "settings").json()["id"]
    with tx() as conn:
        assert reindex_for_settings(conn, {"models.embedding.model"}) == 1
        assert reindex_for_settings(conn, {"channels.fulltext.analyzers"}) == 1
        rows = sql(conn, "SELECT * FROM jobs WHERE kb_id=:kb AND type='REINDEX_KB'", kb=kb).mappings().all()
        assert len(rows) == 1 and rows[0]["payload"]["deferred"]
        with pytest.raises(ValueError, match="transition"):
            mark_running(conn, {"type": "CONVERT_FILE", "kb_id": kb, "payload": {}})
    events = _finish_kind(tx, kb, "SCAN_KB")
    assert events[-1]["event"] == "kb.done"
    _finish_kind(tx, kb, "REINDEX_KB", result={"errors": 0})
    assert client.get(f"/api/admin/kbs/{kb}").json()["status"] == "READY"


def test_sse_resumes_at_client_cursor_and_closes_on_done(env, monkeypatch):
    from app import jobs_protocol
    client, _, entry = env
    (entry / "sse").mkdir()
    kb = _create(client, "sse").json()["id"]
    path = f"/api/admin/kbs/{kb}/events"
    assert client.get(path, headers={"Last-Event-ID": "wrong"}).status_code == 422
    seen = []

    def read(kb_id, last, block_ms):
        seen.append((str(kb_id), last))
        return [("100-2", {"event": "kb.done", "job_id": str(uuid4()), "kb_id": kb,
                           "job_type": "SCAN_KB", "duration_ms": 25,
                           "counters": {"added": 0, "changed": 0, "removed": 0, "errors": 0}})]

    monkeypatch.setattr(jobs_protocol, "read_events", read)
    response = client.get(path, headers={"Last-Event-ID": "100-1"})
    assert response.headers["content-type"].startswith("text/event-stream")
    assert seen == [(kb, "100-1")]
    assert response.text.startswith("id: 100-2\nevent: kb.done\ndata: ")


@pytest.mark.parametrize("setting", ["models.embedding.model", "models.embedding.mode",
                                      "models.embedding.source", "models.embedding.url"])
def test_embedding_space_change_reindexes_each_base_without_conversion(env, setting):
    from app.knowledge_pipeline import reindex_for_settings
    client, tx, entry = env
    for name in ("first", "second"):
        (entry / name).mkdir()
        assert _create(client, name, start_immediately=False).status_code == 200
    with tx() as conn:
        assert reindex_for_settings(conn, {setting}) == 2
        assert reindex_for_settings(conn, {"models.embedding.device"}) == 0
        jobs = sql(conn, "SELECT kb_id,type,idempotency_key FROM jobs ORDER BY kb_id").mappings().all()
    assert len(jobs) == 2 and jobs[0]["kb_id"] != jobs[1]["kb_id"]
    assert all(job["type"] == "REINDEX_KB" and ":model_change:" in job["idempotency_key"] for job in jobs)


def test_unreadable_file_does_not_block_other_files_or_remove_last_good_revision(env, monkeypatch):
    from app import knowledge_files
    client, tx, entry = env
    folder = entry / "archive"
    folder.mkdir()
    (folder / "existing.md").write_bytes(b"previous revision")
    kb = _create(client, "archive").json()["id"]
    uri = f"/api/admin/kbs/{kb}"
    _finish_kind(tx, kb, "SCAN_KB")
    _finish_kind(tx, kb, "CONVERT_FILE", result={"archive_name": "existing.md.md.zip", "archive_size": 19})
    _finish_kind(tx, kb, "INDEX_KB", result={"errors": 0})
    original_id = client.get(uri + "/documents").json()["documents"][0]["id"]
    (folder / "good.md").write_bytes(b"new")
    (folder / "unreadable.md").write_bytes(b"locked")
    original_open = knowledge_files.open_source_file

    @contextmanager
    def locked(root, relative):
        if relative in {"existing.md", "unreadable.md"}:
            raise PermissionError("read denied")
        with original_open(root, relative) as stream:
            yield stream

    with monkeypatch.context() as m:
        m.setattr(knowledge_files, "open_source_file", locked)
        assert client.post(uri + "/rescan").status_code == 200
        events = _finish_kind(tx, kb, "SCAN_KB")
    assert events[-1]["counters"] == {"added": 1, "changed": 0, "removed": 0, "errors": 2, "skipped": 0}
    docs = client.get(uri + "/documents").json()
    assert original_id in {doc["id"] for doc in docs["documents"]}
    assert {err["file_path"]: err["document_id"] for err in docs["errors"]} == {
        "existing.md": original_id, "unreadable.md": None}
    _finish_kind(tx, kb, "CONVERT_FILE", result={"archive_name": "good.md.md.zip", "archive_size": 12})
    _finish_kind(tx, kb, "INDEX_KB", result={"errors": 0})
    assert client.get(uri).json()["status"] == "READY_WITH_ERRORS"
    assert client.post(uri + "/rescan").status_code == 200
    recovered = _finish_kind(tx, kb, "SCAN_KB")
    assert recovered[-1]["counters"] == {"added": 1, "changed": 0, "removed": 0, "errors": 0, "skipped": 0}
    assert all(error["status"] == "RESOLVED" for error in client.get(uri + "/documents").json()["errors"])
