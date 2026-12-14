import base64
from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app import documents, mcp
from app.errors import AppError


@pytest.fixture
def server(monkeypatch):
    config = {"mcp.enabled": True}
    actor = SimpleNamespace(via="key")
    events = []
    monkeypatch.setattr(mcp.db, "tx", lambda: nullcontext(None))
    monkeypatch.setattr(mcp, "settings", lambda conn: config)
    monkeypatch.setattr(mcp, "record", lambda conn, action, **kw: events.append(action))
    monkeypatch.setattr(mcp.metrics, "increment", events.append)
    monkeypatch.setattr(mcp.identity, "principal", lambda request: actor)
    app = FastAPI()
    app.include_router(mcp.router)
    app.include_router(documents.router)

    @app.exception_handler(AppError)
    def api_error(request: Request, exc: AppError):
        return JSONResponse(exc.payload(), status_code=exc.status)

    client = TestClient(app, headers={"Authorization": "Bearer test",
                                      "Accept": "application/json, text/event-stream"})
    return client, actor, config, events


def rpc(client, method, params=None, *, modern=False, headers=None, id_=1):
    params = dict(params or {})
    fields = {}
    if modern:
        params["_meta"] = {mcp.META + "protocolVersion": mcp.CURRENT,
                           mcp.META + "clientInfo": {"name": "tests", "version": "1"},
                           mcp.META + "clientCapabilities": {}}
        fields = {"MCP-Protocol-Version": mcp.CURRENT, "Mcp-Method": method}
        if method == "tools/call":
            fields["Mcp-Name"] = params["name"]
    body = {"jsonrpc": "2.0", "method": method, "params": params}
    if id_ is not None:
        body["id"] = id_
    fields.update(headers or {})
    return client.post("/mcp", json=body, headers=fields)


def test_current_discovery_and_legacy_lifecycle(server):
    client, _, _, _ = server
    hello = rpc(client, "server/discover", modern=True).json()["result"]
    assert hello["supportedVersions"][0] == mcp.CURRENT and hello["resultType"] == "complete"
    legacy = rpc(client, "initialize", {"protocolVersion": "2025-11-25"}).json()["result"]
    assert legacy["protocolVersion"] == "2025-11-25" and "tools" in legacy["capabilities"]
    assert rpc(client, "notifications/initialized", id_=None).status_code == 202
    for modern in (True, False):
        listing = rpc(client, "tools/list", modern=modern).json()["result"]
        assert {t["name"] for t in listing["tools"]} == set(mcp.tool_definitions())
        assert all("inputSchema" in t and "outputSchema" in t for t in listing["tools"])
    invalid = rpc(client, "tools/list", modern=True, headers={"Mcp-Method": "different"})
    assert (invalid.status_code, invalid.json()["error"]["code"]) == (400, -32020)
    assert rpc(client, "invalid-method", modern=True).status_code == 404


def test_key_required_and_setting_immediate(server):
    client, _, config, events = server
    del client.headers["Authorization"]
    for method in ("POST", "GET"):
        assert client.request(method, "/mcp").status_code == 401
    assert events.count("auth_denied") == 2
    client.headers["Authorization"] = "Bearer test"
    assert rpc(client, "tools/list", headers={"Origin": "https://untrusted.invalid"}).status_code == 403
    config["mcp.enabled"] = False
    assert rpc(client, "tools/list").status_code == 404


def test_ready_decomposition_uses_shared_search_and_absolute_links(server, monkeypatch):
    from app import search
    client, actor, _, events = server
    answer = mcp.schema("answer_block")["examples"][0]
    import copy
    example = copy.deepcopy(answer)
    seen = []

    def shared_search(*args, **kwargs):
        seen.append((args, kwargs))
        return example

    monkeypatch.setattr(search, "run_search", shared_search)
    plan = mcp.schema("decomposition")["examples"][1]
    kb = str(uuid4())
    params = {"name": "librarian_search", "arguments": {"decomposition": plan, "kb_ids": [kb]}}
    result = rpc(client, "tools/call", params, modern=True).json()["result"]
    assert not result["isError"]
    assert seen == [((actor, None, "EXPLICIT", [kb]), {"decomposition": plan})]
    assert result["structuredContent"]["blocks"][0]["findings"][0]["links"]["md"].startswith("http://testserver/api/documents/")
    assert events == ["mcp_calls"]
    invalid = copy.deepcopy(plan)
    del invalid["sub_questions"][1]["parent"]
    params["arguments"]["decomposition"] = invalid
    assert rpc(client, "tools/call", params).json()["result"]["isError"]
    assert len(seen) == 1


def test_mcp_accepts_long_questions_and_eight_part_plans(server, monkeypatch):
    from app import search
    from jsonschema import Draft202012Validator

    client, _, _, _ = server
    question = "Вопрос " * 500
    subs = [{"id": f"q{i}", "type": "independent", "text": question + str(i)} for i in range(1, 9)]
    subs[0]["search_hint"] = []
    subs[1]["search_hint"] = ["тариф"]
    plan = {"mode": "decomposed", "sub_questions": subs}
    answer = {**plan, "schema_version": "1.1.0", "blocks": [
        {"sub_question_id": sub["id"], "status": "not_found", "findings": []} for sub in subs]}
    def run_search(actor, question, mode, selected, *, decomposition):
        assert decomposition == plan
        return answer
    monkeypatch.setattr(search, "run_search", run_search)
    tools = rpc(client, "tools/list").json()["result"]["tools"]
    tool = next(tool for tool in tools if tool["name"] == "librarian_search")
    inputs = Draft202012Validator(tool["inputSchema"])
    inputs.validate({"question": question})
    inputs.validate({"decomposition": plan})
    result = rpc(client, "tools/call", {"name": tool["name"], "arguments": {"decomposition": plan}}).json()["result"]
    assert result["structuredContent"] == answer
    Draft202012Validator(tool["outputSchema"]).validate(answer)


def test_document_calls_and_domain_errors(server, monkeypatch):
    client, actor, _, _ = server
    doc_id = str(uuid4())
    seen = []

    def lookup(user, id_):
        seen.append((user, str(id_)))
        return {"id": id_}
    monkeypatch.setattr(documents, "authorized_document", lookup)
    monkeypatch.setattr(documents, "read_markdown", lambda doc: "# Регламент")
    monkeypatch.setattr(documents, "source_exists", lambda doc: True)
    params = {"name": "librarian_get_document", "arguments": {"document_id": doc_id, "format": "md"}}
    encoded = base64.b64encode(params["name"].encode()).decode()
    response = rpc(client, "tools/call", params, modern=True, headers={"Mcp-Name": f"=?base64?{encoded}?="})
    assert response.json()["result"]["structuredContent"]["markdown"] == "# Регламент"
    params["arguments"]["format"] = "source"
    assert rpc(client, "tools/call", params).json()["result"]["structuredContent"]["url"].endswith(f"/{doc_id}/source")
    assert seen == [(actor, doc_id), (actor, doc_id)]

    def denied(*_):
        raise AppError(403, "FORBIDDEN", "Нет доступа")

    monkeypatch.setattr(documents, "authorized_document", denied)
    result = rpc(client, "tools/call", params).json()["result"]
    assert result["isError"] and "FORBIDDEN" in result["content"][0]["text"]


def test_reverse_proxy_canonical_links_and_origin(server, monkeypatch):
    client, _, _, _ = server
    id_ = str(uuid4())
    call = {"name": "librarian_get_document", "arguments": {"document_id": id_, "format": "source"}}
    monkeypatch.setattr(documents, "authorized_document", lambda *_: {})
    monkeypatch.setattr(documents, "source_exists", lambda doc: True)
    monkeypatch.setenv("LIBRARIAN_PUBLIC_URL", "https://library.example.org/")
    # The socket is HTTP and the proxy can rewrite Host. Only the configured
    # public origin should affect links or authorize a browser request.
    headers = {"Host": "internal:8000", "Origin": "https://library.example.org:443",
               "X-Forwarded-Host": "untrusted.invalid", "X-Forwarded-Proto": "http",
               "Forwarded": "host=untrusted.invalid;proto=http"}
    result = rpc(client, "tools/call", call, headers=headers).json()["result"]
    assert result["structuredContent"]["url"] == f"https://library.example.org/api/documents/{id_}/source"
    for origin in ("http://library.example.org", "https://untrusted.invalid", "http://[", "https://library.example.org:444"):
        assert rpc(client, "tools/list", headers={**headers, "Origin": origin}).status_code == 403
    monkeypatch.delenv("LIBRARIAN_PUBLIC_URL")
    response = rpc(client, "tools/call", call, headers={"Host": "untrusted.invalid",
                                                       "X-Forwarded-Proto": "https"})
    assert response.json()["result"]["structuredContent"]["url"] == f"http://testserver/api/documents/{id_}/source"
