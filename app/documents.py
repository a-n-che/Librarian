"""ACL-checked downloads and private static document roots (С-12)."""
from __future__ import annotations

import hashlib
import html
import os
import re
import zipfile
from contextlib import ExitStack, contextmanager
from pathlib import Path
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy import text

from app import db
from app.conversion_package import ConversionError, IMAGE_FORMATS, relative_path
from app.documents_availability import probe
from app.documents_render import chunk_signature, render_html
from app.errors import AppError
from app.identity import principal
from app.knowledge_files import entry_point, open_source_file, resolve_source_root

router = APIRouter()
CSP = "default-src 'none'; img-src 'self'; style-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".webp": "image/webp", ".tif": "image/tiff", ".tiff": "image/tiff",
        ".gif": "image/gif", ".bmp": "image/bmp", ".jp2": "image/jp2", ".jpx": "image/jpx"}


def missing():
    return AppError(404, "NOT_FOUND", "Документ или файл не найден.")


def authorized_document(actor, document_id):
    with db.tx() as conn:
        row = conn.execute(text("""
            SELECT d.id, d.kb_id, d.source_path, d.file_name, d.checksum, d.status,
                   d.archive_name, d.converted_at, k.source_kind, k.source_path AS kb_source,
                   COALESCE((SELECT jsonb_object_agg(s.key,s.value) FROM settings s
                       WHERE s.key IN ('pipeline.chunking.target_size','pipeline.chunking.overlap',
                                       'channels.summary.heading_depth')), '{}'::jsonb)
                       || k.indexing_settings AS indexing_settings
            FROM documents d JOIN knowledge_bases k ON k.id=d.kb_id WHERE d.id=:id
        """), {"id": document_id}).mappings().first()
        if row is None:
            raise missing()
        if not actor.can(row["kb_id"], conn):
            raise AppError(403, "FORBIDDEN", "Нет доступа к базе знаний.")
    if row["status"] == "MISSING":
        raise missing()
    doc = dict(row)
    if getattr(actor, "role", None) == "ADMIN":
        folder = Path(doc["kb_source"])
        if doc["source_kind"] == "SUBFOLDER":
            folder = entry_point() / folder
        doc["admin_source_path"] = str(folder / doc["source_path"])
    return doc


def result_path(doc, *, archive=False, asset=None, revision=None):
    storage = Path(os.getenv("LIBRARIAN_RESULTS_DIR", "/results"))
    if not storage.is_dir():
        raise AppError(503, "RESULTS_UNAVAILABLE", "Хранилище документов недоступно.")
    if not doc["archive_name"]:
        raise missing()
    try:
        # A publisher may redirect the root/zip to a completed immutable generation
        # inside this KB. Resolve once and serve that generation exclusively.
        kb = storage.resolve(strict=True) / str(UUID(str(doc["kb_id"])))
        if kb.is_symlink():
            raise missing()
        rel = relative_path(doc["source_path"])
        if revision is None:
            target = Path(str(kb / rel) + (".md.zip" if archive else ".md")).resolve(strict=True)
        else:
            if not re.fullmatch(r"[0-9a-f]{32}", revision):
                raise missing()
            key = hashlib.sha256(rel.as_posix().encode()).hexdigest()
            generation = kb / ".librarian-data" / key / revision
            if generation.resolve(strict=True) != generation:
                raise missing()
            target = (generation / ("document.zip" if archive else "root")).resolve(strict=True)
        if not target.is_relative_to(kb):
            raise missing()
        if not archive and asset is not None:
            rel = relative_path(asset)
            if any(part.startswith(".") for part in rel.parts):
                raise missing()
            file = (target / rel).resolve(strict=True)
            if not file.is_relative_to(target):
                raise missing()
            target = file
        return target
    except PermissionError:
        raise AppError(503, "RESULTS_UNAVAILABLE", "Хранилище документов недоступно.") from None
    except (OSError, ValueError, RuntimeError, ConversionError):
        raise missing() from None


@contextmanager
def _source(doc):
    try:
        root = resolve_source_root(doc["source_kind"], doc["kb_source"])
        with open_source_file(root, doc["source_path"]) as stream:
            yield stream
    except PermissionError:
        raise AppError(503, "SOURCE_UNAVAILABLE", "Источник документа недоступен.") from None
    except (FileNotFoundError, NotADirectoryError, ValueError):
        raise missing() from None
    except OSError:
        raise AppError(503, "SOURCE_UNAVAILABLE", "Источник документа недоступен.") from None


def source_exists(doc):
    with _source(doc):
        return True


def read_markdown(doc, *, revision=None):
    try:
        path = result_path(doc, archive=True, revision=revision)
        with zipfile.ZipFile(path) as archive:
            entries = [f for f in archive.namelist() if f.lower().endswith(".md") and "/" not in f]
            if len(entries) != 1:
                raise zipfile.BadZipFile()
            return archive.read(entries[0]).decode("utf-8-sig")
    except FileNotFoundError:
        raise missing() from None
    except (OSError, UnicodeError, zipfile.BadZipFile):
        raise AppError(503, "RESULTS_UNAVAILABLE", "Не удалось прочитать архив документа.") from None


def _headers(doc, variant, file_info):
    identifier = (doc["checksum"], str(doc["converted_at"]), variant, file_info.st_mtime_ns, file_info.st_size)
    tag = hashlib.sha256(repr(identifier).encode()).hexdigest()
    return {"ETag": f'"{tag}"', "Cache-Control": "private, no-cache",
            "Vary": "Authorization, Cookie", "Content-Security-Policy": CSP,
            "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"}


def _unchanged(request, headers):
    candidates = request.headers.get("if-none-match", "").split(",")
    return any(tag.strip().removeprefix("W/") in ("*", headers["ETag"]) for tag in candidates)


@contextmanager
def _open_result(path):
    try:
        with path.open("rb") as stream:
            yield stream
    except (FileNotFoundError, IsADirectoryError):
        raise missing() from None
    except PermissionError:
        raise AppError(503, "RESULTS_UNAVAILABLE", "Хранилище документов недоступно.") from None


def _send(request, doc, variant, handle, media_type, filename=None, transform=None):
    # Keep the open inode until the body finishes, even across a generation change.
    stack = ExitStack()
    try:
        stream = stack.enter_context(handle)
        info = os.fstat(stream.fileno())
        headers = _headers(doc, variant, info)
        if filename:
            headers["Content-Disposition"] = "attachment; filename*=UTF-8''" + quote(filename, safe="")
        if _unchanged(request, headers):
            stack.close()
            return Response(status_code=304, headers=headers)
        if transform is not None:
            value = transform(stream.read())
            stack.close()
            return Response(content=value, headers=headers, media_type=media_type)
        headers["Content-Length"] = str(info.st_size)

        def chunks():
            with stack:
                while block := stream.read(256 * 1024):
                    yield block

        from starlette.background import BackgroundTask
        return StreamingResponse(chunks(), media_type=media_type, headers=headers, background=BackgroundTask(stack.close))
    except FileNotFoundError:
        stack.close()
        raise missing() from None
    except BaseException:
        stack.close()
        raise


@router.get("/api/documents/{id}/source", operation_id="downloadSource")
def download_source(id: UUID, request: Request):
    doc = authorized_document(principal(request), id)
    return _send(request, doc, "source", _source(doc), "application/octet-stream", doc["file_name"])


@router.get("/api/documents/md/{id}/", operation_id="getMdRoot")
def document_root(id: UUID, request: Request, theme: str = "auto", download: bool = False):
    doc = authorized_document(principal(request), id)
    if download:
        archive = result_path(doc, archive=True)
        return _send(request, doc, "archive", _open_result(archive), "application/zip", doc["archive_name"])
    return _root_index(request, doc, theme)


def _root_index(request, doc, theme, revision=None):
    theme = theme if theme in ("light", "dark") else "auto"
    index = result_path(doc, asset="index.html", revision=revision)
    generation = index.parent.parent
    if (index.parent.name == "root" and generation.parent.parent.name == ".librarian-data"
            and re.fullmatch(r"[0-9a-f]{32}", generation.name)):
        revision = generation.name
    settings = doc["indexing_settings"] or {}
    signature = chunk_signature(settings)
    admin_path = doc.get("admin_source_path")
    doc_id = doc["id"]
    readable = probe({doc_id: doc}, ("source", "archive"))
    source_available = (doc_id, "source") in readable
    archive_available = (doc_id, "archive") in readable

    def apply_theme(data):
        # If the KB was rechunked without reconversion, the published text/images
        # remain readable even if the archive used to refresh anchors is offline.
        if archive_available and f'name="chunk-settings" content="{signature}"'.encode() not in data[:1024]:
            try:
                markdown = read_markdown(doc, revision=revision)
            except AppError:
                pass
            else:
                data = render_html(markdown, index.parent, settings).encode()
        if revision:
            # Keep images and CSS pinned to the same complete revision as the
            # HTML the browser just received, even if the converter republishes.
            suffix = b"?rev=" + revision.encode("ascii")
            data = data.replace(b'href="style.css"', b'href="style.css' + suffix + b'"', 1)
            data = re.sub(rb'(<img\b[^<>]*?\bsrc="[^"]*)"', lambda m: m[1] + suffix + b'"', data)
        tags = (f'<meta name="source-available" content="{str(source_available).lower()}">'
                f'<meta name="archive-available" content="{str(archive_available).lower()}">')
        if admin_path is not None:
            tags += f'<meta name="source-path" content="{html.escape(admin_path, quote=True)}">'
        data = data.replace(b"</head>", tags.encode() + b"</head>", 1)
        return data.replace(b'<html lang="ru" data-theme="auto">',
                            f'<html lang="ru" data-theme="{theme}">'.encode(), 1)

    variant = ("index", theme, signature, revision, admin_path, source_available, archive_available)
    return _send(request, doc, variant, _open_result(index),
                 "text/html", transform=apply_theme)


@router.get("/api/documents/md/{id}/{asset:path}", include_in_schema=False)
def document_asset(id: UUID, asset: str, request: Request, theme: str = "auto", rev: str | None = None):
    doc = authorized_document(principal(request), id)
    if asset == "index.html":
        return _root_index(request, doc, theme, rev)
    if asset == "style.css":
        media_type = "text/css"
    elif Path(asset).suffix.lower() in IMAGE_FORMATS:
        media_type = MIME[Path(asset).suffix.lower()]
    else:
        raise missing()
    file = result_path(doc, asset=asset, revision=rev)
    return _send(request, doc, f"{asset}/{rev}", _open_result(file), media_type)
