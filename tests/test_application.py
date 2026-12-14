import os
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app import db
from app.main import create_app, internal


def test_registry_and_listener_boundaries():
    api = create_app(background=False)
    browser = TestClient(api)
    declared = browser.get("/api/openapi.json").json()["paths"]
    expected = {(method.upper(), path) for path, ops in declared.items() for method in ops
                if method in ("get", "post", "delete", "patch")}
    actual = {(method, r.path_format) for app in (api, internal) for r in app.routes
              if r.include_in_schema for method in r.methods}
    assert actual == expected
    assert {("GET", "/api/admin/models/downloads"), ("POST", "/api/admin/models/downloads")} <= expected
    assert browser.get("/health").status_code == 404
    assert TestClient(internal).get("/health").json()["status"] in ("degraded", "ok")
    assert TestClient(internal).get("/api/openapi.json").status_code == 404
    assert browser.get("/api/missing").status_code == 404


def test_migrations_gate_database_routes():
    from threading import Event
    api = create_app(background=False)
    api.state.database_initialized = Event()
    browser = TestClient(api)
    pending = browser.post("/api/auth/setup", json={})
    assert pending.status_code == 503
    assert pending.json()["code"] == "DB_INITIALIZING"
    assert pending.headers["retry-after"] == "3"
    assert browser.get("/api/openapi.json").status_code == 200


def test_fail_closed_and_static_assets_when_database_is_down(monkeypatch, tmp_path):
    from app import identity, main
    from app.documents import CSP
    from sqlalchemy.exc import OperationalError
    from contextlib import contextmanager

    @contextmanager
    def unavailable():
        raise OperationalError("connect", {}, OSError("test offline"))
        yield

    monkeypatch.setattr(db, "tx", unavailable)
    monkeypatch.setattr(identity, "tx", unavailable)
    monkeypatch.setattr(main, "_static_dir", lambda: tmp_path)
    (tmp_path / "index.html").write_text("<title>Библиотекарь</title>", encoding="utf-8")
    browser = TestClient(create_app(background=False))
    assert browser.get("/").status_code == 200
    assert browser.get("/setup").status_code == 200
    for path in ("/api/me", "/api/kbs", "/api/admin/settings", "/api/system/state"):
        assert browser.get(path).status_code == 503
    missing_doc = browser.get("/api/documents/md/illegal/")
    assert missing_doc.headers["Content-Security-Policy"] == CSP


@pytest.fixture
def database(monkeypatch, tmp_path):
    url = os.getenv("LIBRARIAN_TEST_DB_URL")
    if not url:
        pytest.skip("LIBRARIAN_TEST_DB_URL is required for the PostgreSQL application test")
    base = make_url(url).set(drivername="postgresql+psycopg")
    server = create_engine(base)
    name = "app_test_" + uuid4().hex
    with server.begin() as conn:
        conn.exec_driver_sql(f"CREATE SCHEMA {name}")
    scoped = base.update_query_dict({"options": f"-csearch_path={name}"})
    monkeypatch.setenv("LIBRARIAN_DB_URL", scoped.render_as_string(hide_password=False))
    monkeypatch.setenv("LIBRARIAN_SECRET_KEY", "private-test-secret")
    monkeypatch.setenv("LIBRARIAN_SETUP_TOKEN", "first-setup")
    monkeypatch.setenv("LIBRARIAN_ENTRY_POINT", str(tmp_path))
    try:
        db.migrate()
        yield
    finally:
        db.engine().dispose()
        with server.begin() as conn:
            conn.exec_driver_sql(f"DROP SCHEMA {name} CASCADE")
        server.dispose()


def test_administrative_workflow_with_contract_validation(database, monkeypatch):
    from app.serve import public_config

    monkeypatch.setenv("LIBRARIAN_LLM_MODE", "off")
    monkeypatch.setenv("LIBRARIAN_TRUSTED_PROXIES", "172.30.0.5")
    server = public_config(create_app(background=False))
    server.load()
    browser = TestClient(server.loaded_app, base_url="https://example.test", client=("172.30.0.5", 50000),
                         headers={"X-Forwarded-For": "192.0.2.39", "X-Forwarded-Proto": "https"})
    assert browser.get("/api/admin/settings").status_code == 401
    profile = browser.get("/api/me")
    assert profile.headers["x-librarian-setup"] == "required"
    assert set(profile.headers["x-librarian-locales"].split(",")) == {"ru", "en"}
    admin = browser.post("/api/auth/setup", json=dict(token="first-setup", username="admin",
                         password="first-password", full_name="Первый администратор"))
    assert admin.status_code == 200, admin.text
    csrf = {"X-CSRF-Token": admin.json()["csrf_token"]}
    secret = "private-model-token"
    changes = {"search.top_k": 24, "search.rrf_k": 0, "search.parent_weight": 7, "search.refinement_weight": 3,
               "models.llm.max_subquestions": 18, "models.llm.timeout_s": 60, "pipeline.concurrency": 0}
    result = browser.patch("/api/admin/settings", headers=csrf, json=changes | {"models.llm.api_key": secret})
    assert result.status_code == 200, result.text
    assert changes.items() <= result.json().items()
    assert secret not in result.text
    assert browser.patch("/api/admin/settings", headers=csrf,
                         json={"search.top_k": 1, "search.parent_weight": 0, "search.refinement_weight": 0}).status_code == 422
    stored = browser.get("/api/admin/settings")
    assert changes.items() <= stored.json().items()
    assert "models.llm.mode" in stored.headers["x-librarian-environment-keys"].split(",")
    for path in ("/api/admin/entry/folders", "/api/admin/users", "/api/admin/kbs", "/api/admin/audit",
                 "/api/admin/pipeline-errors", "/api/system/state", "/api/search/sessions", "/api/kbs"):
        response = browser.get(path)
        assert response.status_code == 200, (path, response.text)
    assert browser.post("/api/admin/settings/check", headers=csrf, json={"target": "entry"}).status_code == 200
    with db.tx() as conn:
        assert conn.execute(text("SELECT DISTINCT address FROM audit_log WHERE action='settings_change'")).scalars().all() == ["192.0.2.39"]
        assert secret not in conn.execute(text("SELECT value::text FROM settings WHERE key='models.llm.api_key'")).scalar_one()
        assert not conn.execute(text("SELECT 1 FROM audit_log a WHERE strpos(row_to_json(a)::text,:s)>0"),
                                {"s": secret}).first()


def test_cache_activation_pins_revision_and_queues_global_reindex(database, tmp_path, monkeypatch):
    from app import config, model_downloads_storage

    browser = TestClient(create_app(background=False))
    login = browser.post("/api/auth/setup", json={"token": "first-setup", "username": "admin",
                         "password": "first-password", "full_name": "Администратор"})
    browser.headers["X-CSRF-Token"] = login.json()["csrf_token"]
    (tmp_path / "docs").mkdir()
    kb = browser.post("/api/admin/kbs", json={"name": "Документы", "description": "Акты", "source_kind": "SUBFOLDER",
                      "source_path": "docs", "is_public": False, "start_immediately": False})
    assert kb.status_code == 200, kb.text
    commit = "b" * 40
    repo = "owner/encoder"
    candidate = {"models.embedding.mode": "local", "models.embedding.source": "cache",
                 "models.embedding.model": repo + "@" + commit}
    def ready(repo_id, revision):
        if (repo_id, revision) != (repo, commit):
            raise FileNotFoundError()
        return {"path": str(tmp_path), "kinds": ["embedding"]}
    monkeypatch.setattr(model_downloads_storage, "get_manifest", ready)
    wrong = browser.patch("/api/admin/settings", json={**candidate, "models.embedding.model": repo + "@" + "d"*40})
    assert wrong.status_code == 422 and wrong.json()["code"] == "MODEL_NOT_INSTALLED"
    assert browser.get("/api/admin/settings").json()["models.embedding.source"] == "image"
    for _ in range(2):
        changed = browser.patch("/api/admin/settings", json=candidate)
        assert changed.status_code == 200 and candidate.items() <= changed.json().items()
    with db.tx() as conn:
        assert candidate.items() <= config.settings(conn).items()
        assert conn.execute(text("SELECT count(*) FROM jobs WHERE type='REINDEX_KB'")).scalar_one() == 1


def test_public_hub_download_and_offline_probe_from_admin_api(database, tmp_path, monkeypatch):
    if os.getenv("LIBRARIAN_TEST_PUBLIC_HUB") != "1":
        pytest.skip("set LIBRARIAN_TEST_PUBLIC_HUB=1 to download the public 0.5 MB test model")
    import time
    import torch

    monkeypatch.setenv("LIBRARIAN_MODEL_CACHE", str(tmp_path / "installed"))
    for key in ("LIBRARIAN_EMBEDDING_MODE", "LIBRARIAN_EMBEDDING_MODEL", "LIBRARIAN_EMBEDDING_SOURCE",
                "LIBRARIAN_HF_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    browser = TestClient(create_app(background=False))
    setup = browser.post("/api/auth/setup", json={"token": "first-setup", "username": "admin",
                         "password": "first-password", "full_name": "Администратор"})
    browser.headers["X-CSRF-Token"] = setup.json()["csrf_token"]
    repo = "hf-internal-testing/tiny-random-bert"
    revision = "f171d7baecaf37b5da5a3616d8833b9969753535"
    url = "/api/admin/models/downloads"
    request = browser.post(url, json={"kind": "embedding", "repo_id": repo, "revision": revision})
    assert request.status_code == 202, request.text
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        catalog = browser.get(url).json()
        if catalog["jobs"][0]["status"] in ("ready", "failed"):
            break
        time.sleep(.25)
    assert catalog["jobs"][0]["status"] == "ready", catalog
    model = catalog["installed"][0]["model"]
    assert model == repo + "@" + revision
    assert browser.get("/api/admin/settings").json()["models.embedding.source"] == "image"
    active = browser.patch("/api/admin/settings", json={"models.embedding.source": "cache",
                                                       "models.embedding.model": model})
    assert active.status_code == 200, active.text
    # Fail the test if inference tries to call the provider after activation.
    import requests
    monkeypatch.setattr(requests.sessions.Session, "send", lambda *a, **kw: pytest.fail("unexpected HF request"))
    threads = torch.get_num_threads()
    try:
        torch.set_num_threads(2)
        check = browser.post("/api/admin/settings/check", json={"target": "embedding"})
        assert check.status_code == 200 and check.json()["details"]["dim"] == 32, check.text
    finally:
        torch.set_num_threads(threads)


def test_legacy_chunk_overlap_on_read_and_patch(database):
    browser = TestClient(create_app(background=False))
    admin = browser.post("/api/auth/setup", json={"token": "first-setup", "username": "admin",
                         "password": "first-password", "full_name": "Администратор"})
    assert admin.status_code == 200, admin.text
    csrf = {"X-CSRF-Token": admin.json()["csrf_token"]}
    target, overlap = "pipeline.chunking.target_size", "pipeline.chunking.overlap"
    with db.tx() as conn:
        conn.execute(text("""INSERT INTO settings (key, value, updated_at)
                             VALUES (:t,'200.0',now()), (:o,'250',now())"""), {"t": target, "o": overlap})
    url = "/api/admin/settings"
    values = browser.get(url).json()
    assert values[target] == 200 and isinstance(values[target], int)
    assert values[overlap] == 199
    unchanged = browser.patch(url, headers=csrf, json={"search.rrf_k": 2000})
    assert unchanged.status_code == 200 and unchanged.json()[overlap] == 199
    with db.tx() as conn:
        assert conn.execute(text("SELECT value FROM settings WHERE key=:o"), {"o": overlap}).scalar_one() == 250
    assert browser.patch(url, headers=csrf, json={target: 199}).status_code == 422
    assert browser.patch(url, headers=csrf, json={overlap: 200}).status_code == 422
    changed = browser.patch(url, headers=csrf, json={target: 400})
    assert changed.status_code == 200 and changed.json()[overlap] == 199
    assert browser.get(url).json()[overlap] == 199


def test_native_llm_timeout_limit_on_patch_probe_and_stream(database, monkeypatch):
    import time
    from app import models
    from app.search_timeouts import MAX_LLM_TIMEOUT

    key = "models.llm.timeout_s"
    url = "/api/admin/settings"
    browser = TestClient(create_app(background=False))
    admin = browser.post("/api/auth/setup", json={"token": "first-setup", "username": "admin",
                         "password": "first-password", "full_name": "Администратор"})
    assert admin.status_code == 200, admin.text
    csrf = {"X-CSRF-Token": admin.json()["csrf_token"]}
    monkeypatch.setenv("LIBRARIAN_LLM_MODE", "local")
    saved = browser.patch(url, headers=csrf, json={key: MAX_LLM_TIMEOUT})
    assert saved.status_code == 200 and saved.json()[key] == MAX_LLM_TIMEOUT
    for invalid in (MAX_LLM_TIMEOUT + 1, 10**400):
        assert browser.patch(url, headers=csrf, json={key: invalid}).status_code == 422
    with db.tx() as conn:
        assert conn.execute(text("SELECT value FROM settings WHERE key=:k"), {"k": key}).scalar_one() == MAX_LLM_TIMEOUT
        conn.execute(text("UPDATE settings SET value=CAST(:v AS jsonb) WHERE key=:k"), {"k": key, "v": str(10**400)})
    assert browser.get(url).json()[key] == MAX_LLM_TIMEOUT

    def quick_reply(question, bases, settings):
        assert settings[key] == MAX_LLM_TIMEOUT
        # Use the normal model lane and Future wait while avoiding a checkpoint download.
        models._limited("llm", settings, settings[key], lambda: time.sleep(0.02))
        return models.as_is(question), None

    monkeypatch.setattr(models, "decompose_result", quick_reply)
    probe = browser.post(url + "/check", headers=csrf, json={"target": "llm"})
    assert probe.status_code == 200 and probe.json()["ok"]
    search = browser.post("/api/search", headers=csrf, json={"question": "Тестовый вопрос?"})
    assert search.status_code == 200, search.text
    events = browser.get(search.json()["stream_url"])
    assert "event: search.done" in events.text
