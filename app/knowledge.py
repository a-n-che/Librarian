"""Knowledge base management, access lists, source discovery and live progress."""

import hashlib
import json
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import StreamingResponse
from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy.exc import DBAPIError

from app import db
from app.audit import record
from app.config import settings
from app.contracts import schema
from app.errors import AppError
from app.identity import admin, principal
from app.knowledge_files import entry_point, resolve_source_root, source_files
from app.knowledge_pipeline import (
    COUNT_DEFAULTS, apply_result, cancel_jobs, enqueue_cleanup, lock_base, mark_running,
    pipeline_busy, reindex_for_settings, snapshot, sql, start_run,
)

router = APIRouter()
KB_OPTIONS = ("pipeline.chunking.strategy", "pipeline.chunking.target_size", "pipeline.chunking.overlap",
              "channels.vector.enabled", "channels.fulltext.enabled", "channels.summary.enabled")
DocStatus = Literal["NEW", "QUEUED", "CONVERTING", "CONVERTED", "INDEXING", "INDEXED", "ERROR", "SKIPPED", "MISSING"]
KbText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, pattern=r"^[^\x00]+$")]


class CreateKb(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: KbText
    description: KbText
    source_kind: Literal["SUBFOLDER", "FULL_PATH"]
    source_path: str = Field(min_length=1, pattern=r"^[^\x00]+$")
    is_public: bool
    indexing_settings: dict = Field(default_factory=dict)
    permitted_user_ids: list[UUID] = Field(default_factory=list)
    start_immediately: bool = True


class PatchKb(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: KbText | None = None
    description: KbText | None = None
    is_public: bool | None = None
    indexing_settings: dict | None = None
    permitted_user_ids: list[UUID] | None = None


def _invalid(message):
    return AppError(422, "VALIDATION_ERROR", message)


def _conflict(message):
    return AppError(409, "CONFLICT", message)


@contextmanager
def _write_kb_metadata():
    try:
        yield
    except DBAPIError as exc:
        state = getattr(exc.orig, "sqlstate", None)
        if state == "54000":
            raise _invalid("Имя не помещается в уникальный индекс PostgreSQL. Сократите имя базы знаний.") from exc
        if state == "23505" and exc.orig.diag.constraint_name == "knowledge_bases_name_key":
            raise _conflict("Имя базы знаний уже занято") from exc
        raise


def _index_options(global_settings, supplied, existing=None):
    values = {key: global_settings[key] for key in KB_OPTIONS}
    values["channels.summary.enabled"] = bool(global_settings["channels.summary.enabled"] and
                                             global_settings["channels.summary.default_for_new_kbs"])
    values.update(existing or {})
    if set(supplied) - set(KB_OPTIONS):
        raise _invalid("Неизвестная настройка индексации базы знаний")
    values.update(supplied)
    for key in KB_OPTIONS:
        rule = schema("settings")["properties"][key]
        if not Draft202012Validator(rule).is_valid(values[key]):
            raise _invalid(f"Недопустимое значение {key}")
    if values["pipeline.chunking.overlap"] >= values["pipeline.chunking.target_size"]:
        raise _invalid("Перекрытие должно быть меньше целевого размера чанка")
    if values["channels.summary.enabled"] and not values["channels.vector.enabled"]:
        raise _invalid("Суммаризированному индексу нужен векторный канал")
    return values


def _actor_event(conn, p, request, action, obj, kind="kb", context=None):
    record(conn, action, actor_type="USER", actor_id=p.user_id, actor_name=p.username,
           object_id=str(obj), object_type=kind, context=context,
           address=request.client.host if request.client else None)


def _permissions(conn, p, request, kb_id, wanted):
    old = set(sql(conn, "SELECT user_id FROM kb_permissions WHERE kb_id=:id", id=kb_id).scalars())
    new = set(wanted)
    if new - old:
        users = set(sql(conn, "SELECT id FROM users WHERE id=ANY(CAST(:ids AS uuid[])) FOR KEY SHARE",
                        ids=list(new - old)).scalars())
        if users != new - old:
            raise _invalid("Один из указанных пользователей не существует")
    for user_id in sorted(old - new, key=str):
        sql(conn, "DELETE FROM kb_permissions WHERE kb_id=:kb AND user_id=:u", kb=kb_id, u=user_id)
        _actor_event(conn, p, request, "permission_revoke", kb_id, context={"reason": str(user_id)})
    for user_id in sorted(new - old, key=str):
        sql(conn, """INSERT INTO kb_permissions(id,kb_id,user_id,granted_by,granted_at)
            VALUES (:id,:kb,:u,:actor,now()) ON CONFLICT (user_id,kb_id) DO NOTHING""",
            id=db.uuid7(), kb=kb_id, u=user_id, actor=p.user_id)
        _actor_event(conn, p, request, "permission_grant", kb_id, context={"reason": str(user_id)})


def _occupied(conn):
    sources = sql(conn, "SELECT source_kind,source_path FROM knowledge_bases").mappings()
    paths = set()
    for kb in sources:
        path = Path(kb["source_path"])
        if kb["source_kind"] == "SUBFOLDER":
            path = entry_point() / path
        try:
            paths.add(path.resolve())
        except (OSError, RuntimeError):
            # One broken share or symlink loop cannot stop creation on other sources.
            paths.add(path.absolute())
    return paths


def free_folders(conn):
    try:
        entry = entry_point().resolve(strict=True)
        occupied = _occupied(conn)
        folders = []
        for folder in sorted(entry.iterdir(), key=lambda p: p.name.casefold()):
            try:
                root = resolve_source_root("SUBFOLDER", folder.name)
                if root not in occupied:
                    # Count observable files; diagnostics for inaccessible entries belong to the scan.
                    files = source_files(root, file_error=lambda path, exc: None, directory_error=None)
                    folders.append({"name": folder.name, "file_count": sum(1 for _ in files)})
            except (OSError, ValueError):
                continue
        return folders
    except (OSError, RuntimeError) as exc:
        raise AppError(503, "ENTRY_UNAVAILABLE", "Точка входа недоступна") from exc


_ADMIN_SELECT = """
    SELECT k.*, d.documents, d.indexed, d.skipped, d.errors, d.size_bytes,
        (SELECT count(*) FROM chunks WHERE kb_id=k.id) AS chunks,
        ARRAY(SELECT user_id FROM kb_permissions WHERE kb_id=k.id ORDER BY user_id) AS permitted_user_ids,
        (SELECT jsonb_build_object('action',action,'actor_name',actor_name,'occurred_at',occurred_at)
            FROM audit_log WHERE object_type='kb' AND object_id=CAST(k.id AS text)
            AND action IN ('kb_publish','kb_unpublish') ORDER BY occurred_at DESC,id DESC LIMIT 1) AS last_public_change,
        s.finished_at, s.started_at, s.progress
    FROM knowledge_bases k
    CROSS JOIN LATERAL (
        SELECT count(*) AS documents, count(*) FILTER(WHERE status='INDEXED') AS indexed,
        count(*) FILTER(WHERE status='SKIPPED') AS skipped, count(*) FILTER(WHERE status='ERROR') AS errors,
        COALESCE(sum(archive_size),0)::bigint AS size_bytes FROM documents WHERE kb_id=k.id) d
    LEFT JOIN LATERAL (
        SELECT s0.started_at,s0.progress,(SELECT max(j.finished_at) FROM jobs j
            WHERE j.kb_id=k.id AND j.payload->>'run'=s0.run) AS finished_at
        FROM (SELECT scan.started_at,scan.progress,scan.payload->>'run' AS run FROM jobs scan
            WHERE scan.kb_id=k.id AND scan.type='SCAN_KB' AND scan.status IN ('FAILED','SUCCEEDED')
            AND NOT EXISTS (SELECT FROM jobs active WHERE active.kb_id=k.id
                AND active.status IN ('RUNNING','QUEUED') AND active.payload->>'run'=scan.payload->>'run')
            ORDER BY scan.finished_at DESC LIMIT 1) s0) s ON true
"""


def _card(row):
    result = dict(row)
    result["statistics"] = {key: result.pop(key) for key in ("documents", "chunks", "indexed", "skipped", "errors", "size_bytes")}
    end, start, progress = result.pop("finished_at"), result.pop("started_at"), result.pop("progress")
    result["last_run"] = ({"finished_at": end, **COUNT_DEFAULTS, **(progress or {}),
                           "duration_ms": max(0, int((end - start).total_seconds() * 1000)) if start else 0}
                          if end else None)
    return result


def _get_card(conn, kb_id):
    row = sql(conn, _ADMIN_SELECT + " WHERE k.id=:id", id=kb_id).mappings().first()
    if row is None:
        raise AppError(404, "NOT_FOUND", "База знаний не найдена")
    return _card(row)


def _etag(card):
    fields = [card[key] for key in ("id", "name", "description", "is_public", "indexing_settings", "permitted_user_ids")]
    data = json.dumps(fields, sort_keys=True, default=str, ensure_ascii=False).encode()
    return '"' + hashlib.sha256(data).hexdigest() + '"'


@router.get("/api/kbs", operation_id="listKbs")
def list_kbs(request: Request):
    p = principal(request)
    with db.tx() as conn:
        visible = p.visible_kb_ids(conn)
        return sql(conn, """SELECT k.id,k.name,k.description,k.status,k.is_public,k.updated_at,
                (SELECT count(*) FROM documents WHERE kb_id=k.id) AS document_count
                FROM knowledge_bases k WHERE k.id=ANY(CAST(:ids AS uuid[]))
                ORDER BY lower(k.name),k.id""", ids=visible).mappings().all()


@router.get("/api/admin/kbs", operation_id="adminListKbs")
def admin_list(request: Request):
    admin(request)
    with db.tx() as conn:
        return [_card(row) for row in sql(conn, _ADMIN_SELECT + " ORDER BY lower(k.name),k.id").mappings()]


@router.get("/api/admin/entry/folders", operation_id="adminEntryFolders")
def folders(request: Request):
    admin(request)
    with db.tx() as conn:
        return {"entry_path": str(entry_point()), "folders": free_folders(conn)}


@router.post("/api/admin/kbs", operation_id="adminCreateKb")
def create(body: CreateKb, request: Request, response: Response):
    p = admin(request)
    try:
        root = resolve_source_root(body.source_kind, body.source_path)
    except (ValueError, RuntimeError, OSError) as exc:
        raise _invalid("Источник должен быть доступным для чтения каталогом в смонтированной точке входа или дополнительном томе") from exc
    with db.tx() as conn:
        # The schema does not have a canonical path column. Serialize competing bindings, including path aliases.
        sql(conn, "SELECT pg_advisory_xact_lock(hashtextextended(:path, 90210))", path=str(root))
        if root in _occupied(conn):
            raise _conflict("Эта папка уже назначена базе знаний")
        kb_id = db.uuid7()
        opts = _index_options(settings(conn), body.indexing_settings)
        with _write_kb_metadata():
            sql(conn, """INSERT INTO knowledge_bases
                (id,name,description,source_kind,source_path,status,is_public,indexing_settings,created_by,created_at,updated_at)
                VALUES (:id,:name,:description,:kind,:path,:status,:public,CAST(:opts AS jsonb),:actor,now(),now())""",
                id=kb_id, name=body.name, description=body.description, kind=body.source_kind,
                path=str(root) if body.source_kind == "FULL_PATH" else body.source_path,
                status="IN_QUEUE" if body.start_immediately else "READY", public=body.is_public,
                opts=json.dumps(opts), actor=p.user_id)
        _actor_event(conn, p, request, "kb_create", kb_id)
        if body.is_public:
            _actor_event(conn, p, request, "kb_publish", kb_id)
        _permissions(conn, p, request, kb_id, body.permitted_user_ids)
        if body.start_immediately:
            start_run(conn, lock_base(conn, kb_id), "SCAN_KB")
        card = _get_card(conn, kb_id)
        response.headers["ETag"] = _etag(card)
        return card


@router.get("/api/admin/kbs/{id}", operation_id="adminGetKb")
def get_kb(id: UUID, request: Request, response: Response):
    admin(request)
    with db.tx() as conn:
        card = _get_card(conn, id)
        response.headers["ETag"] = _etag(card)
        return card


@router.patch("/api/admin/kbs/{id}", operation_id="adminPatchKb")
def patch_kb(id: UUID, body: PatchKb, request: Request, response: Response):
    p = admin(request)
    attrs = body.model_dump(exclude_unset=True)
    if any(value is None for value in attrs.values()):
        raise _invalid("Поля базы знаний не могут быть пустыми")
    with db.tx() as conn:
        existing = lock_base(conn, id)
        expected = request.headers.get("If-Match")
        if expected and expected != "*" and _etag(_get_card(conn, id)) != expected:
            raise _conflict("Настройки базы изменились. Обновите карточку.")
        options = _index_options(settings(conn), attrs["indexing_settings"], existing["indexing_settings"]) if "indexing_settings" in attrs else existing["indexing_settings"]
        public = attrs.get("is_public", existing["is_public"])
        with _write_kb_metadata():
            sql(conn, """UPDATE knowledge_bases SET name=:name,description=:description,is_public=:public,
                indexing_settings=CAST(:options AS jsonb),updated_at=now() WHERE id=:id""",
                id=id, name=attrs.get("name", existing["name"]), description=attrs.get("description", existing["description"]),
                public=public, options=json.dumps(options))
        if "permitted_user_ids" in attrs:
            _permissions(conn, p, request, id, attrs["permitted_user_ids"])
        if public != existing["is_public"]:
            _actor_event(conn, p, request, "kb_publish" if public else "kb_unpublish", id)
        _actor_event(conn, p, request, "kb_update", id)
        card = _get_card(conn, id)
        response.headers["ETag"] = _etag(card)
        return card


@router.delete("/api/admin/kbs/{id}", operation_id="adminDeleteKb")
def delete(id: UUID, request: Request):
    p = admin(request)
    with db.tx() as conn:
        lock_base(conn, id)
        cancel_jobs(conn, id)
        enqueue_cleanup(conn, id)
        sql(conn, "DELETE FROM knowledge_bases WHERE id=:id", id=id)
        _actor_event(conn, p, request, "kb_delete", id)
    return Response(status_code=200)


def _start(request, id, kind, action):
    p = admin(request)
    with db.tx() as conn:
        kb = lock_base(conn, id)
        if pipeline_busy(conn, id):
            raise _conflict("Для этой базы уже выполняется задание")
        job = start_run(conn, kb, kind)
        _actor_event(conn, p, request, action, id, context={"job_id": str(job)})
    return Response(status_code=200)


@router.post("/api/admin/kbs/{id}/rescan", operation_id="adminRescanKb")
def rescan(id: UUID, request: Request):
    return _start(request, id, "SCAN_KB", "kb_rescan")


@router.post("/api/admin/kbs/{id}/reindex", operation_id="adminReindexKb")
def reindex(id: UUID, request: Request):
    return _start(request, id, "REINDEX_KB", "kb_reindex")


@router.get("/api/admin/kbs/{id}/documents", operation_id="adminListKbDocuments")
def documents(id: UUID, request: Request, status: DocStatus | None = None, has_errors: bool = False,
              q: str = Query("", pattern=r"^[^\x00]*$"),
              limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0, le=db.MAX_OFFSET)):
    admin(request)
    with db.tx() as conn:
        if not sql(conn, "SELECT id FROM knowledge_bases WHERE id=:id", id=id).scalar():
            raise AppError(404, "NOT_FOUND", "База знаний не найдена")
        where = " WHERE kb_id=:kb" + (" AND status=:status" if status is not None else "")
        if q:
            # PostgreSQL's C collation folds ASCII only. Use the Unicode root
            # collation for both operands, independently of the database locale.
            where += ' AND strpos(lower(file_name COLLATE "und-x-icu"), lower(CAST(:q AS text) COLLATE "und-x-icu"))>0'
        open_error = """id IN (SELECT document_id FROM pipeline_errors WHERE kb_id=:kb
                            AND document_id IS NOT NULL AND status IN ('NEW','IGNORED'))"""
        if has_errors:
            where += """ AND (status='ERROR' OR id IN (SELECT document_id FROM pipeline_errors
                        WHERE kb_id=:kb AND document_id IS NOT NULL AND status <> 'RESOLVED'))"""
        rows = sql(conn, """SELECT id,file_name,source_path,format,size_bytes,pages,status,error_note,
            archive_size,converted_at,indexed_at, """ + open_error + " AS can_reprocess FROM documents" + where +
            " ORDER BY source_path,id LIMIT :n OFFSET :off", kb=id, status=status, q=q, n=limit, off=offset).mappings().all()
        total = sql(conn, "SELECT count(*) FROM documents" + where, kb=id, status=status, q=q).scalar_one()
        errors = sql(conn, """SELECT id,kb_id,document_id,file_path,stage,tool,error_code,message,status,attempts,
            first_seen_at,last_seen_at FROM pipeline_errors WHERE kb_id=:kb ORDER BY last_seen_at DESC,id
            LIMIT :n OFFSET :off""", kb=id, n=limit, off=offset).mappings().all()
        return {"documents": rows, "total": total, "errors": errors}


@router.post("/api/admin/documents/{id}/reprocess", operation_id="adminReprocessDocument")
def reprocess(id: UUID, request: Request):
    from app.jobs import enqueue
    p = admin(request)
    with db.tx() as conn:
        kb_id = sql(conn, "SELECT kb_id FROM documents WHERE id=:id", id=id).scalar()
        if kb_id is None:
            raise AppError(404, "NOT_FOUND", "Документ не найден")
        kb = lock_base(conn, kb_id)
        doc = sql(conn, "SELECT * FROM documents WHERE id=:id FOR UPDATE", id=id).mappings().first()
        if not doc:
            raise AppError(404, "NOT_FOUND", "Документ не найден")
        if pipeline_busy(conn, kb_id):
            raise _conflict("Для этой базы уже выполняется задание")
        error_id = sql(conn, """SELECT id FROM pipeline_errors WHERE document_id=:id AND status IN ('NEW','IGNORED')
            ORDER BY last_seen_at DESC,id LIMIT 1 FOR UPDATE""", id=id).scalar()
        if not error_id:
            raise _conflict("У документа нет ошибки для переобработки")
        run = str(db.uuid7())
        payload = {"kb_source": kb["source_path"], "source_path": doc["source_path"], "checksum": doc["checksum"],
                   "run": run, "settings_snapshot": snapshot(conn, kb)}
        job_id = enqueue(conn, "REPROCESS_FILE", f"reprocess:err:{error_id}:{run}", kb_id=kb_id, document_id=id, payload=payload)
        sql(conn, """UPDATE pipeline_errors SET status='QUEUED_RETRY',resolved_at=NULL
            WHERE document_id=:id AND status IN ('NEW','IGNORED')""", id=id)
        sql(conn, "UPDATE documents SET status='QUEUED',updated_at=now() WHERE id=:id", id=id)
        sql(conn, "UPDATE knowledge_bases SET status='IN_QUEUE',updated_at=now() WHERE id=:id", id=kb_id)
        _actor_event(conn, p, request, "reprocess_file", id, kind="document", context={"job_id": str(job_id)})
    return Response(status_code=200)


@router.get("/api/admin/kbs/{id}/events", operation_id="kbEvents")
def kb_events(id: UUID, request: Request):
    from app.jobs_protocol import STREAM_ID, read_events
    from redis.exceptions import RedisError
    admin(request)
    with db.tx() as conn:
        if not sql(conn, "SELECT id FROM knowledge_bases WHERE id=:id", id=id).scalar():
            raise AppError(404, "NOT_FOUND", "База знаний не найдена")
        # A new connection starts at this run. Reconnection resumes at exactly the client's cursor.
        start = sql(conn, """SELECT created_at FROM jobs WHERE kb_id=:kb
            AND type IN ('SCAN_KB','REPROCESS_FILE','REINDEX_KB') ORDER BY created_at DESC,id DESC LIMIT 1""", kb=id).scalar()
    cursor = request.headers.get("Last-Event-ID") or (f"{max(0, int(start.timestamp()*1000)-1)}-0" if start else "0-0")
    if not STREAM_ID.fullmatch(cursor):
        raise _invalid("Некорректный идентификатор SSE")

    def stream():
        last = cursor
        checked = time.monotonic()
        while True:
            try:
                events = read_events(id, last, block_ms=15000)
            except RedisError:
                # The cursor advances only on actual data. EventSource can resume after the broker restarts.
                yield ": broker unavailable\n\n"
                time.sleep(1)
                events = []
            if events or time.monotonic() - checked >= 10:
                try:
                    admin(request)
                except AppError:
                    return
                checked = time.monotonic()
            if not events:
                yield ": heartbeat\n\n"
            for last, event in events:
                payload = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
                yield f"id: {last}\nevent: {event['event']}\ndata: {payload}\n\n"
                if event["event"] == "kb.done":
                    return

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
