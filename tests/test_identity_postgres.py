"""Exercise the auth API with real row locks, constraints and PostgreSQL transactions."""
import os
from contextlib import contextmanager
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.responses import JSONResponse
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app import identity
from app.errors import AppError


@pytest.fixture
def environment(monkeypatch):
    url = os.environ.get("LIBRARIAN_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set LIBRARIAN_TEST_DATABASE_URL to run PostgreSQL auth integration tests")
    parsed = make_url(url)
    if parsed.drivername in {"postgresql", "postgres"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    engine = create_engine(parsed)
    schema = "identity_test_" + uuid4().hex
    with engine.begin() as conn:
        conn.exec_driver_sql(f"CREATE SCHEMA {schema}")

    @contextmanager
    def isolated():
        with engine.begin() as conn:
            conn.exec_driver_sql(f"SET LOCAL search_path TO {schema}")
            yield conn

    try:
        # Bootstrap the test namespace from the migration shipped with this application.
        from app import db
        monkeypatch.setattr(db, "tx", isolated)
        db.migrate()
        monkeypatch.setattr(identity, "tx", isolated)
        monkeypatch.setenv("LIBRARIAN_SECRET_KEY", "test-secret")
        monkeypatch.setenv("LIBRARIAN_SETUP_TOKEN", "setup-token")
        api = FastAPI()
        api.include_router(identity.router)
        from app.transport import bind_contracts
        bind_contracts(api)

        @api.exception_handler(AppError)
        async def handle_error(request, error):
            return JSONResponse(status_code=error.status, content=error.payload())

        with TestClient(api, base_url="https://example.test") as browser:
            yield browser, isolated
    finally:
        with engine.begin() as conn:
            conn.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")
        engine.dispose()


def bootstrap(browser):
    body = {"username": "admin", "full_name": "Первый администратор", "password": "strong-pass",
            "token": "setup-token"}
    assert browser.get("/api/me").headers["X-Librarian-Setup"] == "required"
    first = browser.post("/api/auth/setup", json=body)
    assert first.status_code == 200, first.text
    assert all(attr in first.headers["set-cookie"].lower() for attr in ("secure", "httponly", "samesite=lax"))
    assert browser.post("/api/auth/setup", json=body).status_code == 404
    assert browser.get("/api/me").headers["X-Librarian-Setup"] == "complete"
    return {"X-CSRF-Token": first.json()["csrf_token"]}


def test_keys_access_and_audit(environment):
    browser, database = environment
    csrf = bootstrap(browser)
    assert browser.post("/api/me/key").status_code == 403
    key = browser.post("/api/me/key", headers=csrf).json()
    owner_show = browser.post("/api/me/key/reveal", headers=csrf, json={"password": "strong-pass"})
    assert owner_show.status_code == 200
    clear = owner_show.json()["value"]
    assert clear.startswith(key["prefix"]) and len(clear) == 47
    uid = browser.get("/api/admin/users").json()[0]["id"]
    detail = browser.get("/api/admin/users/" + uid)
    assert detail.headers["X-API-Key-Id"] == key["id"]
    assert detail.json()["created_at"] and not detail.json()["is_service"]
    bot = {"username": "bot", "full_name": "MCP", "role": "ADMIN", "is_service": True}
    assert browser.post("/api/admin/users", headers=csrf, json=bot).status_code == 200
    records = browser.get("/api/admin/users?role=ADMIN").json()
    assert {r["username"]: r["is_service"] for r in records} == {"admin": False, "bot": True}
    assert browser.patch("/api/admin/users/" + uid, headers=csrf, json={"role": "USER"}).status_code == 409
    assert browser.get("/api/admin/users/" + uid + "/key").json()["value"] == clear
    bearer = {"Authorization": "Bearer " + clear}
    assert browser.get("/api/me", headers=bearer).json()["csrf_token"] is None
    assert browser.delete("/api/admin/keys/" + key["id"], headers=csrf).status_code == 200
    assert browser.get("/api/me", headers=bearer).status_code == 401
    with database() as conn:
        actions = conn.execute(text("SELECT action FROM audit_log")).scalars().all()
        assert {"key_show", "key_show_admin", "key_revoke", "auth_denied"} <= set(actions)
        assert not conn.execute(text("SELECT 1 FROM audit_log a WHERE strpos(row_to_json(a)::text,:key)>0"),
                                {"key": clear}).first()


def test_failed_login_counter_and_service_account(environment):
    browser, database = environment
    csrf = bootstrap(browser)
    service = {"username": "agent", "full_name": "Агент", "role": "USER", "is_service": True}
    created = browser.post("/api/admin/users", headers=csrf, json=service)
    assert created.status_code == 200
    uid = created.json()["id"]
    assert browser.post("/api/admin/users/" + uid + "/keys", headers=csrf).status_code == 200
    clear = browser.get("/api/admin/users/" + uid + "/key").json()["value"]
    assert browser.get("/api/me", headers={"Authorization": "Bearer " + clear}).json()["username"] == "agent"
    assert browser.get("/api/admin/users", headers={"Authorization": "Bearer " + clear}).status_code == 403
    assert browser.post("/api/auth/logout", headers=csrf).status_code == 200
    assert browser.get("/api/me").json()["anonymous"]
    assert browser.post("/api/auth/login", json={"username": "agent", "password": "anything"}).status_code == 401
    for _ in range(5):
        assert browser.post("/api/auth/login", json={"username": "admin", "password": "wrong"}).status_code == 401
    with database() as conn:
        first_until = conn.execute(text("SELECT blocked_until FROM users WHERE username='admin'")).scalar_one()
    assert browser.post("/api/auth/login", json={"username": "admin", "password": "strong-pass"}).status_code == 401
    with database() as conn:
        row = conn.execute(text("SELECT blocked_until,failed_attempts FROM users WHERE username='admin'")).one()
        assert row.blocked_until == first_until and row.failed_attempts == 5


def test_access_changes_and_password_workflow(environment):
    browser, database = environment
    csrf = bootstrap(browser)
    body = {"username": "reader", "full_name": "Читатель", "role": "USER", "password": "initial-password"}
    uid = browser.post("/api/admin/users", headers=csrf, json=body).json()["id"]
    authorized = identity.Principal(kind="user", user_id=uid, role="USER")
    anonymous = identity.Principal()
    private, public = uuid4(), uuid4()
    with database() as conn:
        for kid, name, exposed in [(private, "Личная", False), (public, "Открытая", True)]:
            conn.execute(text("""INSERT INTO knowledge_bases
              (id,name,description,source_kind,source_path,status,is_public,indexing_settings,created_at,updated_at)
              VALUES (:id,:name,'','SUBFOLDER',:name,'READY',:public,'{}',now(),now())"""),
                         {"id": kid, "name": name, "public": exposed})
    assert anonymous.visible_kb_ids() == [str(public)]
    assert not authorized.can(private)
    with database() as conn:
        conn.execute(text("""INSERT INTO kb_permissions (id,kb_id,user_id,granted_at)
                            VALUES (:id,:kb,:uid,now())"""), {"id": uuid4(), "kb": private, "uid": uid})
        conn.execute(text("UPDATE knowledge_bases SET is_public=false WHERE id=:kb"), {"kb": public})
    assert authorized.can(private) and not anonymous.can(public)
    with TestClient(browser.app, base_url="https://example.test") as user:
        sign_in = user.post("/api/auth/login", json={"username": "READER", "password": body["password"]})
        assert sign_in.json()["must_change_password"]
        user_csrf = {"X-CSRF-Token": sign_in.json()["csrf_token"]}
        assert user.post("/api/me/key", headers=user_csrf).status_code == 403
        same = user.post("/api/me/password", json={"current_password": body["password"],
                         "new_password": body["password"]}, headers=user_csrf)
        assert same.status_code == 422
        assert user.get("/api/me").json()["must_change_password"]
        assert user.post("/api/me/password", json={"current_password": body["password"],
                         "new_password": "replacement-password"}, headers=user_csrf).status_code == 200
        assert not user.get("/api/me").json()["must_change_password"]
        assert user.post("/api/me/key", headers=user_csrf).status_code == 200
        assert browser.patch("/api/admin/users/" + uid, headers=csrf, json={"is_active": False}).status_code == 200
        assert user.get("/api/me").status_code == 401
        assert not authorized.can(private)
        assert browser.patch("/api/admin/users/" + uid, headers=csrf, json={"is_active": True}).status_code == 200
        assert user.get("/api/me").status_code == 401
        new_login = user.post("/api/auth/login", json={"username": "reader", "password": "replacement-password"})
        assert new_login.status_code == 200 and user.get("/api/me").status_code == 200


def test_logout_revokes_only_the_current_cookie_after_password_change(environment):
    browser, database = environment
    first_csrf = bootstrap(browser)
    original = browser.cookies.get(identity.COOKIE)
    with TestClient(browser.app, base_url="https://example.test") as second:
        session = second.post("/api/auth/login", json={"username": "admin", "password": "strong-pass"})
        second_csrf = {"X-CSRF-Token": session.json()["csrf_token"]}
        changed = second.post("/api/me/password", headers=second_csrf,
                              json={"current_password": "strong-pass", "new_password": "another-strong-pass"})
        assert changed.status_code == 200
        assert browser.get("/api/me").status_code == 200
        assert browser.post("/api/auth/logout", headers=first_csrf).status_code == 200
        assert browser.get("/api/me", headers={"Cookie": identity.COOKIE + "=" + original}).status_code == 401
        assert second.get("/api/me").status_code == 200
    with database() as conn:
        assert conn.execute(text("SELECT count(*) FROM audit_log WHERE action='logout' AND object_type='session'")).scalar() == 1


def test_role_change_applies_to_existing_key_and_session(environment):
    owner, db_scope = environment
    bad = owner.post("/api/auth/setup", json={"token": "incorrect", "username": "initial",
                     "full_name": "Первый пользователь", "password": "initial-password"})
    assert bad.status_code == 400 and owner.get("/api/me").headers["X-Librarian-Setup"] == "required"
    csrf = bootstrap(owner)
    owner_id = owner.get("/api/admin/users").json()[0]["id"]
    user = owner.post("/api/admin/users", headers=csrf, json={"username": "staff", "full_name": "Сотрудник",
                      "role": "USER", "password": "staff-password", "must_change_password": False}).json()
    user_url = "/api/admin/users/" + user["id"]
    key_info = owner.post(user_url + "/keys", headers=csrf).json()
    key = owner.get(user_url + "/key").json()["value"]
    bearer = {"Authorization": "Bearer " + key}
    with TestClient(owner.app, base_url="https://example.test") as cookie_client:
        logged = cookie_client.post("/api/auth/login", json={"username": "staff", "password": "staff-password"})
        headers = {"X-CSRF-Token": logged.json()["csrf_token"]}
        assert cookie_client.get("/api/admin/users").status_code == 403
        assert cookie_client.post(f"/api/admin/users/{owner_id}/keys", headers=headers).status_code == 403
        assert cookie_client.patch(user_url, headers=bearer, json={"role": "ADMIN"}).status_code == 403
        assert owner.patch(user_url, headers=csrf, json={"role": "ADMIN"}).status_code == 200
        assert cookie_client.get("/api/admin/users").status_code == 200
        assert cookie_client.get("/api/admin/users", headers=bearer).status_code == 200
        assert owner.patch(user_url, headers=csrf, json={"role": "USER"}).status_code == 200
        assert cookie_client.get("/api/admin/users").status_code == 403
        assert cookie_client.delete("/api/admin/keys/" + key_info["id"], headers=bearer).status_code == 403
        assert cookie_client.get("/api/me", headers=bearer).json()["role"] == "USER"
        assert owner.delete("/api/admin/keys/" + key_info["id"], headers=csrf).status_code == 200
        assert cookie_client.get("/api/admin/users", headers=bearer).status_code == 401
    with db_scope() as conn:
        assert not conn.execute(text("SELECT 1 FROM api_keys WHERE user_id=:id"), {"id": owner_id}).first()
        assert conn.execute(text("SELECT count(*) FROM users")).scalar_one() == 2


def test_password_policy_and_names_across_account_lifecycle(environment):
    browser, database = environment
    name, full = "ю" * 201, "Оператор архива " * 100
    setup = browser.post("/api/auth/setup", json={"token": "setup-token", "username": name,
                         "full_name": full, "password": "я"})
    assert setup.status_code == 200 and setup.json()["full_name"] == full.strip()
    csrf = {"X-CSRF-Token": setup.json()["csrf_token"]}
    created = browser.post("/api/admin/users", headers=csrf, json={"username": "member",
                           "full_name": full, "role": "USER", "password": "1"})
    assert created.status_code == 200
    # Let PostgreSQL assess its compressed B-tree index tuple, rather than guessing a character cap.
    import secrets
    too_large = browser.post("/api/admin/users", headers=csrf, json={
        "username": secrets.token_urlsafe(16384), "full_name": "Оператор", "role": "USER", "password": "я"})
    assert too_large.status_code == 422 and too_large.json()["code"] == "USERNAME_INDEX_LIMIT"
    uid = created.json()["id"]
    secret = "Ж🚀 " * 1500 + "конец"
    assert browser.patch("/api/admin/users/" + uid, headers=csrf, json={"password": secret}).status_code == 200
    with database() as conn:
        old_hash = conn.execute(text("SELECT password_hash FROM users WHERE username=:name"), {"name": name}).scalar_one()
        conn.execute(text("INSERT INTO settings(key,value,updated_at) VALUES ('security.password_min_length','250',now())"))
    # Saved policies only apply when choosing a new password. Login never rehashes it.
    assert browser.post("/api/auth/login", json={"username": name, "password": "я"}).status_code == 200
    with database() as conn:
        assert conn.execute(text("SELECT password_hash FROM users WHERE username=:name"), {"name": name}).scalar_one() == old_hash
    with TestClient(browser.app, base_url="https://example.test") as member:
        bad = member.post("/api/auth/login", json={"username": "member", "password": secret[:-1] + "!"})
        assert bad.status_code == 401
        good = member.post("/api/auth/login", json={"username": "member", "password": secret})
        headers = {"X-CSRF-Token": good.json()["csrf_token"]}
        assert member.post("/api/me/password", headers=headers,
                           json={"current_password": secret, "new_password": "Ж"}).status_code == 422
        with database() as conn:
            conn.execute(text("DELETE FROM settings WHERE key='security.password_min_length'"))
        assert member.post("/api/me/password", headers=headers,
                           json={"current_password": secret, "new_password": "Ж"}).status_code == 200
        identity.reset_password("member", "🚀")
        assert member.post("/api/auth/login", json={"username": "member", "password": "🚀"}).status_code == 200


def test_generated_secret_is_only_returned_by_creation(environment):
    browser, database = environment
    csrf = bootstrap(browser)
    body = {"username": "usual", "full_name": "Оператор", "role": "USER"}
    standard = browser.post("/api/admin/users", headers=csrf, json=body)
    assert standard.status_code == 200
    assert standard.headers["X-Generated-Password"] == standard.json()["generated_password"]
    with database() as conn:
        conn.execute(text("INSERT INTO settings(key,value,updated_at) VALUES ('security.password_min_length','70000',now())"))
    created = browser.post("/api/admin/users", headers=csrf, json={**body, "username": "long"})
    assert created.status_code == 200 and created.headers["Cache-Control"] == "no-store"
    secret = created.json()["generated_password"]
    assert len(secret) == 70000 and "X-Generated-Password" not in created.headers
    assert "generated_password" not in browser.get("/api/admin/users/" + created.json()["id"]).json()
    assert all("generated_password" not in row for row in browser.get("/api/admin/users").json())
    with database() as conn:
        assert not conn.execute(text("SELECT 1 FROM audit_log a WHERE strpos(row_to_json(a)::text,:pw)>0"),
                                {"pw": secret}).first()
    assert browser.post("/api/auth/login", json={"username": "long", "password": secret}).status_code == 200
