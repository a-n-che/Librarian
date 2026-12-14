"""Stateless MCP Streamable HTTP binding, sharing REST domain services (С-4)."""
from __future__ import annotations

import base64
import binascii
import ipaddress
import json
import os
from functools import cache
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from jsonschema import Draft202012Validator, FormatChecker
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from app import __version__, db, documents, identity, metrics
from app.audit import record
from app.config import settings
from app.contracts import schema
from app.errors import AppError

router = APIRouter()
CURRENT = "2026-07-28"
LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26")
VERSIONS = [CURRENT, *LEGACY]
SERVER = {"name": "librarian", "version": __version__}
CAPABILITIES = {"tools": {}}
META = "io.modelcontextprotocol/"


def _object(properties=None, required=()):
    result = {"type": "object", "additionalProperties": False, "properties": properties or {}}
    if required:
        result["required"] = list(required)
    return result


@cache
def tool_definitions():
    uuid = {"type": "string", "format": "uuid"}
    string = {"type": "string"}
    decomposition = schema("decomposition")
    plan = {key: decomposition[key] for key in ("type", "properties", "required", "additionalProperties", "allOf")}
    search = _object({"question": {"type": "string", "minLength": 1},
                      "decomposition": plan, "kb_ids": {"type": "array", "items": uuid, "minItems": 1,
                                                         "uniqueItems": True}})
    search.update({"$defs": decomposition["$defs"], "oneOf": [{"required": ["question"]},
                                                             {"required": ["decomposition"]}]})
    info = _object({"id": uuid, "name": string, "description": string}, ("id", "name", "description"))
    fmt = {"enum": ["source", "md"]}
    document_response = _object({"document_id": uuid, "format": fmt, "url": string, "markdown": string},
                                ("document_id", "format"))
    document_response["oneOf"] = [{"properties": {"format": {"const": "source"}}, "required": ["url"]},
                                  {"properties": {"format": {"const": "md"}}, "required": ["markdown"]}]
    definitions = (
        ("librarian_search", "Поиск по доступным базам без сохранения истории.", search, schema("answer_block")),
        ("librarian_list_kbs", "Доступные владельцу ключа базы знаний и их описания.", _object(),
         _object({"items": {"type": "array", "items": info}}, ("items",))),
        ("librarian_get_document", "Markdown документа или ссылка на скачивание исходного файла.",
         _object({"document_id": uuid, "format": fmt}, ("document_id", "format")), document_response),
    )
    return {name: dict(name=name, description=description, inputSchema=inputs, outputSchema=output,
                       annotations={"readOnlyHint": True, "openWorldHint": False})
            for name, description, inputs, output in definitions}


@cache
def tool_validator(name, schema_key):
    return Draft202012Validator(tool_definitions()[name][schema_key], format_checker=FormatChecker())


def _endpoint_base(url, *, origin_only=False):
    parsed = urlsplit(url)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or any(c in url for c in ("\\", "#", "?")) or any(c.isspace() for c in url)
            or (origin_only and parsed.path not in ("", "/"))):
        raise ValueError("Invalid origin")
    hostname = parsed.hostname.encode("idna").decode("ascii").lower()
    authority = f"[{hostname}]" if ":" in hostname else hostname
    default_port = 443 if parsed.scheme == "https" else 80
    if parsed.port is not None and parsed.port != default_port:
        authority += f":{parsed.port}"
    origin = f"{parsed.scheme}://{authority}"
    return origin, origin + parsed.path.rstrip("/")


def _public_base(request):
    # Proxy headers and untrusted Host headers must not choose the links an agent
    # follows with a bearer key. Use an explicit canonical URL or the ASGI socket.
    configured = os.getenv("LIBRARIAN_PUBLIC_URL", "").strip()
    if configured:
        try:
            return _endpoint_base(configured)
        except (ValueError, UnicodeError):
            raise AppError(503, "PUBLIC_URL_INVALID", "Проверьте LIBRARIAN_PUBLIC_URL.") from None
    scheme = request.url.scheme
    server = request.scope.get("server") or ("localhost", 443 if scheme == "https" else 80)
    host, port = server[:2]
    authority = f"[{host}]" if ":" in host else host
    origin, _ = _endpoint_base(f"{scheme}://{authority}:{port}")
    return origin, origin + request.scope.get("root_path", "").rstrip("/")


def _absolute_route(request, route, **params):
    _, base = _public_base(request)
    return base + str(request.app.url_path_for(route, **params))


def authenticate(request):
    origin = request.headers.get("origin")
    if origin:
        # Deployments behind TLS proxies publish the browser's origin explicitly.
        # The default allows local clients; machine clients need no Origin header.
        try:
            presented, _ = _endpoint_base(origin, origin_only=True)
            trusted, _ = _public_base(request)
            valid = presented == trusted
            if not os.getenv("LIBRARIAN_PUBLIC_URL", "").strip():
                hostname = urlsplit(presented).hostname
                loopback = hostname == "localhost" or ipaddress.ip_address(hostname).is_loopback
                valid = loopback and presented == _endpoint_base(str(request.base_url))[0]
        except (ValueError, UnicodeError):
            valid = False
        if not valid:
            raise AppError(403, "ORIGIN_FORBIDDEN", "Источник запроса MCP не разрешён.")

    has_auth = "authorization" in request.headers
    with db.tx() as conn:
        if not settings(conn)["mcp.enabled"]:
            raise AppError(404, "NOT_FOUND", "MCP отключён.")
        if not has_auth:
            record(conn, "auth_denied", actor_type="SERVICE", actor_name="anonymous", result="DENIED",
                   address=request.client.host if request.client else None)
    if not has_auth:
        raise AppError(401, "AUTH_REQUIRED", "Для MCP требуется ключ API.")
    actor = identity.principal(request)
    if actor.via != "key":
        raise AppError(401, "AUTH_REQUIRED", "Для MCP требуется ключ API.")
    return actor


def execute_tool(name, arguments, actor, request):
    from app.search import available_bases, run_search

    if name == "librarian_list_kbs":
        return {"items": available_bases(actor, "ALL", [])}
    if name == "librarian_get_document":
        id_ = UUID(arguments["document_id"])
        doc = documents.authorized_document(actor, id_)
        result = {"document_id": str(id_), "format": arguments["format"]}
        if result["format"] == "md":
            result["markdown"] = documents.read_markdown(doc)
        else:
            documents.source_exists(doc)
            result["url"] = _absolute_route(request, "download_source", id=id_)
        return result
    selected = arguments.get("kb_ids")
    answer = run_search(actor, arguments.get("question"), "EXPLICIT" if selected else "AUTO",
                        selected or (), decomposition=arguments.get("decomposition"))
    for block in answer["blocks"]:
        for finding in block["findings"]:
            links = finding["links"]
            for kind, route in (("source", "download_source"), ("md", "document_root")):
                if links.get(kind) is not None:
                    links[kind] = _absolute_route(request, route, id=finding["document_id"])
    return answer


def _error(id_, code, message, status=200, data=None):
    error = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return JSONResponse({"jsonrpc": "2.0", "id": id_, "error": error}, status_code=status)


def _tool_error(code, message):
    return {"isError": True, "content": [{"type": "text", "text": json.dumps(
        {"code": code, "message": message}, ensure_ascii=False)}]}


def _decode_name(value):
    if value and value.startswith("=?base64?") and value.endswith("?="):
        try:
            return base64.b64decode(value[9:-2], validate=True).decode("utf-8")
        except (binascii.Error, UnicodeError):
            return None
    return value


def dispatch(body, actor, request):
    if not isinstance(body, dict) or body.get("jsonrpc") != "2.0" or not isinstance(body.get("method"), str):
        return _error(None, -32600, "Invalid Request", 400)
    method = body["method"]
    id_ = body.get("id")
    if "id" in body and type(id_) not in (str, int):
        return _error(None, -32600, "Invalid request ID", 400)
    params = body.get("params", {})
    if not isinstance(params, dict) or not isinstance(params.get("_meta", {}), dict):
        return _error(id_, -32602, "Invalid params", 400)
    meta = params.get("_meta", {})
    header = request.headers.get("mcp-protocol-version")
    declared = meta.get(META + "protocolVersion")
    modern = declared is not None or header == CURRENT
    if modern:
        if not header or header != declared or request.headers.get("mcp-method") != method:
            return _error(id_, -32020, "Header mismatch", 400)
        if method == "tools/call" and _decode_name(request.headers.get("mcp-name")) != params.get("name"):
            return _error(id_, -32020, "Header mismatch", 400)
    if (header is not None and header not in VERSIONS) or (declared is not None and declared != CURRENT):
        return _error(id_, -32022, "Unsupported protocol version", 400,
                      {"supported": VERSIONS, "requested": declared or header})
    if modern and "id" in body and not isinstance(meta.get(META + "clientCapabilities"), dict):
        return _error(id_, -32602, "Missing client capabilities", 400)
    if "id" not in body:
        if method.startswith("notifications/"):
            return Response(status_code=202)
        return _error(None, -32600, "Request ID required", 400)
    if method == "initialize" and not modern:
        requested = params.get("protocolVersion")
        if not isinstance(requested, str):
            return _error(id_, -32602, "Missing protocolVersion")
        result = {"protocolVersion": requested if requested in LEGACY else LEGACY[0],
                  "capabilities": CAPABILITIES, "serverInfo": SERVER}
    elif method == "server/discover" and modern:
        result = {"supportedVersions": VERSIONS, "capabilities": CAPABILITIES, "ttlMs": 0,
                  "cacheScope": "private", "_meta": {META + "serverInfo": SERVER}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": list(tool_definitions().values())}
        if modern:
            result.update(ttlMs=0, cacheScope="private")
    elif method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str) or name not in tool_definitions():
            return _error(id_, -32602, "Unknown tool")
        metrics.increment("mcp_calls")
        args = params.get("arguments", {})
        error = next(tool_validator(name, "inputSchema").iter_errors(args), None)
        if error is not None:
            result = _tool_error("INVALID_ARGUMENTS", "Проверьте аргументы инструмента: " + str(error.validator))
        else:
            try:
                value = execute_tool(name, args, actor, request)
                if not tool_validator(name, "outputSchema").is_valid(value):
                    raise AppError(500, "RESULT_INVALID", "Ошибка формата результата.")
                result = {"isError": False, "structuredContent": value,
                          "content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}]}
            except AppError as exc:
                result = _tool_error(exc.code, exc.message)
            except SQLAlchemyError:
                result = _tool_error("DATABASE_UNAVAILABLE", "Метабаза недоступна.")
    else:
        return _error(id_, -32601, "Method not found", 404 if modern else 200)
    if modern:
        result["resultType"] = "complete"
    return JSONResponse({"jsonrpc": "2.0", "id": id_, "result": result})


@router.post("/mcp", operation_id="mcp")
async def mcp_endpoint(request: Request):
    actor = await run_in_threadpool(authenticate, request)
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        return _error(None, -32600, "Expected application/json", 415)
    accept = request.headers.get("accept", "*/*")
    if not any(kind in accept for kind in ("application/json", "application/*", "*/*")):
        return _error(None, -32600, "Expected Accept: application/json, text/event-stream", 406)
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        return _error(None, -32700, "Parse error", 400)
    return await run_in_threadpool(dispatch, body, actor, request)


@router.get("/mcp", include_in_schema=False)
def mcp_get(request: Request):
    authenticate(request)
    # The legacy binding permits 405 when the server offers no standalone stream.
    return Response(status_code=405, headers={"Allow": "POST"})
