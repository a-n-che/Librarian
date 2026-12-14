import json
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from cryptography.exceptions import InvalidTag
from starlette.requests import Request

from app import identity
from app.errors import AppError


@pytest.fixture(autouse=True)
def signing_key(monkeypatch):
    monkeypatch.setenv("LIBRARIAN_SECRET_KEY", "unit-test-secret-for-session-and-key-derivation")


def test_signed_session_and_csrf_are_independent():
    uid = UUID(int=1)
    cfg = {"security.session_hours": 12, "security.remember_days": 30}
    first = identity._issue_session(uid, False, uuid4())
    second = identity._issue_session(uid, False, uuid4())
    assert first != second
    assert identity._session(first, cfg)[0] == uid
    assert identity._digest("csrf", first) != identity._digest("csrf", second)
    body, _ = first.split(".")
    with pytest.raises(AppError) as exc:
        identity._session(body + "." + identity._digest("csrf", body), cfg)
    assert exc.value.status == 401


def test_session_limits_and_expiry():
    cfg = {"security.session_hours": 2, "security.remember_days": 7}
    assert identity._lifetime(cfg, True) == 7 * 86400
    assert identity._lifetime(cfg, False) == 2 * 3600
    stamp = int(datetime.now(UTC).timestamp()) - 7201
    encoded = identity._encode(json.dumps([str(UUID(int=1)), stamp, False, "nonce"]).encode())
    with pytest.raises(AppError):
        identity._session(encoded + "." + identity._digest("session", encoded), cfg)


def test_api_key_encryption_is_randomized_and_bound_to_owner():
    uid = UUID(int=9)
    key = "lbk-" + "x" * 43
    first, second = (identity._encrypt_key(key, uid) for _ in range(2))
    assert first != second
    assert identity._decrypt_key(first, uid) == key
    assert identity._digest("lookup", key) != first
    with pytest.raises(InvalidTag):
        identity._decrypt_key(first, UUID(int=10))


def test_missing_key_fails_closed(monkeypatch):
    monkeypatch.delenv("LIBRARIAN_SECRET_KEY")
    with pytest.raises(AppError) as exc:
        identity.derived_key("session")
    assert exc.value.status == 503


@pytest.mark.parametrize("scheme,forwarded,expected", [
    ("http", "", False), ("http", "https", True), ("https", "http", True),
])
def test_secure_cookie_behind_proxy(scheme, forwarded, expected):
    request = Request({"type": "http", "scheme": scheme, "path": "/", "query_string": b"",
                       "headers": [(b"x-forwarded-proto", forwarded.encode())]})
    assert identity._secure_cookie(request) is expected


def test_acl_database_error_remains_unavailable(monkeypatch):
    from sqlalchemy.exc import OperationalError

    def unavailable(*args):
        raise OperationalError("SELECT", {}, RuntimeError("database unavailable"))

    monkeypatch.setattr(identity.Principal, "_accessible", unavailable)
    with pytest.raises(AppError) as exc:
        identity.Principal().can(uuid4(), conn=object())
    assert exc.value.status == 503 and exc.value.code == "DB_UNAVAILABLE"


def test_full_unicode_password_and_existing_argon2_hash():
    from app.config import defaults
    from app.contracts import openapi, schema

    cfg = defaults()
    assert cfg["security.password_min_length"] == 1
    assert identity._check_password("я", identity._password_hash("я", cfg))
    long = "👩🏽‍💻Приём  " * 500
    encoded = identity._password_hash(long + "А", cfg)
    assert encoded.startswith("$argon2id$")
    assert not identity._check_password(long + "Б", encoded)
    assert identity._check_password(long + "А", encoded)
    old_hash = identity.HASHER.hash(" ранее созданный ")
    assert identity._check_password(" ранее созданный ", old_hash)
    assert not identity._check_password("ранее созданный", old_hash)
    with pytest.raises(AppError):
        identity._password_hash("", cfg)
    policy = schema("settings")["properties"]["security.password_min_length"]
    assert policy["minimum"] == 1 and policy["maximum"] > 128
    http = openapi()["components"]["schemas"]
    for obj in ("SetupRequest", "UserCreateRequest", "UserPatchRequest", "LoginRequest", "PasswordChangeRequest"):
        for key, spec in http[obj]["properties"].items():
            if key in ("password", "new_password", "current_password", "username", "full_name"):
                assert spec["minLength"] == 1 and "maxLength" not in spec


def test_blank_account_names_cannot_be_saved():
    import pydantic

    for invalid in ("", " \t", "a\x00b"):
        with pytest.raises(pydantic.ValidationError):
            identity.UserCreate(username=invalid, full_name="Оператор", role="USER")
        with pytest.raises(pydantic.ValidationError):
            identity.UserPatch(full_name=invalid)


def test_generated_password_accounts_for_transport_overhead(monkeypatch):
    from app import transport
    monkeypatch.setattr(transport, "BODY_LIMIT", 128)
    assert len(identity._generated_password("а", 90)) == 90
    with pytest.raises(AppError) as exc:
        identity._generated_password("👩" * 10, 90)
    assert exc.value.code == "PASSWORD_LOGIN_SIZE"
