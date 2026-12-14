"""Shared HTTP limits, security headers, and versioned REST contract validation."""

import asyncio
import contextvars
import json
import logging
import os
import re
import time
import uuid
from datetime import datetime, timezone

from fastapi.routing import APIRoute
from jsonschema import Draft202012Validator, FormatChecker
from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse
from starlette.routing import request_response

from app.contracts import openapi
from app import errors
from app.errors import AppError

request_id = contextvars.ContextVar("request_id", default=None)
BODY_LIMIT = 1024 * 1024


class LogFormatter(logging.Formatter):
    def format(self, record):
        return json.dumps(dict(ts=datetime.now(timezone.utc).isoformat(), level=record.levelname,
                               module=record.name, message=record.getMessage(),
                               request_id=request_id.get()), ensure_ascii=False)


def configure_logging():
    import sys
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(LogFormatter())
    logger = logging.getLogger()
    logger.handlers[:] = [handler]
    logger.setLevel(os.getenv("LIBRARIAN_LOG_LEVEL", "INFO").upper())
    for name in ("httpx", "httpcore", "uvicorn.access", "opensearch", "sqlalchemy.engine", "urllib3"):
        logging.getLogger(name).setLevel(logging.WARNING)


class Transport:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        ident = str(uuid.uuid4())
        token = request_id.set(ident)

        async def with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = ident
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("Referrer-Policy", "no-referrer")
                if scope["path"].startswith("/api/documents/md/"):
                    from app.documents import CSP
                    headers.setdefault("Content-Security-Policy", CSP)
                else:
                    headers.setdefault("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; frame-ancestors 'self'; base-uri 'none'; form-action 'self'")
                if scope["path"].startswith(("/api/", "/mcp")):
                    headers.setdefault("Cache-Control", "no-store")
                if scope["path"] == "/api/me":
                    from app.monitor import monitor
                    headers["X-Librarian-State"] = monitor.snapshot()["server_state"]
            await send(message)
        try:
            startup = getattr(scope["app"].state, "database_initialized", None)
            db_request = (scope["path"].startswith("/api/") and scope["path"] != "/api/openapi.json"
                          or scope["path"] == "/mcp")
            if db_request and startup is not None and not startup.is_set():
                error = AppError(503, "DB_INITIALIZING", "Метабаза подготавливается. Повторите запрос.")
                return await JSONResponse(error.payload(), status_code=503,
                                          headers={"Retry-After": "3"})(scope, receive, with_headers)
            if scope["method"] not in ("POST", "PUT", "PATCH", "DELETE"):
                return await self.app(scope, receive, with_headers)
            data = bytearray()
            while True:
                event = await receive()
                if event["type"] == "http.disconnect":
                    return
                chunk = event.get("body", b"")
                if len(chunk) > BODY_LIMIT - len(data):
                    error = AppError(413, "BODY_TOO_LARGE", "Слишком большое тело запроса.")
                    return await JSONResponse(error.payload(), status_code=413)(scope, receive, with_headers)
                data.extend(chunk)
                if not event.get("more_body", False):
                    break
            sent = False

            async def replay():
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": bytes(data), "more_body": False}
                return await receive()
            return await self.app(scope, replay, with_headers)
        finally:
            request_id.reset(token)


def _make_validator(spec):
    if spec is None:
        return None
    return Draft202012Validator({"components": openapi()["components"], **spec}, format_checker=FormatChecker())


def _invalid_constant(_):
    raise ValueError("JSON only permits finite numbers")


def _attach(route, operation):
    body = operation.get("requestBody", {})
    inp = _make_validator(body.get("content", {}).get("application/json", {}).get("schema"))
    outputs = {int(code): _make_validator(response["content"]["application/json"].get("schema"))
               for code, response in operation["responses"].items() if str(code).isdigit()
               and "application/json" in response.get("content", {}) and int(code) < 400}
    endpoint = route.get_route_handler()

    async def checked(request):
        if inp and await request.body():
            try:
                payload = json.loads(await request.body(), parse_constant=_invalid_constant)
            except (UnicodeError, ValueError):
                raise AppError(400, "INVALID_JSON", "Тело запроса должно быть JSON.") from None
            err = next(inp.iter_errors(payload), None)
            if err:
                field = list(err.absolute_path)
                raise AppError(422, "VALIDATION_ERROR", "Проверьте поля запроса.", {"path": field, "rule": err.validator})
        # Limit work up to response headers. SSE, downloads and CSV stream
        # independently once their producer has been returned by the handler.
        started = time.monotonic()
        start_token = errors.request_started.set(started)
        deadline = started + errors.CORE_TIMEOUT
        token = errors.request_deadline.set(deadline)
        loop = asyncio.get_running_loop()
        timeout = asyncio.timeout(errors.CORE_TIMEOUT)

        def extend(seconds):
            # FastAPI runs synchronous handlers in worker threads. asyncio
            # timer handles must be changed on the event loop that owns them.
            nonlocal deadline
            deadline = max(deadline, time.monotonic() + seconds)
            def reschedule():
                if not timeout.expired() and not finished:
                    timeout.reschedule(loop.time() + max(0, deadline - time.monotonic()))
            loop.call_soon_threadsafe(reschedule)
            return deadline

        finished = False
        extension_token = errors.model_wait_extension.set(extend)
        try:
            async with timeout:
                response = await endpoint(request)
                errors.request_deadline.set(deadline)
                errors.check_deadline()
        except TimeoutError:
            if timeout.expired():
                errors.request_deadline.set(deadline)
                raise errors.timeout_error() from None
            raise
        finally:
            finished = True
            errors.model_wait_extension.reset(extension_token)
            errors.request_deadline.reset(token)
            errors.request_started.reset(start_token)
        out = outputs.get(response.status_code)
        if out and response.media_type == "application/json" and hasattr(response, "body"):
            err = next(out.iter_errors(json.loads(response.body)), None)
            if err:
                logging.getLogger(__name__).error("Response violates contract %s at %s (%s)",
                    operation["operationId"], ".".join(map(str, err.absolute_path)), err.validator)
                raise AppError(500, "RESPONSE_INVALID", "Внутренняя ошибка формата ответа.")
        return response
    route.app = request_response(checked)


def bind_contracts(application):
    declarations = openapi()["paths"]
    for route in application.routes:
        if not isinstance(route, APIRoute):
            continue
        # Match names of path parameters by position (e.g. {kb_id} vs {id}).
        key = re.sub(r"\{[^{}]+\}", "{}", route.path)
        candidates = [ops for path, ops in declarations.items() if re.sub(r"\{[^{}]+\}", "{}", path) == key]
        if candidates:
            for method in route.methods:
                op = candidates[0].get(method.lower())
                if op and not route.path.startswith("/mcp"):
                    _attach(route, op)
                    break
