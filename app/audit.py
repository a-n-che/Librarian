"""Transactional audit trail, pipeline errors, retention jobs and admin views."""
import csv
import hashlib
import io
import json
import re
import time
from datetime import UTC, date, datetime, time as midnight, timedelta
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app import db
from app.contracts import validator
from app.errors import AppError

router = APIRouter()
_key_pattern = re.compile(r"\blbk-[A-Za-z0-9_-]{8,}")
_secret_name = re.compile(r"password|secret|token|api[_-]?key|credential", re.I)
AUDIT_COLUMNS = ("id", "occurred_at", "actor_type", "actor_id", "actor_name", "action",
                 "object_type", "object_id", "address", "result", "context")
_error_columns = ("id, kb_id, document_id, file_path, stage, tool, error_code, "
                  "message, status, attempts, first_seen_at, last_seen_at")


def _masked(value):
    if isinstance(value, str):
        return _key_pattern.sub("lbk-…", value)
    return value


def record(conn, action, *, actor_type="SERVICE", actor_id=None, actor_name="librarian",
           object_type=None, object_id=None, address=None, result="SUCCESS", context=None,
           event_id=None, occurred_at=None):
    """Insert in the caller's transaction. Retries use the original event ID."""
    details = {k: _masked(v) for k, v in (context or {}).items()}
    if action == "settings_change" and _secret_name.search(str(details.get("key", ""))):
        details.update(old="••••", new="••••")
    uid = UUID(str(event_id)) if event_id is not None else db.uuid7()
    stamp = occurred_at or datetime.now(UTC)
    data = dict(id=str(uid), occurred_at=stamp.isoformat() if isinstance(stamp, datetime) else stamp,
                actor_type=actor_type, actor_id=str(actor_id) if actor_id is not None else None,
                actor_name=_masked(actor_name), action=action, object_type=object_type,
                object_id=str(object_id) if object_id is not None else None, address=address,
                result=result, context=details)
    validator("audit_event").validate(data)
    conn.execute(text("""
        INSERT INTO audit_log (id, occurred_at, actor_type, actor_id, actor_name, action,
                               object_type, object_id, address, result, context)
        VALUES (:id, :occurred_at, :actor_type, :actor_id, :actor_name, :action,
                :object_type, :object_id, :address, :result, CAST(:context AS jsonb))
        ON CONFLICT (id) DO NOTHING
    """), {**data, "context": json.dumps(details, ensure_ascii=False, allow_nan=False)})
    return uid


_upsert_error = text("""
        INSERT INTO pipeline_errors
          (id, kb_id, document_id, file_path, stage, tool, error_code, message,
           status, first_seen_at, last_seen_at)
        VALUES (:id, :kb_id, :document_id, :file_path, :stage, :tool, :code, :message,
                'NEW', now(), now())
        ON CONFLICT (kb_id, file_path, stage, error_code) DO UPDATE SET
          attempts=pipeline_errors.attempts + 1, last_seen_at=now(), message=excluded.message,
          tool=excluded.tool, document_id=coalesce(excluded.document_id,pipeline_errors.document_id),
          status=CASE WHEN pipeline_errors.status='IGNORED' THEN 'IGNORED' ELSE 'NEW' END,
          resolved_at=CASE WHEN pipeline_errors.status='IGNORED' THEN pipeline_errors.resolved_at END
        RETURNING id
    """)


def pipeline_error(conn, *, kb_id, file_path, stage, error_code, message, document_id=None, tool=None):
    """Deduplicate failures even when an incompressible path does not fit a B-tree entry."""
    args = dict(id=db.uuid7(), kb_id=kb_id, document_id=document_id, file_path=file_path,
                stage=stage, tool=tool, code=error_code, message=_masked(str(message)))
    try:
        with conn.begin_nested():
            return conn.execute(_upsert_error, args).scalar_one()
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) != "54000":
            raise
    # Real file paths are always relative to the KB. This prefix cannot collide
    # with a valid path, and the digest is stable across repeated scans.
    key = "/sha256-" + hashlib.sha256(file_path.encode("utf-8")).hexdigest()
    args.update(file_path=key, message=_masked(f"{message}\n{file_path}"))
    return conn.execute(_upsert_error, args).scalar_one()


_retention = {
    "CLEANUP_HISTORY": ("search_sessions", "last_run_at", "TRUE", 180, "security.history_retention_days"),
    "CLEANUP_AUDIT": ("audit_log", "occurred_at", "TRUE", 180, "security.audit_retention_days"),
    "CLEANUP_JOBS": ("jobs", "finished_at", "status IN ('SUCCEEDED','FAILED','CANCELLED')", 90, None),
    "CLEANUP_ERRORS": ("pipeline_errors", "resolved_at", "status IN ('IGNORED','RESOLVED')", 90, None),
    "CLEANUP_METRICS": ("metrics_counters", "day", "TRUE", 180, None),
}


def cleanup_batch(job_type, *, now=None, batch_size=1000):
    if not 1 <= batch_size <= 10_000:
        raise ValueError("batch_size must be in 1..10000")
    table, column, predicate, days, setting = _retention[job_type]
    with db.tx() as conn:
        if setting:
            stored = conn.execute(text("SELECT value FROM settings WHERE key=:key"), {"key": setting}).scalar()
            if stored is not None:
                days = int(stored)
        anchor = now or datetime.now(UTC)
        if days > (anchor.date() - date.min).days:
            # No timestamp produced by the application can be old enough.
            return 0
        cutoff = anchor - timedelta(days=days)
        if job_type == "CLEANUP_METRICS":
            cutoff = cutoff.date()
        conn.exec_driver_sql("SET LOCAL lock_timeout = '500ms'")
        if job_type == "CLEANUP_AUDIT":
            return conn.execute(text("SELECT prune_expired_audit(:cutoff,:count)"),
                                {"cutoff": cutoff, "count": batch_size}).scalar_one()
        # Identifiers and the status predicate come exclusively from _retention.
        return conn.execute(text(f"""
            WITH batch AS (
                SELECT ctid FROM {table} WHERE {predicate} AND {column} < :cutoff
                ORDER BY {column} LIMIT :count FOR UPDATE SKIP LOCKED
            )
            DELETE FROM {table} t USING batch WHERE t.ctid=batch.ctid
        """), {"cutoff": cutoff, "count": batch_size}).rowcount


def cleanup(job_type=None):
    count = 0
    for kind in ([job_type] if job_type else _retention):
        while True:
            n = cleanup_batch(kind)
            count += n
            if n < 1000:
                break
            time.sleep(0.05)
    return count


def _admin(request: Request):
    from app.identity import admin
    return admin(request)


def _period(first, last, zone):
    if first and last and first > last:
        raise AppError(422, "VALIDATION_ERROR", "Начальная дата позже конечной.")
    try:
        tz = UTC if zone == "UTC" else ZoneInfo(zone)
    except (ValueError, ZoneInfoNotFoundError):
        raise AppError(422, "VALIDATION_ERROR", "Часовой пояс не распознан.") from None
    bounds = {}
    if first:
        bounds["start"] = datetime.combine(first, midnight.min, tz)
    if last:
        bounds["end"] = datetime.combine(last, midnight.max, tz)
    return bounds


def _filters(actor_id: UUID | None = None, action: str | None = None,
             first: Annotated[date | None, Query(alias="from")] = None,
             last: Annotated[date | None, Query(alias="to")] = None, timezone: str = "UTC"):
    clauses, args = [], {}
    if actor_id is not None:
        clauses.append("actor_id = :actor_id")
        args["actor_id"] = actor_id
    if action is not None:
        clauses.append("action = :action")
        args["action"] = action
    args.update(_period(first, last, timezone))
    if "start" in args:
        clauses.append("occurred_at >= :start")
    if "end" in args:
        clauses.append("occurred_at <= :end")
    return " AND ".join(clauses) or "TRUE", args


def _page(conn, fields, table, where, args, order, limit, offset):
    # One PostgreSQL snapshot for the page and its count, including an empty last page.
    rows = conn.execute(text(f"""
        WITH matches AS NOT MATERIALIZED (SELECT {fields} FROM {table} WHERE {where}),
             page AS (SELECT * FROM matches ORDER BY {order} LIMIT :limit OFFSET :offset)
        SELECT count_rows.total, page.* FROM (SELECT count(*) AS total FROM matches) count_rows
        LEFT JOIN page ON true ORDER BY {order}
    """), {**args, "limit": limit, "offset": offset}).mappings().all()
    return {"items": [{k: v for k, v in row.items() if k != "total"} for row in rows if row["id"]],
            "total": rows[0]["total"]}


@router.get("/api/admin/audit", operation_id="adminAuditLog")
def audit_log(filters=Depends(_filters), p=Depends(_admin),
              limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0, le=db.MAX_OFFSET)):
    with db.tx() as conn:
        return _page(conn, ", ".join(AUDIT_COLUMNS), "audit_log", *filters,
                     "occurred_at DESC, id DESC", limit, offset)


def _csv_line(values):
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    def cell(v):
        if isinstance(v, dict):
            return json.dumps(v, ensure_ascii=False)
        if isinstance(v, datetime):
            return v.isoformat()
        # A spreadsheet should display user-controlled names only as text.
        if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + v
        return v
    writer.writerow([cell(v) for v in values])
    return buffer.getvalue()


def _export_rows(where, args, upper_bound):
    yield "\ufeff" + _csv_line(AUDIT_COLUMNS)
    seek = ""
    while True:
        with db.tx() as conn:
            rows = conn.execute(text(f"""
                SELECT {", ".join(AUDIT_COLUMNS)} FROM audit_log
                WHERE {where} AND occurred_at <= :upper {seek}
                ORDER BY occurred_at DESC, id DESC LIMIT 250
            """), {**args, "upper": upper_bound}).mappings().all()
        for row in rows:
            yield _csv_line(row.values())
        if len(rows) < 250:
            break
        seek = "AND (occurred_at, id) < (:stamp, :last_id)"
        args = {**args, "stamp": rows[-1]["occurred_at"], "last_id": rows[-1]["id"]}


def _actor(request, p):
    return dict(actor_type="USER", actor_id=p.user_id, actor_name=p.username,
                address=request.client.host if request.client else None)


@router.get("/api/admin/audit/export.csv", operation_id="adminAuditExport")
def export_csv(request: Request, filters=Depends(_filters), p=Depends(_admin)):
    with db.tx() as conn:
        upper = conn.execute(text("SELECT clock_timestamp()")).scalar_one()
        record(conn, "audit_export", **_actor(request, p))
    return StreamingResponse(_export_rows(*filters, upper), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": 'attachment; filename="audit.csv"',
                                      "Cache-Control": "no-store"})


@router.get("/api/admin/pipeline-errors", operation_id="adminPipelineErrors")
def errors(kb_id: UUID | None = None, stage: Literal["SCAN", "CONVERT", "INDEX"] | None = None,
           status: Literal["NEW", "QUEUED_RETRY", "RESOLVED", "IGNORED"] | None = None,
           tool: str | None = None, first: Annotated[date | None, Query(alias="from")] = None,
           last: Annotated[date | None, Query(alias="to")] = None, timezone: str = "UTC",
           limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0, le=db.MAX_OFFSET),
           p=Depends(_admin)):
    args = {k: v for k, v in {"kb_id": kb_id, "stage": stage, "status": status, "tool": tool}.items()
            if v is not None}
    clauses = [f"{k} = :{k}" for k in args]
    args.update(_period(first, last, timezone))
    if "start" in args:
        clauses.append("last_seen_at >= :start")
    if "end" in args:
        clauses.append("last_seen_at <= :end")
    where = " AND ".join(clauses) or "TRUE"
    with db.tx() as conn:
        return _page(conn, _error_columns, "pipeline_errors", where, args,
                     "last_seen_at DESC, id DESC", limit, offset)


class ErrorStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["IGNORED", "NEW"]


@router.post("/api/admin/pipeline-errors/{id}/status", operation_id="adminSetPipelineErrorStatus")
def set_error_status(id: UUID, body: ErrorStatus, request: Request, p=Depends(_admin)):
    with db.tx() as conn:
        current = conn.execute(text("SELECT status FROM pipeline_errors WHERE id=:id FOR UPDATE"),
                               {"id": id}).scalar()
        if current is None:
            raise AppError(404, "NOT_FOUND", "Ошибка конвейера не найдена.")
        if (current, body.status) not in {("NEW", "IGNORED"), ("IGNORED", "NEW")}:
            raise AppError(409, "CONFLICT", "Переход из текущего статуса невозможен.")
        row = conn.execute(text(f"""
            UPDATE pipeline_errors SET status=:status,
            resolved_at=CASE WHEN :status='IGNORED' THEN now() END WHERE id=:id
            RETURNING {_error_columns}
        """), {"id": id, "status": body.status}).mappings().one()
        action = "error_ignore" if body.status == "IGNORED" else "error_resolve"
        record(conn, action, object_type="error", object_id=id, **_actor(request, p))
        return dict(row)
