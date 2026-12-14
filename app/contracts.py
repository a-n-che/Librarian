"""Versioned schemas shared by REST, MCP, web events, and queue messages."""

import json
from functools import cache
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

from app.search_timeouts import MAX_LLM_TIMEOUT

ROOT = Path(__file__).resolve().parent


@cache
def schema(name):
    if not name.replace("_", "").isalnum():
        raise ValueError("Invalid schema name")
    document = json.loads((ROOT / "schemas" / f"{name}.schema.json").read_text("utf-8"))
    if name == "settings":
        timeout = document["properties"]["models.llm.timeout_s"]
        # The shipped schema describes the Linux container. Other platforms can
        # support a smaller native wait, which their running API must advertise.
        timeout["maximum"] = min(timeout["maximum"], MAX_LLM_TIMEOUT)
    return document


@cache
def registry():
    documents = (schema(p.name.split(".")[0]) for p in (ROOT / "schemas").glob("*.schema.json"))
    return Registry().with_resources((doc["$id"], Resource.from_contents(doc)) for doc in documents)


@cache
def validator(name):
    return Draft202012Validator(schema(name), registry=registry(), format_checker=FormatChecker())


@cache
def openapi():
    contract = yaml.safe_load((ROOT / "openapi.yaml").read_text("utf-8"))
    # The YAML projection quoted the literal null in this enum. Use the
    # owning schema, which permits an event without an associated object.
    prop = contract["components"]["schemas"]["AuditEvent"]["properties"]["object_type"]
    prop["enum"] = schema("audit_event")["properties"]["object_type"]["enum"]
    _account_http_contract(contract)
    _search_http_contract(contract)
    _describe_ui_contract(contract)
    _knowledge_http_contract(contract)
    return contract


def _knowledge_http_contract(contract):
    from app.db import MAX_OFFSET
    from app.knowledge import KB_OPTIONS

    models = contract["components"]["schemas"]
    for model in ("KbCreateRequest", "KbPatchRequest"):
        models[model]["additionalProperties"] = False
        props = models[model]["properties"]
        for name in ("name", "description"):
            props[name].pop("maxLength", None)
            props[name].update(minLength=1, pattern=r"^[^\x00]+$", allOf=[{"pattern": r"\S"}])
        props["indexing_settings"].update(additionalProperties=False,
            properties={key: schema("settings")["properties"][key] for key in KB_OPTIONS})
    models["KbCreateRequest"]["properties"]["source_path"].update(minLength=1, pattern=r"^[^\x00]+$")
    models["DocumentSummary"]["properties"]["can_reprocess"] = {
        "type": "boolean", "description": "У документа есть новая или игнорируемая ошибка для переобработки."}
    event = models["KbEvent"]
    progress = schema("job_progress")
    event["properties"].update({key: progress["properties"][key] for key in ("processed_files", "total_files")})
    event["dependentRequired"] = progress["dependentRequired"]
    params = contract["paths"]["/api/admin/kbs/{id}/documents"]["get"]["parameters"]
    params.append({"name": "q", "in": "query", "schema": {"type": "string", "pattern": r"^[^\x00]*$"},
                   "description": "Подстрока имени документа, без учёта регистра."})
    params.append({"name": "has_errors", "in": "query", "schema": {"type": "boolean", "default": False},
                   "description": "Документы с ошибкой или незакрытой записью в журнале."})
    for param in params:
        if param.get("name") == "limit":
            param["schema"]["minimum"] = 1
        if param.get("name") == "offset":
            param["schema"].update(minimum=0, maximum=MAX_OFFSET)


def _search_http_contract(contract):
    models = contract["components"]["schemas"]
    ops = contract["paths"]
    for admin_path in ("/api/admin/audit", "/api/admin/pipeline-errors"):
        for param in ops[admin_path]["get"]["parameters"]:
            if param.get("name") == "offset":
                param["schema"].update(minimum=0, maximum=(1 << 63) - 1)
    filters = ops["/api/admin/pipeline-errors"]["get"]["parameters"]
    for name, shape, label in (
        ("tool", {"type": "string"}, "Точное имя инструмента конвейера."),
        ("from", {"type": "string", "format": "date"}, "Первая дата last_seen_at включительно."),
        ("to", {"type": "string", "format": "date"}, "Последняя дата last_seen_at включительно."),
    ):
        filters.append({"name": name, "in": "query", "schema": shape, "description": label})
    for path in ("/api/admin/audit", "/api/admin/audit/export.csv", "/api/admin/pipeline-errors"):
        ops[path]["get"]["parameters"].append({"name": "timezone", "in": "query",
            "schema": {"type": "string", "default": "UTC"}, "description": "Часовой пояс календарных дат (IANA)."})
    search = ops["/api/search"]["post"]
    search["description"] = ("Поиск в доступных базах. stream=false возвращает полный ответ. "
                             "Ожидание декомпозиции задаётся настройкой models.llm.timeout_s. "
                             "Анонимные запросы доступны только для открытых баз и не сохраняются в истории.")
    models["SearchRequest"]["properties"]["question"].pop("maxLength", None)
    revise = ops["/api/search/sessions/{id}/question"]["post"]["requestBody"]
    revise["content"]["application/json"]["schema"]["properties"]["question"].pop("maxLength", None)
    contract["components"]["responses"]["PayloadTooLarge"]["description"] = "Превышен допустимый размер тела запроса."
    findings = models["AnswerBlock"]["properties"]["findings"]
    findings.pop("maxItems", None)
    findings["description"] = "Число находок задаётся настройками поиска."
    display = schema("answer_block")["properties"]["show_first"]
    models["SearchEvent"]["properties"]["show_first"] = display
    models["AnswerBlockDocument"]["properties"]["show_first"] = display
    models["SearchSessionDetail"]["allOf"][1]["properties"]["show_first"] = display


def _account_http_contract(contract):
    models = contract["components"]["schemas"]
    for name in ("LoginRequest", "SetupRequest", "PasswordChangeRequest", "UserCreateRequest", "UserPatchRequest"):
        for key, prop in models[name]["properties"].items():
            if key in {"username", "full_name", "password", "new_password", "current_password", "token"}:
                prop["minLength"] = 1
                prop.pop("maxLength", None)
            if key in {"username", "full_name"}:
                prop.update(pattern=r"^[^\x00]+$", allOf=[{"pattern": r"\S"}])
    ops = contract["paths"]
    ops["/api/me/password"]["post"]["description"] = "FR-64. Минимум для нового пароля задаёт администратор."
    reveal = ops["/api/me/key/reveal"]["post"]["requestBody"]["content"]["application/json"]["schema"]
    reveal["properties"]["password"]["minLength"] = 1
    created = ops["/api/admin/users"]["post"]["responses"]["200"]["content"]["application/json"]
    created["schema"] = {"allOf": [created["schema"], {"type": "object", "properties": {
        "generated_password": {"type": "string", "format": "password",
            "description": "Показывается один раз при генерации пароля сервером."}}}]}
    ops["/api/admin/users"]["get"]["responses"]["200"].setdefault("headers", {})["X-Librarian-Max-Request-Bytes"] = {
        "schema": {"type": "integer", "minimum": 1}, "description": "Бюджет тела JSON для формы учётной записи."}


def _describe_ui_contract(contract):
    """Document wire fields used by the UI acceptance cases in addition to the base registry."""
    models = contract["components"]["schemas"]
    models["SettingsValues"].setdefault("properties", {}).update(schema("settings")["properties"])
    ops = contract["paths"]
    state = models["SystemState"]["properties"]
    state["components"]["items"]["properties"]["enabled"] = {
        "type": "boolean", "description": "Включён ли соответствующий поисковый канал в настройках."}
    disk = state["disk"]["properties"]
    disk.update(
        volume_total_bytes={"type": "integer", "minimum": 0},
        volume_free_bytes={"type": "integer", "minimum": 0},
        usage_percent={"type": "integer", "minimum": 0, "maximum": 100},
        warning_percent={"type": "integer", "minimum": 1, "maximum": 100},
        warning={"type": "boolean"},
        checked_at={"type": "string", "format": "date-time"},
        stale={"type": "boolean"},
    )
    members = models["KbPatchRequest"]["properties"]["permitted_user_ids"]
    models["KbCreateRequest"]["properties"].update(permitted_user_ids=members,
        start_immediately={"type": "boolean", "default": True})
    models["KbAdmin"]["properties"].update(permitted_user_ids=members,
        last_public_change={"type": ["object", "null"], "properties": {
            "action": {"type": "string"}, "actor_name": {"type": "string"},
            "occurred_at": {"type": "string", "format": "date-time"}}})
    for path, method, names in (
        ("/api/me", "get", ["X-Librarian-Setup", "X-Librarian-State",
                            "X-Librarian-Locales", "X-Librarian-Language-From-Browser"]),
        ("/api/admin/settings", "get", ["X-Librarian-Environment-Keys"]),
        ("/api/admin/kbs", "post", ["ETag"]),
        ("/api/admin/kbs/{id}", "get", ["ETag"]),
        ("/api/admin/kbs/{id}", "patch", ["ETag"]),
        ("/api/admin/users/{id}", "get", ["X-API-Key-Id"]),
        ("/api/admin/users", "post", ["X-Generated-Password"]),
    ):
        headers = ops[path][method]["responses"]["200"].setdefault("headers", {})
        headers.update({name: {"schema": {"type": "string"}} for name in names})
    ops["/api/admin/kbs/{id}"]["patch"].setdefault("parameters", []).append(
        {"name": "If-Match", "in": "header", "schema": {"type": "string"}})
    ops["/api/search"]["post"].setdefault("parameters", []).append(
        {"name": "show_close", "in": "query", "schema": {"type": "boolean", "default": False}})
    from app.search import RetryInput
    retry_schema = RetryInput.model_json_schema(ref_template="#/components/schemas/{model}")
    models.update(retry_schema.pop("$defs", {}))
    ops["/api/search/sessions/{id}/blocks/{n}/retry"]["post"]["requestBody"] = {
        "required": False, "content": {"application/json": {"schema": retry_schema}}}
