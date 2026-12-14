"""Index published Markdown in the relational, vector and full-text stores."""
from __future__ import annotations

import json
import os
import zipfile
from contextlib import contextmanager, nullcontext
from pathlib import Path
from uuid import UUID

from sqlalchemy import text as sql

from app import db, models
from app.audit import pipeline_error
from app.config import settings as active_settings
from app.conversion_package import ConversionError, relative_path, validated_entries
from app.indexing_channels import CHANNELS
from app.indexing_chunks import chunk_markdown, summary_chunks


@contextmanager
def _kb_lock(kb_id):
    # A session advisory lock spans external calls, without an idle DB transaction.
    args = {"name": "index:" + str(kb_id)}
    with db.engine().connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(sql("SELECT pg_advisory_lock(hashtextextended(:name, 0))"), args)
        try:
            yield
        finally:
            conn.execute(sql("SELECT pg_advisory_unlock(hashtextextended(:name, 0))"), args)


def _wipe(fields):
    for channel in CHANNELS.values():
        channel.delete(fields)


def delete_records(kb_id=None, document_id=None):
    """Cleanup job survives deletion of its database row; never accept an empty filter."""
    fields = {key: [str(UUID(str(value)))] for key, value in
              (("kb_id", kb_id), ("document_id", document_id)) if value is not None}
    if not fields:
        raise ValueError("Для очистки требуется база или документ")
    with _kb_lock(kb_id) if kb_id else nullcontext():
        _wipe(fields)


def search(channel, *, kb_ids, text, vector=None, record_types=("TEXT", "SUMMARY"), top_k=10,
           settings=None, chunk_ids=None, hints=()):
    if not kb_ids or not record_types or (chunk_ids is not None and not chunk_ids):
        return []
    if type(top_k) is not int or top_k < 1 or not set(record_types) <= {"TEXT", "SUMMARY"}:
        raise ValueError("Некорректный фильтр канала")
    if settings is None:
        settings = active_settings()
    if not settings.get(f"channels.{channel}.enabled", True):
        return []
    if not settings.get("channels.summary.enabled", False):
        record_types = [kind for kind in record_types if kind != "SUMMARY"]
    if not record_types:
        return []
    return CHANNELS[channel].search(kb_ids=kb_ids, record_types=record_types, text=text, vector=vector,
                                    top_k=top_k, settings=settings, chunk_ids=chunk_ids,
                                    **({"hints": hints} if hints and channel == "fulltext" else {}))


def _read_markdown(document, settings):
    root = Path(os.getenv("LIBRARIAN_RESULTS_DIR", "/results")).resolve()
    kb = root / str(UUID(str(document["kb_id"])))
    relative = relative_path(document["source_path"])
    archive = kb / relative.parent / (relative.name + ".md.zip")
    if kb.resolve() != kb or not archive.resolve().is_relative_to(kb):
        raise ConversionError("CORRUPTED", "Архив вне каталога базы")
    limit = settings.get("pipeline.max_unpacked_mb", 2048) * 1024 ** 2
    with zipfile.ZipFile(archive) as source:
        entries = validated_entries(source, limit)
        roots = [info for info, path in entries if len(path.parts) == 1 and path.suffix.lower() == ".md"]
        if len(roots) != 1:
            raise ConversionError("CORRUPTED", "В архиве должен быть один корневой Markdown")
        return source.read(roots[0]).decode("utf-8-sig")


def _kb_settings(global_settings, overrides, pipeline_snapshot=None):
    settings = dict(global_settings)
    for key in ("pipeline.chunking.strategy", "pipeline.chunking.target_size", "pipeline.chunking.overlap"):
        if key in overrides:
            settings[key] = overrides[key]
    for name in ("vector", "fulltext", "summary"):
        key = f"channels.{name}.enabled"
        local_default = (settings.get("channels.summary.default_for_new_kbs", False)
                         if name == "summary" else True)
        settings[key] = global_settings.get(key, name != "summary") and overrides.get(key, local_default)
    if pipeline_snapshot:
        settings.update((key, value) for key, value in pipeline_snapshot.items() if key.startswith("pipeline."))
    return settings


def _prune(doc, keep, *, before_write=False):
    fields = {"kb_id": [str(doc["kb_id"])], "document_id": [str(doc["id"])]}
    for channel in CHANNELS.values():
        prune = getattr(channel, "prune_document", None)
        if prune:
            prune(fields, keep)
        elif before_write:
            # The required extension contract is put/delete/search. An additional
            # channel without generation pruning can rebuild one document by filter.
            channel.delete(fields)


def _record_error(doc, code, message):
    with db.tx() as conn:
        changed = conn.execute(sql("""
            UPDATE documents SET status='ERROR', error_note=:message, updated_at=now()
            WHERE id=:id AND checksum=:checksum RETURNING id
        """), {**doc, "message": message}).first()
        if not changed:
            return
        pipeline_error(conn, kb_id=doc["kb_id"], document_id=doc["id"], file_path=doc["source_path"],
                       stage="INDEX", tool="indexer", error_code=code, message=message)


_INSERT = sql("""
    INSERT INTO chunks (id, document_id, kb_id, seq, record_type, heading_chain, body, created_at, updated_at)
    VALUES (:chunk_id,:document_id,:kb_id,:seq,:record_type,CAST(:headings AS jsonb),:text,now(),now())
""")


def _index_document(doc, settings):
    with db.tx() as conn:
        old_ids = {str(key) for key in conn.execute(sql("SELECT id FROM chunks WHERE document_id=:id"), doc).scalars()}
    # Recover from an earlier crash before/after the transactional master-data switch.
    _prune(doc, old_ids, before_write=True)
    try:
        chunks = chunk_markdown(_read_markdown(doc, settings), settings)
    except (ConversionError, OSError, UnicodeError, zipfile.BadZipFile) as exc:
        _record_error(doc, getattr(exc, "code", "CORRUPTED"), "Не удалось прочитать опубликованный Markdown")
        return None
    if settings["channels.vector.enabled"] and settings["channels.summary.enabled"]:
        chunks.extend(summary_chunks(chunks, settings, models.summarize))
    records = [{"chunk_id": str(db.uuid7()), "document_id": str(doc["id"]), "kb_id": str(doc["kb_id"]),
                "seq": c["seq"], "text": c["body"], "record_type": c["record_type"],
                "headings": json.dumps(c["heading_chain"], ensure_ascii=False),
                **({"summary_level": c["summary_level"]} if "summary_level" in c else {})}
               for c in chunks]
    try:
        for start in range(0, len(records), 16):
            for name, channel in CHANNELS.items():
                if settings.get(f"channels.{name}.enabled", False):
                    channel.put(records[start:start + 16], settings)
        if settings["channels.fulltext.enabled"]:
            CHANNELS["fulltext"].refresh()
        with db.tx() as conn:
            valid = conn.execute(sql("""
                SELECT id FROM documents WHERE id=:id AND checksum=:checksum AND status='INDEXING' FOR UPDATE
            """), doc).first()
            if valid:
                conn.execute(sql("DELETE FROM chunks WHERE document_id=:id"), doc)
                for start in range(0, len(records), 256):
                    conn.execute(_INSERT, records[start:start + 256])
    except Exception:
        # Retry begins by repeating this cleanup if a channel is currently unreachable.
        _prune(doc, old_ids)
        raise
    if not valid:
        _prune(doc, old_ids)
        return None
    _prune(doc, {r["chunk_id"] for r in records})
    with db.tx() as conn:
        changed = conn.execute(sql("""
            UPDATE documents SET status='INDEXED', indexed_at=now(), updated_at=now(), error_note=NULL
            WHERE id=:id AND checksum=:checksum AND status='INDEXING' RETURNING id
        """), doc).first()
        if changed:
            conn.execute(sql("""
                UPDATE pipeline_errors SET status='RESOLVED',resolved_at=now() WHERE document_id=:id
                  AND stage='INDEX' AND status IN ('NEW','QUEUED_RETRY')
            """), doc)
    return len(chunks) if changed else None


_ELIGIBLE = """archive_name IS NOT NULL AND (status IN ('CONVERTED','INDEXING') OR (:reindex AND status='INDEXED')
    OR (status='ERROR' AND EXISTS (SELECT 1 FROM pipeline_errors e WHERE e.document_id=documents.id
        AND e.stage='INDEX' AND e.status IN ('NEW','QUEUED_RETRY'))))"""


def index_kb(kb_id, progress=None, *, settings=None, reindex=False, pipeline_snapshot=None):
    kb_id = UUID(str(kb_id))
    result = {"indexed": 0, "errors": 0, "skipped": 0, "documents": 0, "chunks": 0}
    with _kb_lock(kb_id):
        with db.tx() as conn:
            kb = conn.execute(sql("SELECT indexing_settings FROM knowledge_bases WHERE id=:kb"),
                              {"kb": kb_id}).first()
            if not kb:
                return result
            settings = _kb_settings(active_settings(conn) if settings is None else settings,
                                    kb.indexing_settings, pipeline_snapshot)
            total = conn.execute(sql(f"SELECT count(*) FROM documents WHERE kb_id=:kb AND {_ELIGIBLE}"),
                                 {"kb": kb_id, "reindex": reindex}).scalar_one()
            conn.execute(sql("UPDATE knowledge_bases SET status='INDEXING',updated_at=now() WHERE id=:kb"),
                         {"kb": kb_id})
        last = UUID(int=0)
        while True:
            with db.tx() as conn:
                docs = conn.execute(sql(f"""
                    SELECT id, kb_id, checksum, source_path, file_name FROM documents
                    WHERE kb_id=:kb AND id>:last AND {_ELIGIBLE} ORDER BY id LIMIT 64
                """), {"kb": kb_id, "last": last, "reindex": reindex}).mappings().all()
            if not docs:
                break
            for row in docs:
                doc = dict(row)
                with db.tx() as conn:
                    changed = conn.execute(sql(f"""
                        UPDATE documents SET status='INDEXING',updated_at=now()
                        WHERE id=:id AND checksum=:checksum AND {_ELIGIBLE} RETURNING id
                    """), {**doc, "reindex": reindex}).first()
                count = None
                if changed:
                    count = _index_document(doc, settings)
                    if count is None:
                        result["errors"] += 1
                    else:
                        result["indexed"] += 1
                        result["chunks"] += count
                else:
                    result["skipped"] += 1
                last = row["id"]
                result["documents"] += 1
                if progress and count is not None:
                    progress(result["documents"], total, str(doc["id"]), doc["file_name"])
                elif progress:
                    progress(result["documents"], total)
        if settings["channels.fulltext.enabled"]:
            CHANNELS["fulltext"].refresh()
    return result
