"""Run PostgreSQL coverage against a dedicated database via LIBRARIAN_TEST_DB_URL."""
import csv
import io
import os
import random
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jsonschema import ValidationError
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from app import audit, db
from app.errors import AppError, request_deadline


@pytest.fixture
def pg(monkeypatch):
    url = os.getenv("LIBRARIAN_TEST_DB_URL")
    if not url:
        pytest.skip("set LIBRARIAN_TEST_DB_URL for PostgreSQL integration")
    base = make_url(url).set(drivername="postgresql+psycopg")
    server = create_engine(base)
    schema = "audit_test_" + uuid4().hex
    with server.begin() as conn:
        conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
    scoped = base.update_query_dict({"options": f"-csearch_path={schema}"})
    monkeypatch.setenv("LIBRARIAN_DB_URL", scoped.render_as_string(hide_password=False))
    try:
        # Both runners can start against the same empty database.
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda _: db.migrate(), range(2)))
        yield schema
    finally:
        db.engine().dispose()
        with server.begin() as conn:
            conn.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")
        server.dispose()


def test_uuid7_order_variant_and_uniqueness():
    values = [db.uuid7() for _ in range(4097)]
    assert [u.int for u in values] == sorted({u.int for u in values})
    assert all(u.version == 7 and u.int >> 62 & 3 == 2 for u in values)


def test_migration_no_seed_and_append_only(pg):
    with db.tx() as conn:
        assert conn.exec_driver_sql("SHOW timezone").scalar_one() == "UTC"
        count = conn.execute(text("SELECT count(*) FROM pg_tables WHERE schemaname = current_schema()")).scalar()
        assert count == 14  # 13 published tables plus alembic_version
        assert conn.exec_driver_sql("SELECT count(*) FROM settings").scalar() == 0
        event = audit.record(conn, "kb_create")
        assert audit.record(conn, "kb_create", event_id=event) == event
        assert conn.exec_driver_sql("SELECT count(*) FROM audit_log").scalar() == 1
    for statement in ("UPDATE audit_log SET actor_name='changed'", "DELETE FROM audit_log", "TRUNCATE audit_log"):
        with pytest.raises(DBAPIError), db.tx() as conn:
            conn.exec_driver_sql(statement)


def test_installer_choices_become_editable_database_settings(pg, monkeypatch):
    from app import config

    monkeypatch.setenv("LIBRARIAN_SECRET_KEY", "test-install-key")
    monkeypatch.setenv("LIBRARIAN_INITIAL_LLM_MODE", "api")
    monkeypatch.setenv("LIBRARIAN_INITIAL_LLM_URL", "http://example.test/v1")
    monkeypatch.setenv("LIBRARIAN_INITIAL_LLM_API_KEY", "one-test-provider-key")
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: db.migrate(), range(2)))
    with db.tx() as conn:
        values = config.settings(conn)
        assert values["models.llm.api_key"] == "one-test-provider-key"
        assert values["models.llm.mode"] == "api"
        assert "one-test-provider-key" not in conn.exec_driver_sql("SELECT string_agg(value::text, ',') FROM settings").scalar()
        assert "one-test-provider-key" not in conn.exec_driver_sql("SELECT string_agg(context::text, ',') FROM audit_log").scalar()
        assert conn.exec_driver_sql("SELECT count(*) FROM audit_log WHERE action='settings_change'").scalar() == 3
        config._write_setting(conn, "models.llm.mode", "off")
    monkeypatch.setenv("LIBRARIAN_INITIAL_LLM_MODE", "local")
    db.migrate()
    with db.tx() as conn:
        assert config.settings(conn)["models.llm.mode"] == "off"
        monkeypatch.setenv("LIBRARIAN_LLM_MODE", "local")
        assert config.settings(conn)["models.llm.mode"] == "local"


def test_invalid_installer_choices_roll_back_and_can_be_corrected(pg, monkeypatch):
    monkeypatch.setenv("LIBRARIAN_INITIAL_EMBEDDING_MODE", "api")
    monkeypatch.setenv("LIBRARIAN_INITIAL_EMBEDDING_URL", "invalid")
    with pytest.raises(AppError):
        db.migrate()
    with db.tx() as conn:
        assert conn.exec_driver_sql("SELECT count(*) FROM settings").scalar() == 0
    monkeypatch.setenv("LIBRARIAN_INITIAL_EMBEDDING_URL", "http://example.test/v1")
    db.migrate()
    with db.tx() as conn:
        assert conn.exec_driver_sql("SELECT value FROM settings WHERE key='models.embedding.mode'").scalar() == "api"


def test_event_validation_rollback_and_retention_boundary(pg):
    now = datetime.now(UTC)
    with pytest.raises(ValidationError), db.tx() as conn:
        audit.record(conn, "kb_rescan")
        audit.record(conn, "login", context={"question": "not a log field"})
    with db.tx() as conn:
        assert conn.exec_driver_sql("SELECT count(*) FROM audit_log").scalar() == 0
        for days in (180, 181, 182):
            audit.record(conn, "login", occurred_at=now - timedelta(days=days))
        audit.record(conn, "settings_change", object_type="setting", object_id="models.llm.api_key",
                     context={"key": "models.llm.api_key", "old": "sensitive1", "new": "sensitive2"})
        stored = conn.exec_driver_sql("SELECT context FROM audit_log WHERE action='settings_change'").scalar_one()
        assert "sensitive" not in str(stored)
    assert audit.cleanup_batch("CLEANUP_AUDIT", now=now, batch_size=1) == 1
    assert audit.cleanup_batch("CLEANUP_AUDIT", now=now) == 1
    assert audit.cleanup_batch("CLEANUP_AUDIT", now=now) == 0


def test_long_retention_survives_python_and_postgresql_date_limits(pg):
    with db.tx() as conn:
        for key in ("security.history_retention_days", "security.audit_retention_days"):
            conn.execute(text("""INSERT INTO settings (key,value,updated_at)
                              VALUES (:key,CAST(:days AS jsonb),now())"""), {"key": key, "days": str(10**24)})
        audit.record(conn, "login", occurred_at=datetime.now(UTC) - timedelta(days=366))
        assert conn.exec_driver_sql("SELECT prune_expired_audit(now(),10)").scalar_one() == 0
    assert audit.cleanup_batch("CLEANUP_HISTORY") == audit.cleanup_batch("CLEANUP_AUDIT") == 0


def test_rest_deadline_interrupts_lock_and_rolls_back_writes(pg):
    with db.tx() as conn:
        conn.exec_driver_sql("""INSERT INTO settings (key,value,updated_at)
                                VALUES ('lock-target','0',now())""")
    # Hold one transaction while a second connection attempts to lock its row.
    with db.tx() as blocker:
        blocker.exec_driver_sql("SELECT key FROM settings WHERE key='lock-target' FOR UPDATE")
        token = request_deadline.set(time.monotonic() + 0.35)
        try:
            with pytest.raises(AppError) as timeout, db.tx() as waiter:
                audit.record(waiter, "audit_export", actor_name="timed-out")
                waiter.exec_driver_sql("SELECT key FROM settings WHERE key='lock-target' FOR UPDATE")
            assert (timeout.value.status, timeout.value.code) == (500, "CORE_TIMEOUT")
            assert db.is_timeout(timeout.value.__cause__)
        finally:
            request_deadline.reset(token)
    with db.tx() as conn:
        conn.exec_driver_sql("SELECT key FROM settings WHERE key='lock-target' FOR UPDATE NOWAIT")
        assert conn.exec_driver_sql("SELECT count(*) FROM audit_log WHERE actor_name='timed-out'").scalar() == 0
        assert conn.exec_driver_sql("SHOW statement_timeout").scalar() == "0"


def test_expired_handler_cannot_commit_after_computing_response(pg):
    token = request_deadline.set(time.monotonic() + 5)
    try:
        with pytest.raises(AppError, match="Превышено время"), db.tx() as conn:
            audit.record(conn, "audit_export")
            # Simulate execution passing the deadline between the final SQL and commit.
            request_deadline.set(time.monotonic() - 0.001)
    finally:
        request_deadline.reset(token)
    with db.tx() as conn:
        assert conn.exec_driver_sql("SELECT count(*) FROM audit_log").scalar_one() == 0


def test_admin_error_lifecycle_and_csv_filters(pg):
    user = SimpleNamespace(user_id=db.uuid7(), username="admin")
    api = FastAPI()
    api.include_router(audit.router)
    api.dependency_overrides[audit._admin] = lambda: user
    client = TestClient(api)
    kb = db.uuid7()
    with db.tx() as conn:
        conn.execute(text("""INSERT INTO knowledge_bases(id,name,description,source_kind,source_path,
                    status,indexing_settings,created_at,updated_at)
                    VALUES (:id,'test','','SUBFOLDER','test','READY','{}',now(),now())"""), {"id": kb})
        full_message = "Недоступен исходный путь: " + "папка/" * 600 + "file.docx"
        params = dict(kb_id=kb, file_path="a.docx", stage="CONVERT", error_code="CORRUPTED", message=full_message)
        key = audit.pipeline_error(conn, **params)
        assert audit.pipeline_error(conn, **params) == key
    result = client.get("/api/admin/pipeline-errors", params={"status": "NEW"}).json()
    assert result["total"] == 1 and result["items"][0]["attempts"] == 2
    assert result["items"][0]["message"] == full_message
    for status in ("IGNORED", "NEW"):
        assert client.post(f"/api/admin/pipeline-errors/{key}/status", json={"status": status}).json()["status"] == status
    response = client.get("/api/admin/audit/export.csv", params={"action": "error_ignore"})
    assert response.status_code == 200
    rows = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert len(rows) == 1 and rows[0]["object_id"] == str(key)
    assert client.get("/api/admin/audit", params={"action": "audit_export"}).json()["total"] == 1


def test_error_filter_before_pagination_uses_calendar_day(pg):
    api = FastAPI()
    api.include_router(audit.router)
    api.dependency_overrides[audit._admin] = lambda: object()
    kb = db.uuid7()
    with db.tx() as conn:
        conn.execute(text("""INSERT INTO knowledge_bases(id,name,description,source_kind,source_path,
                    status,indexing_settings,created_at,updated_at)
                    VALUES (:id,'filter','','SUBFOLDER','filter','READY','{}',now(),now())"""), {"id": kb})
        for pos, (tool, stamp) in enumerate([
            ("pandoc", "2026-12-01T16:59:59.999999Z"),
            ("pandoc", "2026-12-01T17:00:00Z"),
            ("pandoc", "2026-12-02T16:59:59.999999Z"),
            ("pandoc", "2026-12-02T17:00:00Z"),
            ("docling", "2026-12-02T12:00:00Z"),
        ]):
            key = audit.pipeline_error(conn, kb_id=kb, file_path=f"{pos}.md", stage="CONVERT",
                                       error_code="FAILED", message="fixture", tool=tool)
            conn.execute(text("UPDATE pipeline_errors SET last_seen_at=:stamp WHERE id=:id"),
                         {"stamp": stamp, "id": key})
    with TestClient(api) as client:
        route = "/api/admin/pipeline-errors"
        filters = {"tool": "pandoc", "from": "2026-12-02", "to": "2026-12-02",
                   "timezone": "Asia/Krasnoyarsk", "limit": 1}
        for offset, paths in enumerate((["2.md"], ["1.md"], [])):
            result = client.get(route, params={**filters, "offset": offset}).json()
            assert result["total"] == 2
            assert [row["file_path"] for row in result["items"]] == paths
        assert client.get(route, params={**filters, "offset": db.MAX_OFFSET}).json() == {"items": [], "total": 2}
        assert client.get(route, params={**filters, "offset": db.MAX_OFFSET + 1}).status_code == 422
        assert client.get("/api/admin/audit", params={"offset": db.MAX_OFFSET + 1}).status_code == 422


def test_audit_list_and_csv_filter_the_same_local_calendar_day(pg):
    user = SimpleNamespace(user_id=db.uuid7(), username="admin")
    app = FastAPI()
    app.include_router(audit.router)
    app.dependency_overrides[audit._admin] = lambda: user
    # Browser timezone is UTC+7; this local day starts on the preceding UTC date.
    with db.tx() as conn:
        for name, timestamp in (("before", "2000-02-01T16:59:59Z"), ("inside", "2000-02-01T17:00:00Z"),
                                ("after", "2000-02-02T17:00:00Z")):
            audit.record(conn, "login", actor_name=name, occurred_at=datetime.fromisoformat(timestamp))
    with TestClient(app) as client:
        filters = {"action": "login", "from": "2000-02-02", "to": "2000-02-02"}
        utc = client.get("/api/admin/audit", params=filters).json()
        assert [row["actor_name"] for row in utc["items"]] == ["after"]
        filters["timezone"] = "Asia/Krasnoyarsk"
        listing = client.get("/api/admin/audit", params=filters).json()
        assert [row["actor_name"] for row in listing["items"]] == ["inside"]
        response = client.get("/api/admin/audit/export.csv", params=filters)
        csv_rows = csv.DictReader(io.StringIO(response.content.decode("utf-8-sig")))
        assert [row["actor_name"] for row in csv_rows] == ["inside"]


def test_physical_index_size_keeps_full_path_and_deduplicates(pg):
    rng = random.Random(29)
    path = "/".join("".join(rng.choices("0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ",
                                       k=235)) for _ in range(17))
    kb = db.uuid7()
    with db.tx() as conn:
        conn.execute(text("""INSERT INTO knowledge_bases(id,name,description,source_kind,source_path,
                     status,indexing_settings,created_at,updated_at)
                     VALUES (:id,'long-path','','SUBFOLDER','x','READY','{}',now(),now())"""), {"id": kb})
        opts = dict(kb_id=kb, file_path=path, stage="INDEX", error_code="FAILED", message="Index failed")
        key = audit.pipeline_error(conn, **opts)
        assert key == audit.pipeline_error(conn, **opts)
        row = conn.execute(text("SELECT * FROM pipeline_errors WHERE id=:id"), {"id": key}).one()
        assert row.file_path.startswith("/sha256-") and path in row.message and row.attempts == 2
        audit.record(conn, "kb_update", object_type="kb", object_id=kb)


def test_deployment_role_privileges(monkeypatch):
    """Targets a dedicated database initialized by deploy/postgres-roles.sh."""
    runtime = os.getenv("LIBRARIAN_TEST_RUNTIME_DB_URL")
    migrator = os.getenv("LIBRARIAN_TEST_MIGRATION_DB_URL")
    if not runtime or not migrator:
        pytest.skip("requires provisioned separate PostgreSQL runtime and migration credentials")
    monkeypatch.setenv("LIBRARIAN_DB_URL", runtime)
    monkeypatch.setenv("LIBRARIAN_MIGRATION_DB_URL", migrator)
    db.migrate()
    with db.tx() as conn:
        assert conn.exec_driver_sql("SELECT current_user").scalar_one() == "librarian_runtime"
        assert not conn.exec_driver_sql("""
            SELECT bool_or(rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls)
            FROM pg_roles WHERE rolname IN ('librarian_runtime','librarian_migrator')
        """).scalar_one()
        assert not conn.exec_driver_sql("SELECT has_schema_privilege('public','CREATE')").scalar_one()
        assert not conn.exec_driver_sql("SELECT has_table_privilege('audit_log','DELETE')").scalar_one()
        recent = audit.record(conn, "audit_export")
        old = audit.record(conn, "audit_export", occurred_at=datetime.now(UTC) - timedelta(days=200))
    with pytest.raises(DBAPIError), db.tx() as conn:
        conn.execute(text("DELETE FROM audit_log WHERE id=:id"), {"id": old})
    with db.tx() as conn:
        conn.execute(text("SELECT prune_expired_audit(now() + interval '1 year', 1000)"))
        assert conn.execute(text("SELECT count(*) FROM audit_log WHERE id=:id"), {"id": recent}).scalar_one() == 1
        assert conn.execute(text("SELECT count(*) FROM audit_log WHERE id=:id"), {"id": old}).scalar_one() == 0
