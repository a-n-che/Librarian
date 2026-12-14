"""Transactionally reconcile worker reports with knowledge bases and documents."""

import hashlib
import json
import re
from contextlib import nullcontext
from pathlib import PurePosixPath

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app import db
from app.audit import pipeline_error
from app.config import settings
from app.errors import AppError
from app.knowledge_files import _parts


PIPELINE = ("SCAN_KB", "CONVERT_FILE", "REPROCESS_FILE", "INDEX_KB", "REINDEX_KB")
COUNT_DEFAULTS = {"added": 0, "changed": 0, "removed": 0, "errors": 0, "skipped": 0}
TERMINAL = {"READY", "READY_WITH_ERRORS", "ERROR"}
EMBEDDING_SPACE_KEYS = {"models.embedding.model", "models.embedding.mode",
                        "models.embedding.source", "models.embedding.url"}
REINDEX_KEYS = EMBEDDING_SPACE_KEYS | {"channels.fulltext.analyzers", "channels.summary.heading_depth",
                                      "channels.summary.length_sentences"}
START_STATES = {
    "SCAN_KB": {"IN_QUEUE", "SCANNING"},
    "CONVERT_FILE": {"SCANNING", "CONVERTING"},
    "REPROCESS_FILE": {"IN_QUEUE", "CONVERTING"},
    # A scan may find published documents whose earlier indexing was interrupted.
    "INDEX_KB": {"SCANNING", "CONVERTING", "INDEXING"},
    "REINDEX_KB": {"IN_QUEUE", "INDEXING"},
}


def sql(conn, statement, **params):
    return conn.execute(text(statement), params)


def lock_base(conn, kb_id):
    row = sql(conn, "SELECT * FROM knowledge_bases WHERE id=:id FOR UPDATE", id=kb_id).mappings().first()
    if row is None:
        raise AppError(404, "NOT_FOUND", "База знаний не найдена")
    return row


def pipeline_busy(conn, kb_id, *, include_deferred=True):
    return sql(conn, """SELECT EXISTS (SELECT FROM jobs WHERE kb_id=:kb AND
        type IN ('SCAN_KB','CONVERT_FILE','REPROCESS_FILE','INDEX_KB','REINDEX_KB')
        AND status IN ('QUEUED','RUNNING')
        AND (:include OR NOT payload @> '{"deferred": true}'))""",
               kb=kb_id, include=include_deferred).scalar_one()


def snapshot(conn, kb):
    options = settings(conn)
    selected = {k: v for k, v in options.items() if k.startswith(("pipeline.", "channels."))}
    selected.update(kb["indexing_settings"])
    for channel in ("vector", "fulltext", "summary"):
        key = f"channels.{channel}.enabled"
        selected[key] = bool(selected.get(key) and options.get(key))
    return selected


def _enqueue(conn, kind, key, kb_id=None, document_id=None, **payload):
    from app.jobs import enqueue
    return enqueue(conn, kind, key, kb_id=kb_id, document_id=document_id, payload=payload)


def start_run(conn, kb, kind, *, reason="change_settings", deferred=False):
    run = str(db.uuid7())
    payload = dict(settings_snapshot=snapshot(conn, kb), run=run, kb_source=kb["source_path"])
    if kind == "SCAN_KB":
        key = f"scan:kb:{kb['id']}:run:{run}"
    else:
        key = f"reindex:kb:{kb['id']}:{reason}:{run}"
    if deferred:
        payload["deferred"] = True
    else:
        sql(conn, "UPDATE knowledge_bases SET status='IN_QUEUE', updated_at=now() WHERE id=:id", id=kb["id"])
    return _enqueue(conn, kind, key, kb["id"], **payload)


def enqueue_cleanup(conn, kb_id, documents=None):
    payload = {"orphan_kb": str(kb_id)}
    key = f"cleanup:idx:{kb_id}"
    if documents is not None:
        if not documents:
            return
        payload["orphan_documents"] = documents
        digest = hashlib.sha256(",".join(sorted(d["id"] for d in documents)).encode()).hexdigest()
        key += ":" + digest
    _enqueue(conn, "CLEANUP_INDEX_ORPHANS", key, **payload)


def cancel_jobs(conn, kb_id, doc_id=None):
    # Keep terminal history, detach references to rows about to be deleted.
    where = "kb_id=:kb" if doc_id is None else "kb_id=:kb AND document_id=:doc"
    clear_kb = "kb_id=NULL," if doc_id is None else ""
    sql(conn, f"""UPDATE jobs SET {clear_kb} document_id=NULL,
        finished_at=CASE WHEN status IN ('QUEUED','RUNNING') THEN now() ELSE finished_at END,
        status=CASE WHEN status IN ('QUEUED','RUNNING') THEN 'CANCELLED' ELSE status END
        WHERE {where}""", kb=kb_id, doc=doc_id)


def reindex_for_settings(conn, changed_keys):
    keys = set(changed_keys) & REINDEX_KEYS
    if not keys:
        return 0
    reason = "model_change" if keys & EMBEDDING_SPACE_KEYS else "change_settings"
    count = 0
    for kb in sql(conn, "SELECT * FROM knowledge_bases ORDER BY id FOR UPDATE").mappings().all():
        queued = sql(conn, """SELECT id FROM jobs WHERE kb_id=:kb AND type='REINDEX_KB'
            AND status='QUEUED' AND payload @> '{"deferred": true}' FOR UPDATE""", kb=kb["id"]).scalar()
        if queued:
            sql(conn, """UPDATE jobs SET payload=jsonb_set(payload,'{settings_snapshot}',CAST(:s AS jsonb))
                WHERE id=:id""", id=queued, s=json.dumps(snapshot(conn, kb)))
        else:
            start_run(conn, kb, "REINDEX_KB", reason=reason, deferred=pipeline_busy(conn, kb["id"]))
        count += 1
    return count


def mark_running(conn, job):
    stage = {"SCAN_KB": "SCANNING", "CONVERT_FILE": "CONVERTING", "REPROCESS_FILE": "CONVERTING",
             "INDEX_KB": "INDEXING", "REINDEX_KB": "INDEXING"}.get(job["type"])
    if not stage or not job["kb_id"]:
        return
    current = lock_base(conn, job["kb_id"])["status"]
    permitted = START_STATES[job["type"]]
    if job["type"] == "REINDEX_KB" and job["payload"].get("deferred"):
        permitted = permitted | TERMINAL
    if current not in permitted:
        raise ValueError(f"Invalid knowledge-base transition {current} -> {stage}")
    sql(conn, "UPDATE knowledge_bases SET status=:stage, updated_at=now() WHERE id=:kb",
        stage=stage, kb=job["kb_id"])
    if job.get("document_id") and stage == "CONVERTING":
        sql(conn, "UPDATE documents SET status='CONVERTING', updated_at=now() WHERE id=:doc", doc=job["document_id"])


def _file_event(doc, status):
    return {"event": "kb.file", "document_id": str(doc["id"]), "file_name": doc["file_name"], "file_status": status}


def _counts_event(counts):
    return {"event": "kb.progress", "counters": counts.copy()}


def _scan_row(conn, job):
    run = job["payload"]["run"]
    return sql(conn, """SELECT id,progress FROM jobs WHERE kb_id=:kb AND type='SCAN_KB'
        AND payload->>'run'=:run""", kb=job["kb_id"], run=run).mappings().first()


def _set_counts(conn, job_id, counts):
    sql(conn, "UPDATE jobs SET progress=CAST(:progress AS jsonb) WHERE id=:id",
        id=job_id, progress=json.dumps(counts))


def _index_after_conversion(conn, job):
    kb_id = job["kb_id"]
    run = job["payload"]["run"]
    active = sql(conn, """SELECT EXISTS (SELECT FROM jobs WHERE kb_id=:kb AND
        type IN ('CONVERT_FILE','REPROCESS_FILE') AND status IN ('RUNNING','QUEUED') AND payload->>'run'=:run)""",
                 kb=kb_id, run=run).scalar_one()
    if not active:
        _enqueue(conn, "INDEX_KB", f"index:kb:{kb_id}:run:{run}", kb_id,
                 settings_snapshot=job["payload"]["settings_snapshot"], run=run)


def _insert_document(conn, kb_id, doc, savepoint_threshold):
    # Usual short paths fit the B-tree inline. Let PostgreSQL try longer values,
    # including compressible ones, without risking the entire inventory transaction.
    long_path = len(doc["source_path"].encode("utf-8")) >= savepoint_threshold
    try:
        with conn.begin_nested() if long_path else nullcontext():
            sql(conn, """INSERT INTO documents
                (id,kb_id,source_path,file_name,format,checksum,size_bytes,status,created_at,updated_at)
                VALUES (:id,:kb,:source_path,:file_name,:format,:checksum,:size_bytes,'QUEUED',now(),now())""",
                kb=kb_id, **doc)
    except DBAPIError as exc:
        if long_path and getattr(exc.orig, "sqlstate", None) == "54000":
            return False
        raise
    return True


def _apply_scan(conn, job, result):
    from app.jobs import reactivate_conversion
    kb_id = job["kb_id"]
    previous = {d["source_path"]: d for d in sql(conn,
        "SELECT id,file_name,source_path,checksum FROM documents WHERE kb_id=:kb", kb=kb_id).mappings()}
    counts = COUNT_DEFAULTS.copy()
    events = []
    # Missing keys are protocol failures. Treating an incomplete report as an empty tree loses data.
    files = result["files"]
    if not isinstance(files, list):
        raise ValueError("Invalid scan inventory")
    failures = result.get("read_errors", [])
    if not isinstance(failures, list):
        raise ValueError("Invalid scan failure report")
    issues = []
    # B-tree limits a tuple to ~1/3 page. Half of that leaves ample room for its UUID and headers.
    savepoint_threshold = int(sql(conn, "SHOW block_size").scalar_one()) // 6
    seen = set()
    for file in files:
        path = file["source_path"]
        _parts(path)
        if (path in seen or file["file_name"] != PurePosixPath(path).name
                or not re.fullmatch(r"[a-f0-9]{64}", file["checksum"])
                or not isinstance(file["format"], str) or not file["format"]
                or type(file["size_bytes"]) is not int or file["size_bytes"] < 0):
            raise ValueError("Invalid file in scan inventory")
        seen.add(path)
        old = previous.pop(path, None)
        if old and old["checksum"] == file["checksum"]:
            continue
        doc = {key: file[key] for key in ("source_path", "file_name", "format", "checksum", "size_bytes")}
        doc["id"] = old["id"] if old else db.uuid7()
        if old:
            sql(conn, """UPDATE documents SET checksum=:checksum,size_bytes=:size_bytes,format=:format,
                status='QUEUED', error_note=NULL, updated_at=now() WHERE id=:id""", **doc)
        elif not _insert_document(conn, kb_id, doc, savepoint_threshold):
            issues.append((path, "Путь не помещается в индекс PostgreSQL. Сократите путь файла."))
            continue
        change = "changed" if old else "added"
        counts[change] += 1
        events.append(_file_event(doc, change))
        key = f"convert:doc:{doc['id']}:{doc['checksum']}"
        payload = {**job["payload"], "source_path": doc["source_path"], "checksum": doc["checksum"]}
        reactivated = old and reactivate_conversion(conn, key, kb_id=kb_id, document_id=doc["id"], payload=payload)
        if not reactivated:
            _enqueue(conn, "CONVERT_FILE", key, kb_id, doc["id"], **payload)
    for failure in failures:
        path = failure["source_path"]
        # The failure's filename is display data only. Never pass it to storage operations.
        if not isinstance(path, str) or not path or path in seen:
            raise ValueError("Invalid or duplicate failed file in scan inventory")
        seen.add(path)
        issues.append((path, failure["message"]))
    error_ids = []
    for path, message in issues:
        old = previous.pop(path, None)
        error_ids.append(pipeline_error(conn, kb_id=kb_id, document_id=old["id"] if old else None,
                                        file_path=path, stage="SCAN", error_code="FAILED", tool="scan",
                                        message=message))
        counts["errors"] += 1
        if old:
            events.append(_file_event(old, "error"))
    sql(conn, """UPDATE pipeline_errors SET status='RESOLVED',resolved_at=now()
        WHERE kb_id=:kb AND stage='SCAN' AND file_path<>'.' AND status IN ('NEW','QUEUED_RETRY')
        AND NOT (id=ANY(CAST(:ids AS uuid[])))""", kb=kb_id, ids=error_ids)
    orphans = []
    for doc in previous.values():
        cancel_jobs(conn, kb_id, doc["id"])
        sql(conn, "DELETE FROM documents WHERE id=:doc", doc=doc["id"])
        orphans.append({"id": str(doc["id"]), "source_path": doc["source_path"], "checksum": doc["checksum"]})
        counts["removed"] += 1
        events.append(_file_event(doc, "removed"))
    enqueue_cleanup(conn, kb_id, orphans)
    _set_counts(conn, job["id"], counts)
    if not counts["added"] and not counts["changed"]:
        needs_index = sql(conn, """SELECT EXISTS(SELECT FROM documents WHERE kb_id=:kb AND
            (status IN ('CONVERTED','INDEXING') OR (status='ERROR' AND EXISTS
            (SELECT FROM pipeline_errors WHERE document_id=documents.id AND stage='INDEX'
                AND status IN ('NEW','QUEUED_RETRY')))))""", kb=kb_id).scalar_one()
        if not needs_index:
            _set_ready(conn, kb_id, counts)
            return events + [_counts_event(counts)] + _finish(conn, job, counts)
    _index_after_conversion(conn, job)
    return events + [_counts_event(counts)]


def _record_issue(conn, job, stage, error):
    code = error.get("code", "FAILED")
    code = code if code in {"UNSUPPORTED", "PROTECTED", "CORRUPTED", "TIMEOUT", "FAILED"} else "FAILED"
    return pipeline_error(conn, kb_id=job["kb_id"], document_id=job.get("document_id"),
                          file_path=job["payload"].get("source_path", "."), stage=stage, error_code=code,
                          message=str(error.get("message") or code), tool=error.get("tool"))


def _apply_file(conn, job, result, error):
    doc_id = job["document_id"]
    doc = sql(conn, "SELECT * FROM documents WHERE id=:id FOR UPDATE", id=doc_id).mappings().first()
    if not doc or doc["checksum"] != job["payload"]["checksum"]:
        return []
    scan = _scan_row(conn, job)
    counts = {**COUNT_DEFAULTS, **((scan or {}).get("progress") or {})}
    if error:
        skipped = error.get("code") in {"UNSUPPORTED", "PROTECTED", "CORRUPTED"}
        doc_status, file_status = ("SKIPPED", "skipped") if skipped else ("ERROR", "error")
        sql(conn, "UPDATE documents SET status=:s,error_note=:msg,updated_at=now() WHERE id=:id",
            s=doc_status, msg=error.get("message", "Ошибка обработки"), id=doc_id)
        _record_issue(conn, job, "CONVERT", error)
        sql(conn, """UPDATE pipeline_errors SET status='NEW',resolved_at=NULL
            WHERE document_id=:doc AND status='QUEUED_RETRY'""", doc=doc_id)
        counts["errors"] += 1
        counts["skipped"] += int(skipped)
    else:
        file_status = "converted"
        checksum = result.get("checksum", doc["checksum"])
        size = result.get("size_bytes", doc["size_bytes"])
        if (not re.fullmatch(r"[0-9a-f]{64}", checksum) or type(size) is not int or size < 0
                or (job["type"] == "CONVERT_FILE" and checksum != doc["checksum"])):
            raise ValueError("Conversion reported an unexpected file revision")
        sql(conn, """UPDATE documents SET status='CONVERTED', archive_name=:name,archive_size=:size,
            checksum=:digest,size_bytes=:source_size,pages=:pages,converted_at=now(),updated_at=now(),
            error_note=NULL WHERE id=:id""", name=result["archive_name"], size=result["archive_size"],
            digest=checksum, source_size=size, pages=result.get("pages"), id=doc_id)
        sql(conn, """UPDATE pipeline_errors SET status='RESOLVED',resolved_at=now(),last_seen_at=now()
            WHERE document_id=:id AND stage IN ('SCAN','CONVERT') AND status IN ('NEW','QUEUED_RETRY')""", id=doc_id)
        for warning in result.get("warnings", []):
            _record_issue(conn, job, "CONVERT", warning)
            counts["errors"] += 1
    _set_counts(conn, job["id"], counts)
    if scan:
        _set_counts(conn, scan["id"], counts)
    _index_after_conversion(conn, job)
    return [_file_event(doc, file_status), _counts_event(counts)]


def _finish(conn, job, counts):
    duration = sql(conn, """SELECT COALESCE(GREATEST(0,EXTRACT(epoch FROM now()-MIN(created_at))*1000),0)::bigint
        FROM jobs WHERE kb_id=:kb AND payload->>'run'=:run""",
        kb=job["kb_id"], run=job["payload"].get("run", "")).scalar_one()
    _set_counts(conn, job["id"], counts)
    return [{"event": "kb.done", "duration_ms": duration, "counters": counts}]


def _set_ready(conn, kb_id, counts):
    warn = sql(conn, """SELECT EXISTS (SELECT FROM documents WHERE kb_id=:kb AND status IN ('ERROR','SKIPPED'))
        OR EXISTS (SELECT FROM pipeline_errors WHERE kb_id=:kb AND status IN ('NEW','QUEUED_RETRY'))""",
        kb=kb_id).scalar_one()
    sql(conn, "UPDATE knowledge_bases SET status=:s, updated_at=now() WHERE id=:kb",
        kb=kb_id, s="READY_WITH_ERRORS" if warn or counts["errors"] else "READY")


def apply_result(conn, job, result, error=None):
    if job["type"] not in PIPELINE or not job.get("kb_id"):
        return []
    kb_id = job["kb_id"]
    kb = sql(conn, "SELECT id FROM knowledge_bases WHERE id=:kb FOR UPDATE", kb=kb_id).scalar()
    if not kb:
        return []
    if job["type"] in {"CONVERT_FILE", "REPROCESS_FILE"}:
        return _apply_file(conn, job, result or {}, error)
    counts = COUNT_DEFAULTS.copy()
    if error:
        stage = "SCAN" if job["type"] == "SCAN_KB" else "INDEX"
        _record_issue(conn, job, stage, error)
        sql(conn, "UPDATE knowledge_bases SET status='ERROR',updated_at=now() WHERE id=:kb", kb=kb_id)
        scan = _scan_row(conn, job)
        counts.update((scan or {}).get("progress") or {})
        counts["errors"] += 1
        if scan:
            _set_counts(conn, scan["id"], counts)
        return _finish(conn, job, counts)
    if job["type"] == "SCAN_KB":
        sql(conn, """UPDATE pipeline_errors SET status='RESOLVED',resolved_at=now()
            WHERE kb_id=:kb AND file_path='.' AND stage='SCAN' AND status IN ('NEW','QUEUED_RETRY')""", kb=kb_id)
        return _apply_scan(conn, job, result)
    scan = _scan_row(conn, job)
    counts.update((scan or {}).get("progress") or {})
    counts["errors"] += int(result.get("errors", 0))
    if scan:
        _set_counts(conn, scan["id"], counts)
    sql(conn, """UPDATE pipeline_errors SET status='RESOLVED',resolved_at=now()
        WHERE kb_id=:kb AND file_path='.' AND stage='INDEX' AND status IN ('NEW','QUEUED_RETRY')""", kb=kb_id)
    _set_ready(conn, kb_id, counts)
    return _finish(conn, job, counts)
