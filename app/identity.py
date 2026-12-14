"""Session, API key, account and knowledge-base access control (С-3)."""
from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import hmac
import json
import os
import secrets
from typing import Annotated, Literal
from uuid import UUID

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from argon2.low_level import lib as argon2_limits
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import APIRouter, Request, Response
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from app.config import settings
from app.db import tx, uuid7
from app.errors import AppError

router = APIRouter()
COOKIE = "librarian_session"
# The previous generator accepted up to 128 random bytes -> 171 unpadded Base64 characters.
LEGACY_GENERATED_HEADER_LENGTH = 171
HASHER = PasswordHasher()
# Spend the same hash-verification budget for unknown accounts.
DUMMY_HASH = HASHER.hash(secrets.token_urlsafe(32))
Role = Literal["ADMIN", "USER"]


def _encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _decode(value: str) -> bytes:
    return base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)


def derived_key(purpose: str) -> bytes:
    secret = os.getenv("LIBRARIAN_SECRET_KEY")
    if not secret:
        raise AppError(503, "SECRET_REQUIRED", "Не задан LIBRARIAN_SECRET_KEY.")
    return hmac.digest(secret.encode(), ("librarian/v1/" + purpose).encode(), "sha256")


def _digest(purpose: str, value: str) -> str:
    return _encode(hmac.digest(derived_key(purpose), value.encode(), "sha256"))


def _equal(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode(), right.encode())


def _unauthorized() -> AppError:
    return AppError(401, "AUTH_REQUIRED", "Требуется вход. Проверьте учётные данные.")


def _issue_session(user_id, remember: bool, login_event_id: UUID) -> str:
    payload = [str(user_id), int(datetime.now(UTC).timestamp()), remember, str(login_event_id)]
    encoded = _encode(json.dumps(payload, separators=(",", ":")).encode())
    return encoded + "." + _digest("session", encoded)


def _session(token: str, cfg: dict) -> tuple[UUID, datetime, bool, UUID]:
    try:
        encoded, sig = token.split(".")
        if not _equal(sig, _digest("session", encoded)):
            raise ValueError()
        uid, stamp, remember, event_id = json.loads(_decode(encoded))
        if type(remember) is not bool or type(stamp) is not int:
            raise ValueError()
        issued = datetime.fromtimestamp(stamp, UTC)
        limit = _lifetime(cfg, remember)
        if not 0 <= (datetime.now(UTC) - issued).total_seconds() < limit:
            raise ValueError()
        return UUID(uid), issued, remember, UUID(event_id)
    except (ValueError, TypeError, OverflowError, OSError):
        raise _unauthorized() from None


def _lifetime(cfg: dict, remember: bool) -> int:
    if remember:
        return int(cfg["security.remember_days"]) * 86400
    return int(cfg["security.session_hours"]) * 3600


def _active(row) -> bool:
    return bool(row and row["is_active"] and
                (row["blocked_until"] is None or row["blocked_until"] <= datetime.now(UTC)))


def _audit(conn, request, action, actor=None, *, result="SUCCESS", object_type=None, object_id=None):
    from app.audit import record

    return record(conn, action, actor_type="USER" if actor else "SERVICE",
           actor_id=actor.user_id if actor else None, actor_name=actor.username if actor else "anonymous",
           address=request.client.host if request and request.client else None,
           object_type=object_type, object_id=str(object_id) if object_id else None, result=result)


@dataclass(frozen=True)
class Principal:
    kind: str = "anonymous"
    via: str = "none"
    user_id: str | None = None
    username: str | None = None
    role: str | None = None
    full_name: str | None = None
    is_service: bool = False
    must_change_password: bool = False
    can_search_anonymously: bool = False
    session: dict | None = None

    def _accessible(self, conn, kb_id=None):
        # Recheck live state for deferred work and for history/document reads.
        if self.kind == "anonymous":
            if not settings(conn)["security.allow_anonymous_search"]:
                return []
            where = "k.is_public"
        elif self.user_id:
            where = """EXISTS (SELECT 1 FROM users u WHERE u.id=:uid AND u.is_active
                      AND (u.blocked_until IS NULL OR u.blocked_until <= now())
                      AND (u.role='ADMIN' OR k.is_public OR EXISTS (
                        SELECT 1 FROM kb_permissions p WHERE p.user_id=u.id AND p.kb_id=k.id)))"""
        else:
            return []
        if kb_id is not None:
            where += " AND k.id=:kid"
        return conn.execute(text("SELECT k.id FROM knowledge_bases k WHERE " + where),
                            {"uid": self.user_id, "kid": kb_id}).scalars().all()

    def can(self, kb_id, conn=None) -> bool:
        try:
            kid = UUID(str(kb_id))
        except ValueError:
            return False
        try:
            if conn is not None:
                return bool(self._accessible(conn, kid))
            with tx() as connection:
                return bool(self._accessible(connection, kid))
        except SQLAlchemyError as exc:
            raise AppError(503, "DB_UNAVAILABLE", "Метабаза временно недоступна.") from exc

    def visible_kb_ids(self, conn=None) -> list[str]:
        if conn is not None:
            return [str(k) for k in self._accessible(conn)]
        with tx() as connection:
            return self.visible_kb_ids(connection)


def _user(row, via, cfg, session=None):
    return Principal(kind="user", via=via, user_id=str(row["id"]), username=row["username"],
                     full_name=row["full_name"], role=row["role"], is_service=row["is_service"],
                     must_change_password=row["must_change_password"],
                     can_search_anonymously=cfg["security.allow_anonymous_search"], session=session)


def principal(request: Request) -> Principal:
    authorization = request.headers.get("authorization")
    cookie = request.cookies.get(COOKIE)
    with tx() as conn:
        cfg = settings(conn)
        if authorization is not None:
            scheme, _, key = authorization.partition(" ")
            row = None
            if scheme.lower() == "bearer" and key.startswith("lbk-") and len(key) == 47:
                row = conn.execute(text("""SELECT u.*, k.id AS kid FROM api_keys k JOIN users u
                                         ON u.id=k.user_id WHERE k.key_lookup=:lookup AND k.is_active"""),
                                   {"lookup": _digest("lookup", key)}).mappings().first()
            if _active(row):
                conn.execute(text("""UPDATE api_keys SET last_used_at=now() WHERE id=:id
                             AND (last_used_at IS NULL OR last_used_at < now()-interval '1 minute')"""),
                             {"id": row["kid"]})
                p = _user(row, "key", cfg)
            else:
                _audit(conn, request, "auth_denied", result="DENIED")
                p = None
        elif cookie is not None:
            uid, issued, remember, session_id = _session(cookie, cfg)
            # A copied cookie must be rejected after logout, including across app restarts.
            # Reuse the existing audit events and fail closed if retention erased the evidence.
            row = conn.execute(text("""SELECT u.* FROM users u JOIN audit_log issued
                ON issued.actor_id=u.id AND issued.id=:sid AND issued.action IN ('login','setup_completed')
                WHERE u.id=:id AND NOT EXISTS (SELECT 1 FROM audit_log revoked
                   WHERE revoked.actor_id=u.id AND revoked.action='logout'
                   AND revoked.object_type='session' AND revoked.object_id=:object_id)
                AND NOT EXISTS (SELECT 1 FROM audit_log blocked WHERE blocked.action='user_block'
                   AND blocked.object_type='user' AND blocked.object_id=:user_object
                   AND blocked.occurred_at >= issued.occurred_at)"""),
                {"id": uid, "sid": session_id, "object_id": str(session_id),
                 "user_object": str(uid)}).mappings().first()
            if not _active(row) or row["is_service"]:
                raise _unauthorized()
            request.state.librarian_session_id = session_id
            if request.method not in {"GET", "HEAD", "OPTIONS"}:
                if not _equal(request.headers.get("X-CSRF-Token", ""), _digest("csrf", cookie)):
                    raise AppError(403, "CSRF_INVALID", "Не удалось подтвердить запрос браузера.")
            p = _user(row, "session", cfg, {"issued_at": issued.isoformat(), "remember": remember})
        else:
            return Principal(can_search_anonymously=cfg["security.allow_anonymous_search"])
    if p is None:
        raise _unauthorized()
    if p.must_change_password and not p.is_service and request.url.path not in {
        "/api/me", "/api/me/password", "/api/auth/logout"
    }:
        raise AppError(403, "PASSWORD_CHANGE_REQUIRED", "Сначала смените временный пароль.")
    return p


def authenticated(request: Request) -> Principal:
    p = principal(request)
    if p.kind != "user":
        raise _unauthorized()
    return p


def admin(request: Request) -> Principal:
    p = authenticated(request)
    if p.role != "ADMIN":
        raise AppError(403, "ADMIN_REQUIRED", "Требуются права администратора.")
    return p


def _account_name(value):
    value = value.strip()
    if not value or "\x00" in value:
        raise ValueError("Укажите непустое имя без нулевого символа.")
    return value


AccountName = Annotated[str, Field(min_length=1), AfterValidator(_account_name)]
Password = Annotated[str, Field(min_length=1)]


class Login(BaseModel):
    username: AccountName
    password: Password
    remember: bool = False


class Setup(BaseModel):
    token: str = Field(min_length=1)
    username: AccountName
    password: Password
    full_name: AccountName


class PasswordChange(BaseModel):
    current_password: Password
    new_password: Password


class Reveal(BaseModel):
    password: Password


class UserCreate(BaseModel):
    username: AccountName
    full_name: AccountName
    role: Role
    generate_password: bool = True
    password: Password | None = None
    must_change_password: bool = True
    is_service: bool = False


class UserPatch(BaseModel):
    full_name: AccountName | None = None
    role: Role | None = None
    is_active: bool | None = None
    password: Password | None = None
    must_change_password: bool | None = None


def _check_password(clear, hashed):
    try:
        return HASHER.verify(hashed, clear)
    except (VerificationError, ValueError):
        return False


def _password_hash(password, cfg):
    if not password or len(password) < cfg["security.password_min_length"]:
        raise AppError(422, "PASSWORD_TOO_SHORT", "Пароль короче установленного минимума.")
    encoded = password.encode("utf-8")
    if len(encoded) > argon2_limits.ARGON2_MAX_PWD_LENGTH:
        raise AppError(422, "PASSWORD_TOO_LARGE", "Размер пароля в байтах превышает предел Argon2id.")
    return HASHER.hash(encoded)


def _generated_password(username, minimum):
    from app.transport import BODY_LIMIT

    # The generated ASCII token has no JSON escapes. Include the actual UTF-8
    # username and field syntax needed by the next login before allocating it.
    envelope = json.dumps({"username": username, "password": ""}, ensure_ascii=False, separators=(",", ":"))
    length = max(32, minimum)
    if length > BODY_LIMIT - len(envelope.encode("utf-8")):
        raise AppError(422, "PASSWORD_LOGIN_SIZE", "С таким логином и минимальной длиной пароль не помещается в запрос входа.")
    return secrets.token_urlsafe((length * 3 + 3) // 4)[:length]


def _profile(p, cfg, token=None):
    reply = {"anonymous": p.kind == "anonymous", "csrf_token": _digest("csrf", token) if token else None}
    reply["language"] = cfg["ui.default_language"]
    if cfg.get("ui.default_theme") in {"light", "dark"}:
        reply["theme"] = cfg["ui.default_theme"]
    if p.kind == "user":
        reply.update(username=p.username, full_name=p.full_name, role=p.role,
                     must_change_password=p.must_change_password)
    return reply


def _secure_cookie(request):
    # The proxy indication may only strengthen the Secure flag.
    return request.scope.get("scheme") == "https" or request.headers.get("x-forwarded-proto", "").lower() == "https"


def _new_session(request, response, row, cfg, login_event_id, remember=False):
    token = _issue_session(row["id"], remember, login_event_id)
    response.set_cookie(COOKIE, token, max_age=_lifetime(cfg, remember), httponly=True,
                        secure=_secure_cookie(request), samesite="lax", path="/")
    response.headers["Cache-Control"] = "no-store"
    return _profile(_user(row, "session", cfg), cfg, token)


@router.post("/api/auth/login", operation_id="login")
def login(body: Login, request: Request, response: Response):
    with tx() as conn:
        cfg = settings(conn)
        row = conn.execute(text("SELECT * FROM users WHERE lower(username)=lower(:name) FOR UPDATE"),
                           {"name": body.username.strip()}).mappings().first()
        matches = _check_password(body.password, row["password_hash"] if row else DUMMY_HASH)
        actor = _user(row, "session", cfg) if row else None
        if _active(row) and not row["is_service"] and matches:
            conn.execute(text("""UPDATE users SET failed_attempts=0, blocked_until=NULL,
                              last_login_at=now() WHERE id=:id"""), {"id": row["id"]})
            event = _audit(conn, request, "login", actor)
            return _new_session(request, response, row, cfg, event, body.remember)
        if _active(row) and not row["is_service"]:
            attempts = (0 if row["blocked_until"] is not None else row["failed_attempts"]) + 1
            until = None
            if attempts >= cfg["security.login_max_attempts"]:
                now = datetime.now(UTC)
                minutes = cfg["security.login_block_minutes"]
                latest = datetime.max.replace(tzinfo=UTC)
                until = latest if minutes > (latest - now) // timedelta(minutes=1) else now + timedelta(minutes=minutes)
                _audit(conn, request, "login_blocked", actor, result="DENIED")
            conn.execute(text("UPDATE users SET failed_attempts=:n, blocked_until=:until WHERE id=:id"),
                         {"id": row["id"], "n": attempts, "until": until})
        _audit(conn, request, "login_failed", actor, result="DENIED")
    raise _unauthorized()


def _lock_accounts(conn):
    # Serialize bootstrap, login-name uniqueness and last-admin invariants.
    conn.execute(text("SELECT pg_advisory_xact_lock(31827321)"))


def _insert_user(conn, name, full_name, role, password, must_change, is_service):
    name = name.strip()
    if not name or not full_name.strip():
        raise AppError(422, "EMPTY_NAME", "Заполните логин и полное имя.")
    if conn.execute(text("SELECT 1 FROM users WHERE lower(username)=lower(:name)"),
                    {"name": name}).first():
        raise AppError(409, "USERNAME_TAKEN", "Этот логин уже используется.")
    try:
        return conn.execute(text("""INSERT INTO users
             (id, username, full_name, role, password_hash, must_change_password, is_service, created_at, updated_at)
             VALUES (:id,:name,:full,:role,:hash,:must_change,:is_service,now(),now()) RETURNING *"""),
             {"id": uuid7(), "name": name, "full": full_name.strip(), "role": role, "hash": password,
              "must_change": must_change and not is_service, "is_service": is_service}).mappings().one()
    except DBAPIError as exc:
        # PostgreSQL applies the real limit to the compressed index entry, in bytes.
        if getattr(exc.orig, "sqlstate", None) == "54000":
            raise AppError(422, "USERNAME_INDEX_LIMIT", "Логин не помещается в уникальный индекс PostgreSQL.") from exc
        raise


@router.post("/api/auth/setup", operation_id="setup")
def setup(body: Setup, request: Request, response: Response):
    with tx() as conn:
        _lock_accounts(conn)
        if conn.execute(text("SELECT 1 FROM users LIMIT 1")).first():
            raise AppError(404, "SETUP_COMPLETED", "Первичная настройка уже завершена.")
        expected = os.getenv("LIBRARIAN_SETUP_TOKEN")
        if not expected or not _equal(body.token, expected):
            raise AppError(400, "SETUP_TOKEN_INVALID", "Проверьте токен LIBRARIAN_SETUP_TOKEN.")
        cfg = settings(conn)
        row = _insert_user(conn, body.username, body.full_name, "ADMIN",
                           _password_hash(body.password, cfg), False, False)
        event = _audit(conn, request, "setup_completed", _user(row, "session", cfg))
        return _new_session(request, response, row, cfg, event)


@router.post("/api/auth/logout", operation_id="logout")
def logout(request: Request, response: Response):
    p = authenticated(request)
    if p.via != "session":
        raise _unauthorized()
    with tx() as conn:
        _audit(conn, request, "logout", p, object_type="session", object_id=request.state.librarian_session_id)
    response.delete_cookie(COOKIE, path="/", secure=_secure_cookie(request), httponly=True, samesite="lax")
    response.headers["Cache-Control"] = "no-store"
    return {}


@router.get("/api/me", operation_id="getMe")
def get_me(request: Request, response: Response):
    p = principal(request)
    response.headers["Cache-Control"] = "no-store"
    with tx() as conn:
        has_users = conn.execute(text("SELECT EXISTS(SELECT 1 FROM users)")).scalar_one()
        response.headers["X-Librarian-Setup"] = "complete" if has_users else "required"
        cfg = settings(conn)
        response.headers["X-Librarian-Locales"] = ",".join(cfg["ui.enabled_locales"])
        response.headers["X-Librarian-Language-From-Browser"] = str(cfg["ui.language_from_browser"]).lower()
        return _profile(p, cfg, request.cookies.get(COOKIE) if p.via == "session" else None)


@router.post("/api/me/password", operation_id="changeMyPassword")
def change_password(body: PasswordChange, request: Request):
    p = authenticated(request)
    with tx() as conn:
        cfg = settings(conn)
        if not cfg["security.allow_password_change"] and not p.must_change_password:
            raise AppError(403, "PASSWORD_CHANGE_DISABLED", "Смена пароля отключена.")
        hashed = conn.execute(text("SELECT password_hash FROM users WHERE id=:id FOR UPDATE"),
                              {"id": p.user_id}).scalar_one()
        if not _check_password(body.current_password, hashed):
            raise _unauthorized()
        if _equal(body.current_password, body.new_password):
            raise AppError(422, "PASSWORD_UNCHANGED", "Новый пароль должен отличаться от текущего.")
        conn.execute(text("""UPDATE users SET password_hash=:hash,must_change_password=false,
                          updated_at=now() WHERE id=:id"""),
                     {"id": p.user_id, "hash": _password_hash(body.new_password, cfg)})
        _audit(conn, request, "password_change", p, object_type="user", object_id=p.user_id)
    return {}


def _encrypt_key(clear: str, user_id) -> str:
    nonce = secrets.token_bytes(12)
    cipher = AESGCM(derived_key("api-keys"))
    return _encode(nonce + cipher.encrypt(nonce, clear.encode(), str(user_id).encode()))


def _decrypt_key(value: str, user_id) -> str:
    packed = _decode(value)
    cipher = AESGCM(derived_key("api-keys"))
    return cipher.decrypt(packed[:12], packed[12:], str(user_id).encode()).decode()


def _rotate_key(request, p, uid):
    clear = "lbk-" + secrets.token_urlsafe(32)
    with tx() as conn:
        if not conn.execute(text("SELECT id FROM users WHERE id=:id FOR UPDATE"), {"id": uid}).first():
            raise AppError(404, "USER_NOT_FOUND", "Пользователь не найден.")
        old = conn.execute(text("""UPDATE api_keys SET is_active=false
                           WHERE user_id=:uid AND is_active RETURNING id"""), {"uid": uid}).scalars().first()
        if old:
            _audit(conn, request, "key_revoke", p, object_type="key", object_id=old)
        row = conn.execute(text("""INSERT INTO api_keys
              (id,user_id,key_ciphertext,key_lookup,key_prefix,created_at) VALUES
              (:id,:uid,:cipher,:lookup,:prefix,now())
              RETURNING id,key_prefix AS prefix,created_at,last_used_at,is_active"""),
              {"id": uuid7(), "uid": uid, "cipher": _encrypt_key(clear, uid),
               "lookup": _digest("lookup", clear), "prefix": clear[:12]}).mappings().one()
        _audit(conn, request, "key_generate", p, object_type="key", object_id=row["id"])
        return dict(row)


def _reveal(request, response, p, uid, password=None):
    with tx() as conn:
        if password is not None:
            hashed = conn.execute(text("SELECT password_hash FROM users WHERE id=:id"),
                                  {"id": uid}).scalar_one()
            if not _check_password(password, hashed):
                raise _unauthorized()
        row = conn.execute(text("""SELECT id,key_ciphertext FROM api_keys
                                   WHERE user_id=:id AND is_active"""), {"id": uid}).mappings().first()
        if not row:
            raise AppError(404, "KEY_NOT_FOUND", "Активный ключ отсутствует.")
        value = _decrypt_key(row["key_ciphertext"], uid)
        _audit(conn, request, "key_show" if password is not None else "key_show_admin",
               p, object_type="key", object_id=row["id"])
    response.headers["Cache-Control"] = "no-store"
    return {"value": value}


@router.post("/api/me/key", operation_id="rotateMyKey")
def rotate_my_key(request: Request):
    p = authenticated(request)
    return _rotate_key(request, p, p.user_id)


@router.post("/api/me/key/reveal", operation_id="revealMyKey")
def reveal_my_key(body: Reveal, request: Request, response: Response):
    p = authenticated(request)
    return _reveal(request, response, p, p.user_id, body.password)


@router.post("/api/admin/users/{id}/keys", operation_id="adminRotateUserKey")
def rotate_user_key(id: UUID, request: Request):
    return _rotate_key(request, admin(request), id)


@router.get("/api/admin/users/{id}/key", operation_id="adminShowUserKey")
def reveal_user_key(id: UUID, request: Request, response: Response):
    return _reveal(request, response, admin(request), id)


@router.delete("/api/admin/keys/{id}", operation_id="adminRevokeKey")
def revoke_key(id: UUID, request: Request):
    p = admin(request)
    with tx() as conn:
        if not conn.execute(text("""UPDATE api_keys SET is_active=false
                                    WHERE id=:id AND is_active RETURNING id"""), {"id": id}).first():
            raise AppError(404, "KEY_NOT_FOUND", "Активный ключ отсутствует.")
        _audit(conn, request, "key_revoke", p, object_type="key", object_id=id)
    return {}


_USER_FIELDS = "u.id,u.username,u.full_name,u.role,u.is_active,u.is_service,k.key_prefix,u.last_login_at"
_USERS_FROM = " FROM users u LEFT JOIN api_keys k ON u.id=k.user_id AND k.is_active "


def _detail(conn, uid, response):
    row = conn.execute(text("SELECT " + _USER_FIELDS + ",u.must_change_password,u.created_at,k.id AS key_id"
                            + _USERS_FROM + "WHERE u.id=:id"), {"id": uid}).mappings().first()
    if not row:
        raise AppError(404, "USER_NOT_FOUND", "Пользователь не найден.")
    result = dict(row)
    key_id = result.pop("key_id")
    response.headers["Cache-Control"] = "no-store"
    if key_id:
        response.headers["X-API-Key-Id"] = str(key_id)
    result["kb_ids"] = list(conn.execute(text("SELECT kb_id FROM kb_permissions WHERE user_id=:id ORDER BY kb_id"),
                                         {"id": uid}).scalars())
    return result


@router.get("/api/admin/users", operation_id="adminListUsers")
def list_users(request: Request, response: Response, q: str = "", role: Role | None = None,
               status: Literal["active", "blocked"] | None = None):
    from app.transport import BODY_LIMIT
    admin(request)
    response.headers["X-Librarian-Max-Request-Bytes"] = str(BODY_LIMIT)
    clauses, params = [], {}
    if q:
        clauses.append("(strpos(lower(u.username),lower(:q))>0 OR strpos(lower(u.full_name),lower(:q))>0)")
        params["q"] = q
    if role:
        clauses.append("u.role=:role")
        params["role"] = role
    if status:
        clauses.append("u.is_active=:active")
        params["active"] = status == "active"
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    with tx() as conn:
        return [dict(row) for row in conn.execute(text("SELECT " + _USER_FIELDS + _USERS_FROM
                        + where + " ORDER BY lower(u.username),u.id"), params).mappings()]


@router.get("/api/admin/users/{id}", operation_id="adminGetUser")
def get_user(id: UUID, request: Request, response: Response):
    admin(request)
    with tx() as conn:
        return _detail(conn, id, response)


@router.post("/api/admin/users", operation_id="adminCreateUser")
def create_user(body: UserCreate, request: Request, response: Response):
    p = admin(request)
    with tx() as conn:
        cfg = settings(conn)
        generate = not body.is_service and body.generate_password and body.password is None
        clear = _generated_password(body.username, cfg["security.password_min_length"]) if generate else body.password
        # Key-only accounts have no interactive password to issue.
        hashed = HASHER.hash(secrets.token_bytes(32)) if body.is_service else _password_hash(clear, cfg)
        _lock_accounts(conn)
        row = _insert_user(conn, body.username, body.full_name, body.role, hashed,
                           body.must_change_password, body.is_service)
        _audit(conn, request, "user_create", p, object_type="user", object_id=row["id"])
        result = _detail(conn, row["id"], response)
        if generate:
            result["generated_password"] = clear
            if len(clear) <= LEGACY_GENERATED_HEADER_LENGTH:
                response.headers["X-Generated-Password"] = clear
        return result


def _preserve_admin(conn, row, role, active):
    if (row["role"] == "ADMIN" and row["is_active"] and not row["is_service"]
            and (role != "ADMIN" or not active)):
        other = conn.execute(text("""SELECT 1 FROM users WHERE id<>:id AND role='ADMIN'
                                    AND is_active AND NOT is_service LIMIT 1"""),
                             {"id": row["id"]}).first()
        if not other:
            raise AppError(409, "LAST_ADMIN", "В системе должен остаться активный администратор.")


@router.patch("/api/admin/users/{id}", operation_id="adminPatchUser")
def patch_user(id: UUID, body: UserPatch, request: Request, response: Response):
    p = admin(request)
    changes = body.model_dump(exclude_unset=True)
    if not changes or any(v is None for v in changes.values()):
        raise AppError(422, "INVALID_PATCH", "Укажите изменяемые поля.")
    if "full_name" in changes:
        changes["full_name"] = changes["full_name"].strip()
        if not changes["full_name"]:
            raise AppError(422, "EMPTY_NAME", "Заполните полное имя.")
    with tx() as conn:
        _lock_accounts(conn)
        row = conn.execute(text("SELECT * FROM users WHERE id=:id FOR UPDATE"),
                           {"id": id}).mappings().first()
        if not row:
            raise AppError(404, "USER_NOT_FOUND", "Пользователь не найден.")
        _preserve_admin(conn, row, changes.get("role", row["role"]), changes.get("is_active", row["is_active"]))
        if "password" in changes:
            changes["password_hash"] = _password_hash(changes.pop("password"), settings(conn))
            _audit(conn, request, "password_reset", p, object_type="user", object_id=id)
        if "is_active" in changes:
            if changes["is_active"]:
                changes.update(blocked_until=None, failed_attempts=0)
            if row["is_active"] != changes["is_active"]:
                _audit(conn, request, "user_unblock" if changes["is_active"] else "user_block",
                       p, object_type="user", object_id=id)
        fields = ", ".join(f"{column}=:{column}" for column in changes)
        conn.execute(text("UPDATE users SET " + fields + ",updated_at=now() WHERE id=:id"),
                     {**changes, "id": id})
        _audit(conn, request, "user_update", p, object_type="user", object_id=id)
        return _detail(conn, id, response)


@router.delete("/api/admin/users/{id}", operation_id="adminDeleteUser")
def delete_user(id: UUID, request: Request):
    p = admin(request)
    if str(id) == p.user_id:
        raise AppError(409, "SELF_DELETE", "Нельзя удалить собственную учётную запись.")
    with tx() as conn:
        _lock_accounts(conn)
        row = conn.execute(text("SELECT * FROM users WHERE id=:id FOR UPDATE"),
                           {"id": id}).mappings().first()
        if not row:
            raise AppError(404, "USER_NOT_FOUND", "Пользователь не найден.")
        _preserve_admin(conn, row, row["role"], False)
        conn.execute(text("DELETE FROM users WHERE id=:id"), {"id": id})
        _audit(conn, request, "user_delete", p, object_type="user", object_id=id)
    return {}


def reset_password(username: str, password: str):
    """Recover an interactive account from an authenticated container console."""
    with tx() as conn:
        row = conn.execute(text("SELECT id FROM users WHERE lower(username)=lower(:name) AND NOT is_service FOR UPDATE"),
                           {"name": username}).first()
        if not row:
            raise AppError(404, "USER_NOT_FOUND", "Пользователь не найден.")
        conn.execute(text("""UPDATE users SET password_hash=:hash,must_change_password=false,failed_attempts=0,
                        blocked_until=NULL,updated_at=now() WHERE id=:id"""),
                     {"hash": _password_hash(password, settings(conn)), "id": row.id})
        _audit(conn, None, "password_reset", object_type="user", object_id=row.id)


if __name__ == "__main__":
    import argparse
    from getpass import getpass

    command = argparse.ArgumentParser(description="Сменить пароль пользователя Библиотекаря")
    command.add_argument("username")
    arguments = command.parse_args()
    password = getpass("Новый пароль: ")
    if not _equal(password, getpass("Повторите пароль: ")):
        command.exit(1, "Пароли не совпадают.\n")
    reset_password(arguments.username, password)
    print("Пароль изменён.")
