"""REST endpoints and public synchronous callable for MCP."""

from concurrent.futures import ThreadPoolExecutor
import logging
from secrets import token_urlsafe
from threading import BoundedSemaphore
from time import monotonic
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from app import config, db, identity, search_history as history, search_streams as streams
from app.errors import AppError, check_deadline, request_deadline
from app.search_core import available_bases, run_search, search_settings, search_timeout, validate_question


router = APIRouter()
logger = logging.getLogger(__name__)
_workers = ThreadPoolExecutor(max_workers=32, thread_name_prefix="search")
_slots = BoundedSemaphore(32)
Mode = Literal["AUTO", "ALL", "EXPLICIT"]


class SearchSelection(BaseModel):
    question: str
    kb_mode: Mode = "AUTO"
    kb_ids: list[UUID] = Field(default_factory=list)


class SearchInput(SearchSelection):
    stream: bool = True
    block: list[dict] | None = None


class RevisedQuestion(BaseModel):
    question: str
    kb_mode: Mode | None = None
    kb_ids: list[UUID] | None = None


class ChangedQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    type: Literal["independent", "refinement"] | None = None
    parent: str | None = None
    text: str
    search_hint: list[str] = Field(default_factory=list)


class RetryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sub_questions: list[ChangedQuestion] = Field(default_factory=list)
    show_close: bool = False


def start(request, response, actor, question, mode, ids, streaming, show_close, revise_id=None, block=None):
    question = validate_question(question)
    ids = list(map(str, ids))
    bases = available_bases(actor, mode, ids)
    settings = search_settings(actor, config.settings())
    plan = None
    if block is not None:
        if streaming or sum(q.get("type") == "independent" for q in block) != 1:
            raise AppError(422, "invalid_block", "Для повтора передайте один блок и stream=false.")
        if actor.kind == "anonymous" and len(block) > 1 and not settings.get("security.allow_anonymous_decomposition", True):
            raise AppError(403, "forbidden", "Для поиска с уточнениями требуется вход.")
        planned = [{**q, "text": validate_question(q.get("text"))} for q in block]
        plan = {"mode": "as_is" if len(block) == 1 else "decomposed", "sub_questions": planned}
    if not _slots.acquire(blocking=False):
        raise AppError(429, "too_many_searches", "Слишком много одновременных поисков.")
    search_id = str(db.uuid7()) if actor.user_id else token_urlsafe(32)
    session_id = revise_id or search_id
    def execute(events=None, diagnostics=None):
        answer = run_search(actor, question, mode, ids, decomposition=plan, on_event=events, show_close=show_close,
                            prepared_bases=bases, diagnostics=diagnostics, active_settings=settings)
        if actor.user_id and plan is None:
            history.save_answer(actor.user_id, session_id, revise_id is not None,
                                question, mode, ids, answer)
        return answer
    if not streaming:
        try:
            return execute()
        finally:
            _slots.release()
    try:
        budget = search_timeout(settings)
        expires = monotonic() + budget
        feed = streams.register(search_id, actor.user_id, {kb["id"] for kb in bases}, expires)
        url = f"/api/search/{search_id}/events"
        feed.send("search.accepted", {"search_id": search_id, "kb_mode": mode})
        if actor.user_id is None:
            response.set_cookie("lb_search", feed.secret, path=url, max_age=budget + streams.REPLAY_SECONDS, httponly=True,
                                secure=request.url.scheme == "https", samesite="strict")
        def process():
            # The accepted search has its own budget, including its history write.
            token = request_deadline.set(expires)
            try:
                check_deadline()
                diagnostics = {} if getattr(actor, "role", None) == "ADMIN" else None
                answer = execute(feed.send, diagnostics)
                final = {k: answer[k] for k in ("used_kb_ids", "elapsed_ms", "degraded")}
                if "degraded_reason" in answer:
                    final["degraded_reason"] = answer["degraded_reason"]
                if diagnostics is not None:
                    final["diagnostics"] = diagnostics
                feed.send("search.done", final)
            except AppError as exc:
                if exc.code == "CORE_TIMEOUT":
                    feed.send("search.failed", {"code": "search_timeout", "message": "Превышено время поиска."})
                else:
                    feed.send("search.failed", {"code": exc.code, "message": exc.message})
            except Exception as exc:
                # Library exceptions can contain source text, binds or prompts.
                logger.error("search worker failure (%s)", type(exc).__name__)
                feed.send("search.failed", {"code": "unavailable", "message": "Не удалось завершить поиск."})
            finally:
                request_deadline.reset(token)
                _slots.release()
        _workers.submit(process)
    except Exception:
        _slots.release()
        raise
    return {"search_id": search_id, "stream_url": url}


@router.post("/api/search", operation_id="createSearch")
def create_search(body: SearchInput, request: Request, response: Response, show_close: bool = False):
    return start(request, response, identity.principal(request), body.question, body.kb_mode,
                 body.kb_ids, body.stream, show_close, block=body.block)


@router.get("/api/search/{id}/events", operation_id="searchEvents")
def search_events(id: str, request: Request):
    actor = identity.principal(request)
    feed = streams.lookup(id, actor, request.cookies.get("lb_search"))
    try:
        after = int(request.headers.get("last-event-id", "0"))
        if after < 0 or after > len(feed.events):
            raise ValueError
    except ValueError as exc:
        raise AppError(400, "invalid_event_id", "Некорректный номер события.") from exc
    def iterate():
        pos = after
        while True:
            received, done = feed.receive(pos)
            # Re-authenticate and re-evaluate ACLs before every batch including replays.
            try:
                current = identity.principal(request)
                if (current.user_id != feed.owner or
                        (current.kind == "anonymous" and not current.can_search_anonymously) or
                        not feed.visible.issubset(set(map(str, current.visible_kb_ids())))):
                    raise AppError(403, "forbidden", "Доступ к потоку отозван.")
            except AppError as exc:
                yield streams.frame(pos + 1, "search.failed", {"code": exc.code, "message": exc.message})
                return
            if not received and not done:
                yield ": heartbeat\n\n"
            for name, payload in received:
                pos += 1
                if name == "search.done" and "diagnostics" in payload and current.role != "ADMIN":
                    payload = {key: value for key, value in payload.items() if key != "diagnostics"}
                yield streams.frame(pos, name, payload)
            if done:
                streams.forget(id, feed)
                return
    return StreamingResponse(iterate(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.get("/api/search/sessions", operation_id="listSearchSessions")
def list_sessions(request: Request, q: str = "", limit: int = Query(50, ge=1, le=200),
                  offset: int = Query(0, ge=0, le=db.MAX_OFFSET)):
    return history.list_sessions(identity.authenticated(request).user_id, q, limit, offset)


@router.delete("/api/search/sessions", operation_id="clearSearchSessions")
def clear_sessions(request: Request):
    actor = identity.authenticated(request)
    with db.tx() as conn:
        conn.execute(text("DELETE FROM search_sessions WHERE user_id=:owner"), {"owner": actor.user_id})
    return {}


@router.post("/api/search/sessions/resolve", operation_id="resolveSearchSession")
def resolve_session(request: Request, body: SearchSelection):
    return history.resolve(identity.authenticated(request), body.question, body.kb_mode, body.kb_ids)


@router.get("/api/search/sessions/{id}", operation_id="getSearchSession")
def read_session(id: UUID, request: Request):
    return history.get_detail(identity.authenticated(request), id)


@router.delete("/api/search/sessions/{id}", operation_id="deleteSearchSession")
def remove_session(id: UUID, request: Request):
    owner = identity.authenticated(request).user_id
    with db.tx() as conn:
        removed = conn.execute(text("""
            DELETE FROM search_sessions WHERE id=:id AND user_id=:owner RETURNING id
        """), {"id": id, "owner": owner}).scalar_one_or_none()
        if removed is None:
            raise history.not_found()
    return {}


@router.post("/api/search/sessions/{id}/question", operation_id="reviseQuestion")
def revise_question(id: UUID, body: RevisedQuestion, request: Request, response: Response):
    actor = identity.authenticated(request)
    with db.tx() as conn:
        stored = history.session(conn, actor.user_id, id)
    return start(request, response, actor, body.question, body.kb_mode or stored["kb_mode"],
                 stored["kb_ids"] if body.kb_ids is None else body.kb_ids, True, False, revise_id=id)


@router.post("/api/search/sessions/{id}/blocks/{n}/retry", operation_id="retryBlock")
def retry_block(id: UUID, n: str, request: Request, body: RetryInput | None = None):
    actor = identity.authenticated(request)
    edits = [q.model_dump(exclude_unset=True) for q in body.sub_questions] if body else []
    return history.retry(actor, id, n, edits, bool(body and body.show_close))
