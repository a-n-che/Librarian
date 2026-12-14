"""Public application and internal Docker health listener."""

import logging
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from starlette.exceptions import HTTPException

from app import __version__, audit, config, db, documents, identity, knowledge, mcp, model_downloads, search
from app.contracts import openapi
from app.errors import AppError
from app.monitor import monitor, router as monitoring_routes
from app.transport import Transport, bind_contracts

log = logging.getLogger(__name__)
BASE = Path(__file__).resolve().parent.parent


@asynccontextmanager
async def lifespan(app):
    from app.jobs import start_scheduler
    from app.models import select_runtime, warmup
    stopped = threading.Event()
    reload_models = {kind: threading.Event() for kind in ("llm", "embedding")}
    selection_lock = threading.Lock()
    initialized = threading.Event()
    app.state.database_initialized = initialized
    monitor.start()

    def after_change(changed, values):
        for kind, event in reload_models.items():
            if any(f"models.{kind}.{field}" in changed for field in ("mode", "model", "source", "device", "url", "api_key")):
                with selection_lock:
                    select_runtime(kind, values)
                    event.set()
        monitor.wake.set()

    unsubscribe = config.subscribe(after_change)

    def startup():
        while not stopped.is_set():
            try:
                db.migrate()
            except AppError as err:
                log.error("Initial settings could not be applied: %s %s", err.code, (err.details or {}).get("keys", []))
                stopped.wait(5)
                continue
            except (OperationalError, SQLAlchemyError, OSError):
                log.warning("Database migration pending; retry in five seconds")
                stopped.wait(5)
                continue
            if stopped.is_set():
                return
            try:
                model_downloads.resume()
            except (OSError, ValueError):
                log.warning("Model download catalog unavailable at startup")
            scheduler = start_scheduler()
            initialized.set()
            for event in reload_models.values():
                event.set()
            monitor.wake.set()
            stopped.wait()
            scheduler.stop()
            return

    def load_model(kind, event):
        import time
        from app.models import health
        retry_at = 0
        last_mode = None
        while not stopped.is_set():
            requested = event.wait(timeout=1)
            if requested:
                event.clear()
            if not initialized.is_set() or stopped.is_set() or (not requested and time.monotonic() < retry_at):
                continue
            try:
                # A lost database connection must not replace a resident model
                # with an unrelated deployment default during a retry.
                with db.tx() as conn:
                    values = config.settings(conn)
                with selection_lock:
                    if event.is_set():  # A new selection committed during the read.
                        continue
                    select_runtime(kind, values)
                mode = values[f"models.{kind}.mode"]
                if requested or last_mode != mode or (mode != "off" and health(kind, values)["state"] != "ok"):
                    warmup(values, kinds=(kind,))
                    monitor.wake.set()
                last_mode = mode
            except Exception as exc:
                log.warning("Model warmup pending for %s (%s)", kind, type(exc).__name__)
            retry_at = time.monotonic() + 60

    workers = [threading.Thread(target=startup, daemon=True, name="database-startup")]
    workers.extend(threading.Thread(target=load_model, args=(kind, event), daemon=True, name=f"{kind}-warmup")
                   for kind, event in reload_models.items())
    for worker in workers:
        worker.start()
    try:
        yield
    finally:
        unsubscribe()
        stopped.set()
        for event in reload_models.values():
            event.set()
        monitor.stop()
        for worker in workers:
            worker.join(timeout=2)


def _static_dir():
    installed = BASE / "static"
    return installed if installed.is_dir() else BASE / "frontend" / "dist"


def create_app(*, background=True):
    api = FastAPI(title="Библиотекарь", version=__version__, docs_url=None, redoc_url=None,
                  openapi_url=None, lifespan=lifespan if background else None)
    api.add_middleware(Transport)
    api.openapi = openapi
    for router in (identity.router, knowledge.router, search.router, documents.router, config.router,
                   monitoring_routes, audit.router, mcp.router, model_downloads.router):
        api.include_router(router)

    @api.exception_handler(AppError)
    async def app_error(request, exc):
        return JSONResponse(exc.payload(), status_code=exc.status)

    @api.exception_handler(RequestValidationError)
    async def bad_request(request, exc):
        invalid_json = any(e["type"] == "json_invalid" for e in exc.errors())
        status = 400 if invalid_json else 422
        return JSONResponse(dict(code="INVALID_JSON" if invalid_json else "VALIDATION_ERROR",
            message="Проверьте параметры запроса.", details={"fields": [list(e["loc"]) for e in exc.errors()]}),
            status_code=status)

    @api.exception_handler(HTTPException)
    async def http_error(request, exc):
        detail = exc.detail
        if isinstance(detail, dict) and "code" in detail and "message" in detail:
            payload = detail
        else:
            payload = dict(code=f"HTTP_{exc.status_code}", message=str(detail), details=None)
        return JSONResponse(payload, status_code=exc.status_code, headers=exc.headers)

    @api.exception_handler(IntegrityError)
    async def conflict(request, exc):
        return JSONResponse(dict(code="CONFLICT", message="Данные были изменены. Обновите страницу.", details=None),
                            status_code=409)

    @api.exception_handler(OperationalError)
    async def unavailable(request, exc):
        return JSONResponse(dict(code="DB_UNAVAILABLE", message="Метабаза временно недоступна.", details=None),
                            status_code=503)

    @api.exception_handler(Exception)
    async def unexpected(request, exc):
        # Exceptions may include SQL parameters, document contents or credentials.
        log.error("Unhandled %s in %s", type(exc).__name__, getattr(request.scope.get("route"), "name", "route"))
        return JSONResponse(dict(code="INTERNAL_ERROR", message="Внутренняя ошибка сервера.", details=None),
                            status_code=500)

    @api.get("/api/openapi.json")
    def published_contract():
        return openapi()

    @api.get("/assets/{path:path}")
    def asset(path: str):
        root = (_static_dir() / "assets").resolve()
        candidate = (root / path).resolve()
        if not candidate.is_relative_to(root) or not candidate.is_file():
            raise AppError(404, "ASSET_NOT_FOUND", "Файл не найден.")
        return FileResponse(candidate, headers={"Cache-Control": "public, max-age=31536000, immutable"})

    def spa():
        index = _static_dir() / "index.html"
        if not index.is_file():
            raise AppError(503, "UI_NOT_BUILT", "Интерфейс ещё не собран.")
        return FileResponse(index, media_type="text/html", headers={"Cache-Control": "no-cache"})

    api.get("/")(spa)
    # Browser navigation should resolve Vue's routes after a page refresh.
    # All API paths and all unrecognized first path segments keep their normal 404.
    @api.get("/{route:path}", include_in_schema=False)
    def spa_navigation(route: str):
        if route.split("/", 1)[0] not in {"setup", "login", "search", "history", "documents", "profile",
                "kbs", "users", "settings", "monitoring", "audit", "errors", "admin", "account", "logs"}:
            raise AppError(404, "NOT_FOUND", "Страница не найдена.")
        return spa()

    bind_contracts(api)
    return api


app = create_app()
internal = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@internal.get("/health")
def health():
    state = monitor.snapshot()["server_state"]
    return {"status": "ok" if state == "ready" else "degraded", "version": __version__, "server_state": state}
