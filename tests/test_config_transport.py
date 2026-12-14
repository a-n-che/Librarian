from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from starlette.responses import JSONResponse

from app import config, contracts
from app.errors import AppError
from app.monitor import NAMES, classify, component
from app.search_timeouts import MAX_LLM_TIMEOUT
from app.transport import Transport, bind_contracts


def test_runtime_contracts_cover_reference_and_validate_examples():
    start = next(Path(__file__).resolve().parents[1].glob("*/download/openapi.yaml"))
    original_paths = yaml.safe_load(start.read_text("utf-8"))["paths"]
    active_paths = contracts.openapi()["paths"]
    for path, definition in original_paths.items():
        assert active_paths[path].keys() >= definition.keys()
    reference = {p.name for p in start.with_name("schemas").glob("*.schema.json")}
    assert {p.name for p in (contracts.ROOT / "schemas").glob("*.schema.json")} == reference
    for filename in reference:
        name = filename.split(".")[0]
        document = contracts.schema(name)
        Draft202012Validator.check_schema(document)
        for example in document.get("examples", []):
            contracts.validator(name).validate(example)


@pytest.mark.parametrize("patch", [
    {"search.top_k": 0}, {"search.threshold_partial": .025},
    {"security.session_hours": "2"}, {"models.llm.mode": "api"},
    {"models.embedding.url": "file:///etc"}, {"models.llm.url": ["invalid"]},
    {"models.embedding.dim": 10}, {"not.a.key": 5},
    {"channels.summary.enabled": True, "channels.vector.enabled": False},
    {"ui.enabled_locales": ["en"]}, {"search.parent_weight": -1},
    {"search.parent_weight": 0, "search.refinement_weight": 0},
    {"search.parent_weight": float("nan")}, {"search.threshold_found": float("inf")},
    {"search.rrf_k": 10**324},
    {"pipeline.chunking.target_size": 100, "pipeline.chunking.overlap": 100},
])
def test_invalid_patch(patch):
    with pytest.raises(AppError) as exc:
        config.validate(config.defaults() | patch, patch)
    assert exc.value.status == 422
    assert exc.value.details["keys"]


@pytest.mark.parametrize(("value", "valid"), [
    (1, True), (30, True), (60, True), (120, True), (86400, True),
    (MAX_LLM_TIMEOUT, True), (MAX_LLM_TIMEOUT + 1, False), (10**400, False),
    (0, False), (-1, False), (3.5, False), (True, False), ("30", False),
])
def test_llm_timeout_settings_and_published_contract(value, valid):
    key = "models.llm.timeout_s"
    patch = {key: value}
    public = contracts.openapi()["components"]["schemas"]["SettingsValues"]
    assert Draft202012Validator(public).is_valid(patch) is valid
    assert public["properties"][key]["default"] == config.defaults()[key] == 8
    if valid:
        config.validate(config.defaults() | patch, patch)
    else:
        with pytest.raises(AppError) as exc:
            config.validate(config.defaults() | patch, patch)
        assert exc.value.status == 422 and exc.value.details["keys"] == [key]


def test_settings_defaults_and_cipher(monkeypatch):
    monkeypatch.setenv("LIBRARIAN_SECRET_KEY", "1234567890" * 7)
    config.validate(config.defaults(), {})
    key = "models.llm.api_key"
    value = "test-credential"
    encoded = config._crypt(key, value)
    assert value not in encoded
    assert config._crypt(key, encoded, decrypt=True) == value
    assert config._crypt(key, value) != encoded
    assert config._audit_value(key, value) == config.MASK


@pytest.mark.parametrize("patch", [
    {"models.llm.max_subquestions": 42},
    {"search.top_k": 1, "search.show_first": 35, "search.per_document_limit": 25},
    {"search.top_k": 35, "search.show_first": 0, "search.rrf_k": 0},
    {"search.rrf_k": 3000, "search.threshold_found": 2.5, "search.threshold_partial": 2.5},
    {"search.threshold_found": 0, "search.threshold_partial": 0},
    {"search.min_vector_similarity": -1}, {"search.min_vector_similarity": 1},
    {"search.vector_relative_cutoff": 0}, {"search.vector_relative_cutoff": 1},
    {"search.parent_weight": 7, "search.refinement_weight": 3},
    {"search.parent_weight": 0, "search.refinement_weight": 2.75},
    {"search.parent_weight": 1, "search.refinement_weight": .3},
    {"pipeline.max_file_size_mb": 24000, "pipeline.max_unpacked_mb": 100000, "pipeline.time_per_file_s": 90000},
    {"pipeline.concurrency": 64}, {"pipeline.concurrency": 0},
    {"pipeline.chunking.target_size": 1, "pipeline.chunking.overlap": 0},
    {"pipeline.chunking.target_size": 20000, "pipeline.chunking.overlap": 1500},
    {"channels.summary.heading_depth": 6, "channels.summary.length_sentences": 50},
    {"security.session_hours": 1000, "security.remember_days": 700, "security.login_max_attempts": 21,
     "security.login_block_minutes": 10080, "security.audit_retention_days": 1, "security.history_retention_days": 7000},
])
def test_operating_limits_validate_and_are_published(patch):
    config.validate(config.defaults() | patch, patch)
    wire = contracts.openapi()["components"]["schemas"]["SettingsValues"]
    Draft202012Validator(wire).validate(patch)
    for key in patch:
        assert wire["properties"][key] == contracts.schema("settings")["properties"][key]


@pytest.mark.parametrize(("key", "value"), [
    ("models.llm.max_subquestions", 0), ("search.show_first", -1),
    ("search.per_document_limit", 0), ("search.rrf_k", -1),
    ("search.threshold_partial", -.001), ("search.refinement_weight", -.1),
    ("search.min_vector_similarity", -1.01), ("search.min_vector_similarity", 1.01),
    ("search.vector_relative_cutoff", -.01), ("search.vector_relative_cutoff", 1.01),
    ("pipeline.max_file_size_mb", -1), ("pipeline.max_unpacked_mb", .5),
    ("pipeline.time_per_file_s", -1), ("pipeline.concurrency", -1),
    ("pipeline.chunking.target_size", 0), ("pipeline.chunking.overlap", -1),
    ("channels.summary.heading_depth", 7), ("channels.summary.length_sentences", 0),
    ("security.login_max_attempts", 2**31), ("security.history_retention_days", 0),
])
def test_operating_limits_reject_invalid_values_in_both_contracts(key, value):
    patch = {key: value}
    with pytest.raises(AppError) as exc:
        config.validate(config.defaults() | patch, patch)
    assert exc.value.status == 422 and exc.value.details["keys"] == [key]
    assert not Draft202012Validator(contracts.openapi()["components"]["schemas"]["SettingsValues"]).is_valid(patch)


def test_server_state_precedence():
    cfg = config.defaults()
    components = [component(n, "ok") for n in NAMES]
    assert classify(components, True, cfg) == "ready"
    assert classify(components, False, cfg) == "setup_required"
    def broken(*names):
        return [component(n, "down" if n in names else "ok") for n in NAMES]
    assert classify(broken("llm"), True, cfg) == "limited"
    assert classify(broken("llm", "embedding"), True, cfg) == "setup_required"
    assert classify(broken("db", "embedding"), False, cfg) == "unavailable"
    cfg["channels.vector.enabled"] = False
    assert classify(broken("qdrant"), True, cfg) == "ready"


def test_rest_contract_and_oversize_stream():
    app = FastAPI()
    app.add_middleware(Transport)
    @app.exception_handler(AppError)
    async def error(request, exc):
        return JSONResponse(exc.payload(), status_code=exc.status)
    @app.post("/api/search")
    def search(body: dict):
        return {"invalid": True}
    bind_contracts(app)
    client = TestClient(app)
    assert client.post("/api/search", content=b"{").status_code == 400
    # Long questions reach the handler. Its deliberately invalid output fails the response contract.
    assert client.post("/api/search", json={"question": "x" * 2001}).status_code == 500
    assert client.post("/api/search", json={}).status_code == 422
    assert client.post("/api/search", json={"question": "Поиск?", "kb_mode": "AUTO"}).status_code == 500
    oversize = client.post("/api/search", content=iter([b"x" * 600_000] * 2))
    assert oversize.status_code == 413
    assert oversize.headers["x-content-type-options"] == "nosniff"


def test_synchronous_rest_deadline(monkeypatch):
    from threading import Event
    from app import errors

    monkeypatch.setattr(errors, "CORE_TIMEOUT", 0.05)
    api = FastAPI()
    release = Event()

    @api.exception_handler(AppError)
    async def error(request, exc):
        return JSONResponse(exc.payload(), status_code=exc.status)

    @api.get("/api/kbs")
    def blocked_read():
        release.wait(timeout=3)
        return {}

    bind_contracts(api)
    with TestClient(api) as client:
        try:
            response = client.get("/api/kbs")
        finally:
            release.set()
    assert response.status_code == 500 and response.json()["code"] == "CORE_TIMEOUT"


def test_llm_probe_can_outlast_normal_http_budget(monkeypatch):
    import time
    from app import errors, identity, models, search_core

    monkeypatch.setattr(errors, "CORE_TIMEOUT", 0.15)
    actor = object()
    monkeypatch.setattr(identity, "admin", lambda request: actor)
    monkeypatch.setattr(config, "settings", lambda: config.defaults() | {"models.llm.timeout_s": 30})
    base = {"id": "one", "name": "Процедуры", "description": "Приём заявлений"}
    def bases(principal, mode, ids):
        assert principal is actor and mode == "AUTO" and not ids
        return [base]
    monkeypatch.setattr(search_core, "available_bases", bases)

    def probe(target, values, *, kbs):
        assert target == "llm" and values["models.llm.timeout_s"] == 30
        assert kbs == [base]
        assert errors.request_deadline.get() - time.monotonic() >= 30
        time.sleep(0.25)
        errors.check_deadline()
        return {"ok": True, "message": "OK", "details": {"latency_ms": 250}}

    monkeypatch.setattr(models, "probe", probe)
    api = FastAPI()
    api.include_router(config.router)
    bind_contracts(api)
    with TestClient(api) as client:
        response = client.post("/api/admin/settings/check", json={"target": "llm"})
    assert response.status_code == 200 and response.json()["ok"]
