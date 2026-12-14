"""Settings registry, atomic updates and access to deployment configuration (С-5)."""

import base64
import copy
import json
import logging
import math
import os
import threading
import time
from functools import lru_cache
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import APIRouter, Request, Response
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app import db
from app.contracts import schema, validator
from app.errors import AppError, allow_model_wait
from app.search_timeouts import RETRIEVAL_SECONDS

router = APIRouter()
log = logging.getLogger(__name__)
_props = schema("settings")["properties"]
_secrets = {"models.llm.api_key", "models.embedding.api_key"}
_readonly = {key for key, prop in _props.items() if prop.get("readOnly")}
_environment = {
    "models.llm.mode": "LIBRARIAN_LLM_MODE", "models.llm.url": "LIBRARIAN_LLM_URL",
    "models.llm.model": "LIBRARIAN_LLM_MODEL", "models.llm.api_key": "LIBRARIAN_LLM_API_KEY",
    "models.llm.source": "LIBRARIAN_LLM_SOURCE",
    "models.embedding.mode": "LIBRARIAN_EMBEDDING_MODE", "models.embedding.url": "LIBRARIAN_EMBEDDING_URL",
    "models.embedding.model": "LIBRARIAN_EMBEDDING_MODEL", "models.embedding.api_key": "LIBRARIAN_EMBEDDING_API_KEY",
    "models.embedding.source": "LIBRARIAN_EMBEDDING_SOURCE",
    "models.embedding.device": "LIBRARIAN_DEVICE",
}
MASK = "••••••••"
_initial_models_marker = "deployment.initial_models_applied"
_listeners = []
_cache_lock = threading.RLock()
_last = None


def defaults():
    return {key: copy.deepcopy(prop["default"]) for key, prop in _props.items()}


def subscribe(listener):
    with _cache_lock:
        _listeners.append(listener)

    def unsubscribe():
        with _cache_lock:
            if listener in _listeners:
                _listeners.remove(listener)
    return unsubscribe


def _crypt(key, value, *, decrypt=False):
    if value is None:
        return None
    from app.identity import derived_key
    cipher = AESGCM(derived_key("settings"))
    if decrypt:
        buf = base64.b64decode(value, validate=True)
        return cipher.decrypt(buf[:12], buf[12:], key.encode()).decode()
    nonce = os.urandom(12)
    return base64.b64encode(nonce + cipher.encrypt(nonce, value.encode(), key.encode())).decode()


@lru_cache(maxsize=32)
def _mode_warning(key, stored, override):
    log.warning("Deployment overrides saved mode %s (%s → %s)", key, stored, override)


def _overrides(values):
    result = dict(values)
    timeout_key = "models.llm.timeout_s"
    timeout = result.get(timeout_key)
    # Older installations could store a value no native wait can represent.
    # Reads use the supported ceiling. PATCH validates the submitted value itself.
    if isinstance(timeout, (int, float)) and timeout > _props[timeout_key]["maximum"]:
        result[timeout_key] = _props[timeout_key]["maximum"]
    for key, variable in _environment.items():
        value = os.environ.get(variable)
        if value:
            if key.endswith(".mode") and value != values[key]:
                _mode_warning(key, values[key], value)
            result[key] = value
    return result


def _integer_value(key, value):
    # JSON Schema treats 20.0 as an integer. Slices and counters require int.
    if _props.get(key, {}).get("type") == "integer" and isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _read(conn):
    values = defaults()
    for key, value in conn.execute(text("SELECT key, value FROM settings")):
        if key in _props:
            values[key] = _crypt(key, value, decrypt=True) if key in _secrets else _integer_value(key, value)
    return values


_target = "pipeline.chunking.target_size"
_overlap = "pipeline.chunking.overlap"


def _effective_chunks(values):
    # Earlier releases could store a global overlap that the indexer reduced
    # to target-1. Use the same value when reading an existing installation.
    if values[_overlap] >= values[_target]:
        return values | {_overlap: values[_target] - 1}
    return values


def settings(conn=None):
    """Always read the active transaction when supplied (including ACL checks)."""
    global _last
    if conn is not None:
        return _overrides(_effective_chunks(_read(conn)))
    try:
        with db.tx() as connection:
            values = _effective_chunks(_read(connection))
        with _cache_lock:
            _last = copy.deepcopy(values)
    except SQLAlchemyError:
        with _cache_lock:
            values = defaults() if _last is None else copy.deepcopy(_last)
    return _overrides(values)


def _invalid(keys):
    raise AppError(422, "INVALID_SETTINGS", "Проверьте совместимость значений настроек.", {"keys": sorted(keys)})


def validate(values, patch):
    forbidden = set(patch) - (_props.keys() - _readonly)
    if forbidden:
        _invalid(forbidden)
    # An environment override must not let invalid persisted values slip through.
    item_errors = {key for key, value in patch.items()
                   if (isinstance(value, float) and not math.isfinite(value))
                   or not validator("settings").evolve(schema=_props[key]).is_valid(value)}
    if item_errors:
        _invalid(item_errors)
    bad = set()
    for err in validator("settings").iter_errors(values):
        bad.update(str(k) for k in list(err.absolute_path)[:1])
        if not err.absolute_path:
            bad.update(patch)
    for kind in ("llm", "embedding"):
        key = f"models.{kind}.url"
        if isinstance(values[key], str):
            try:
                url = urlsplit(values[key])
                if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password:
                    bad.add(key)
            except (TypeError, ValueError):
                bad.add(key)
    if bad:
        _invalid(bad)
    for kind in ("llm", "embedding"):
        prefix = f"models.{kind}."
        if (values[prefix + "mode"] == "local" and values[prefix + "source"] == "cache"
                and any(prefix + key in patch for key in ("mode", "source", "model"))):
            from app.models import ModelUnavailable, local_path
            try:
                local_path(kind, values)
            except ModelUnavailable:
                raise AppError(422, "MODEL_NOT_INSTALLED", "Выберите установленную версию для этого типа модели.",
                               {"keys": [prefix + "model"]}) from None
    if values["search.parent_weight"] == values["search.refinement_weight"] == 0:
        bad.update(["search.parent_weight", "search.refinement_weight"])
    if 1 / (values["search.rrf_k"] + 1) == 0:
        # Even the first result would have zero score at double precision.
        bad.add("search.rrf_k")
    if values["search.threshold_partial"] > values["search.threshold_found"]:
        bad.update(["search.threshold_partial", "search.threshold_found"])
    if values[_overlap] >= values[_target]:
        bad.update([_overlap, _target])
    if values["ui.default_language"] not in values["ui.enabled_locales"]:
        bad.update(["ui.default_language", "ui.enabled_locales"])
    if bad:
        _invalid(bad)


def public_values(values):
    from app.models import embedding_info
    result = dict(values)
    for key in _secrets:
        result[key] = MASK if values[key] else None
    result["models.embedding.dim"], result["models.embedding.metric"] = embedding_info(values)
    result["entry.path"] = os.getenv("LIBRARIAN_ENTRY_POINT", "/entry")
    return result


@router.get("/api/admin/settings")
def read_settings(request: Request, response: Response):
    from app.identity import admin
    admin(request)
    response.headers["X-Librarian-Environment-Keys"] = ",".join(
        key for key, variable in _environment.items() if os.environ.get(variable))
    with db.tx() as conn:
        return public_values(settings(conn))


def _audit_value(key, value):
    if key in _secrets:
        return MASK if value else None
    return json.dumps(value, ensure_ascii=False) if isinstance(value, list) else value


def _write_setting(conn, key, value, user_id=None):
    stored = _crypt(key, value) if key in _secrets else value
    conn.execute(text("""
        INSERT INTO settings (key,value,updated_at,updated_by) VALUES (:k,CAST(:v AS jsonb),now(),:u)
        ON CONFLICT (key) DO UPDATE SET value=excluded.value,updated_at=now(),updated_by=excluded.updated_by
    """), {"k": key, "v": json.dumps(stored, allow_nan=False), "u": user_id})


def seed_initial_models(conn):
    """Import installer choices once, in the same transaction as schema startup."""
    from app.audit import record
    initial = {}
    for key, variable in _environment.items():
        if not variable.startswith(("LIBRARIAN_LLM_", "LIBRARIAN_EMBEDDING_")):
            continue
        value = os.environ.get(variable.replace("LIBRARIAN_", "LIBRARIAN_INITIAL_", 1))
        if value:
            initial[key] = value
    if not initial:
        return
    conn.execute(text("SELECT pg_advisory_xact_lock(83145692)"))
    if conn.scalar(text("SELECT EXISTS (SELECT 1 FROM settings WHERE key=:marker)"), {"marker": _initial_models_marker}):
        return
    before = _read(conn)
    validate(_overrides(_effective_chunks(before | initial)), initial)
    for key, value in initial.items():
        _write_setting(conn, key, value)
        if before[key] != value:
            record(conn, "settings_change", object_type="setting", object_id=key,
                   context={"key": key, "old": _audit_value(key, before[key]), "new": _audit_value(key, value)})
    _write_setting(conn, _initial_models_marker, True)


@router.patch("/api/admin/settings")
def update_settings(request: Request, patch: dict):
    from app.audit import record
    from app.identity import admin
    from app.knowledge import reindex_for_settings
    from app.knowledge_pipeline import REINDEX_KEYS
    global _last
    actor = admin(request)
    patch = {k: _integer_value(k, v) for k, v in patch.items() if not (k in _secrets and v == MASK)}
    with db.tx() as conn:
        # Serialize cross-key constraints, audit rows and durable reindex requests.
        conn.execute(text("SELECT pg_advisory_xact_lock(83145692)"))
        persisted = _read(conn)
        before = _effective_chunks(persisted)
        after = {**before, **patch}
        values = _overrides(after)
        validate(values, patch)
        changed = {key for key in patch if persisted[key] != after[key]}
        # A size edit must preserve the overlap the administrator actually saw.
        # Only persist a legacy correction when editing the chunk parameters.
        if _target in changed and persisted[_overlap] != after[_overlap]:
            changed.add(_overlap)
        for key in sorted(changed):
            old, new = persisted[key], after[key]
            _write_setting(conn, key, new, actor.user_id)
            record(conn, "settings_change", actor_type="USER", actor_id=actor.user_id,
                   actor_name=actor.full_name or actor.username, object_type="setting", object_id=key,
                   address=request.client.host if request.client else None,
                   context={"key": key, "old": _audit_value(key, old), "new": _audit_value(key, new)})
        old_effective = _overrides(before)
        reindex_keys = {key for key in changed & REINDEX_KEYS if values[key] != old_effective[key]}
        if reindex_keys:
            reindex_for_settings(conn, reindex_keys)
    with _cache_lock:
        _last = copy.deepcopy(after)
        listeners = list(_listeners)
    for listener in listeners:
        try:
            listener(changed, values)
        except Exception:
            log.warning("Settings listener failed")
    return public_values(values)


@router.post("/api/admin/settings/check")
def check_setting(request: Request, body: dict):
    from app.identity import admin
    from app.knowledge import free_folders
    from app.models import probe
    from app.monitor import engine_status
    actor = admin(request)
    target = body.get("target")
    start = time.monotonic()
    if target in ("llm", "embedding"):
        values = settings()
        kbs = ()
        if target == "llm" and values["models.llm.mode"] != "off":
            allow_model_wait(values["models.llm.timeout_s"] + RETRIEVAL_SECONDS)
            if values["models.llm.mode"] == "local" and values["models.llm.use_kb_pick"]:
                from app.search_core import available_bases
                kbs = available_bases(actor, "AUTO", ())
        result = probe(target, values, kbs=kbs)
        if not result["ok"]:
            raise AppError(503, "MODEL_UNAVAILABLE", result["message"], result.get("details"))
        return result
    if target == "entry":
        with db.tx() as conn:
            details = {"folders": free_folders(conn)}
    elif target in ("qdrant", "opensearch"):
        try:
            details = engine_status(target)
        except (OSError, ValueError, RuntimeError):
            raise AppError(503, "ENGINE_UNAVAILABLE", "Поисковый сервис не ответил.") from None
    else:
        _invalid({"target"})
    elapsed = round((time.monotonic() - start) * 1000)
    return {"ok": True, "message": f"OK · {elapsed} мс", "details": details}
