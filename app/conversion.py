"""Isolated converter entry point. It only reads its input mount and writes results."""

from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from .conversion_package import ConversionError, copy_sibling_images, pack, relative_path, unpack_ready
from .conversion_store import delete_results, publish, staging_directory, sync_release
from .conversion_tools import pandoc, pdf
from .knowledge_files import open_source_file, resolve_source_root

__all__ = ["ConversionError", "convert_file", "delete_results"]


def _format(path):
    if path.name.lower().endswith(".md.zip"):
        return "MD.ZIP"
    ext = path.suffix[1:].upper()
    return {"HTM": "HTML", "DJV": "DJVU", "MARKDOWN": "MD"}.get(ext, ext)


def _fingerprint(stream):
    stat = os.fstat(stream.fileno())
    return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]


def _prepare(request: dict, work: Path):
    from .documents_render import build_root

    rel = relative_path(request["source_path"])
    fmt = _format(rel)
    if fmt not in {"PDF", "DOCX", "RTF", "EPUB", "FB2", "HTML", "MD", "MD.ZIP", "DJVU"}:
        raise ConversionError("UNSUPPORTED", "Формат не поддерживается", "dispatch")
    settings = request["settings_snapshot"]
    max_file = settings.get("pipeline.max_file_size_mb", 512) * 1024 * 1024
    max_unpacked = settings.get("pipeline.max_unpacked_mb", 2048) * 1024 * 1024
    kb_source = request["kb_source"]
    root = resolve_source_root("FULL_PATH" if Path(kb_source).is_absolute() else "SUBFOLDER", kb_source)
    # All tools get an immutable, privately named copy of this one input.
    source = work / ("input." + fmt.lower())
    checksum = hashlib.sha256()
    size = 0
    with open_source_file(root, rel.as_posix()) as original, source.open("xb") as copy:
        fingerprint = _fingerprint(original)
        if max_file and os.fstat(original.fileno()).st_size > max_file:
            raise ConversionError("TIMEOUT", "Превышен лимит размера исходного файла", "input")
        while buf := original.read(1024 * 1024):
            size += len(buf)
            if max_file and size > max_file:
                raise ConversionError("TIMEOUT", "Превышен лимит размера исходного файла", "input")
            copy.write(buf)
            checksum.update(buf)
        if fingerprint != _fingerprint(original):
            raise ConversionError("FAILED", "Файл изменился при чтении", "input")
    digest = checksum.hexdigest()
    expected = (request.get("checksum") or "").removeprefix("sha256:")
    if expected and digest != expected:
        raise ConversionError("FAILED", "Файл изменился после сканирования", "input")

    package = work / "package"
    staged = Path(request.get("staging", work / "staged"))
    package.mkdir()
    view = staged / "root"
    view.mkdir(parents=True)
    warnings = []
    pages = None
    if fmt == "MD.ZIP":
        markdown = unpack_ready(source, package, max_unpacked, warnings)
    elif fmt == "MD":
        markdown = package / "document.md"
        source.rename(markdown)
        copy_sibling_images(markdown.read_text(encoding="utf-8-sig"), root, rel.parent,
                            package, max_unpacked, warnings)
    elif fmt in ("PDF", "DJVU"):
        languages = settings.get("pipeline.ocr_languages", ["rus", "eng"])
        if not languages or not set(languages) <= {"rus", "eng"}:
            raise ConversionError("FAILED", "Некорректные языки OCR", "ocrmypdf")
        markdown, pages = pdf(source, fmt, package, work, languages, warnings)
    else:
        markdown = pandoc(source, fmt, package, max_unpacked, warnings)

    archive = staged / "document.zip"
    pack(package, archive, view, markdown, max_unpacked,
         validated_archive=source if fmt == "MD.ZIP" and not warnings else None)
    build_root(markdown.read_text(encoding="utf-8-sig"), view, settings.get("indexing_settings") or settings)
    metadata = {
        "status": "CONVERTED", "format": fmt, "checksum": digest, "size_bytes": size,
        "pages": pages, "archive_name": rel.name + ".md.zip", "archive_size": archive.stat().st_size,
        "converted_at": datetime.now(timezone.utc).isoformat(), "warnings": warnings,
    }
    (staged / "meta.json").write_text(json.dumps({**metadata, "document_id": request.get("document_id")}),
                                     encoding="utf-8")
    (work / "source-stat.json").write_text(json.dumps(fingerprint), encoding="ascii")
    sync_release(staged)
    return metadata


def _child(work: Path):
    try:
        request = json.loads((work / "request.json").read_text(encoding="utf-8"))
        result = {"ok": _prepare(request, work)}
    except ConversionError as err:
        result = {"error": [err.code, str(err), err.tool]}
    except (zipfile.BadZipFile, UnicodeError, ValueError, EOFError, NotImplementedError) as err:
        result = {"error": ["CORRUPTED", f"Некорректный входной документ ({type(err).__name__})", "input"]}
    except OSError as err:
        result = {"error": ["FAILED", f"Ошибка файловой системы ({type(err).__name__})", "storage"]}
    (work / "report.json").write_text(json.dumps(result), encoding="utf-8")


def _stop_group(proc):
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except ProcessLookupError:
        pass
    proc.wait()


def _wait_for_conversion(proc, timeout):
    if not timeout:
        return proc.wait()
    # Windows waits take milliseconds in a DWORD (0xFFFFFFFF means infinite).
    # Bounded waits also keep very large JSON integers out of platform float timers.
    platform_window = (2**32 - 2) // 1000
    remaining = timeout
    while remaining > platform_window:
        try:
            return proc.wait(platform_window)
        except subprocess.TimeoutExpired:
            remaining -= platform_window
    return proc.wait(remaining)


def convert_file(*, kb_id: str, kb_source: str, source_path: str, settings_snapshot: dict,
                 checksum: str | None = None, document_id: str | None = None) -> dict:
    kb_id = str(UUID(str(kb_id)))
    doc_id = str(UUID(str(document_id))) if document_id is not None else None
    request = {"kb_source": kb_source, "source_path": source_path, "settings_snapshot": settings_snapshot,
               "checksum": checksum, "document_id": doc_id}
    timeout = settings_snapshot.get("pipeline.time_per_file_s", 600)
    with (tempfile.TemporaryDirectory(prefix="librarian-convert-") as temp,
          staging_directory() as stage_parent):
        work = Path(temp)
        staged = stage_parent / "release"
        request["staging"] = str(staged)
        (work / "request.json").write_text(json.dumps(request), encoding="utf-8")
        # The child parses untrusted bytes. Only the parent needs to talk to the broker.
        child_keys = ("PATH", "SYSTEMROOT", "WINDIR", "HOME", "USERPROFILE", "TEMP", "TMP", "TMPDIR",
                      "PYTHONPATH", "LC_ALL", "LANG", "TESSDATA_PREFIX", "CUDA_VISIBLE_DEVICES",
                      "OMP_NUM_THREADS", "LD_LIBRARY_PATH", "LIBRARIAN_ENTRY_POINT", "LIBRARIAN_EXTRA_SOURCE_ROOTS")
        env = {key: os.environ[key] for key in child_keys if key in os.environ}
        proc = subprocess.Popen([sys.executable, "-m", "app.conversion", str(work)], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                env=env, start_new_session=os.name == "posix")
        try:
            status = _wait_for_conversion(proc, timeout)
        except subprocess.TimeoutExpired:
            _stop_group(proc)
            raise ConversionError("TIMEOUT", "Превышено время конвертации файла", "worker") from None
        except BaseException:
            _stop_group(proc)
            raise
        report_path = work / "report.json"
        if status or not report_path.is_file():
            raise ConversionError("FAILED", f"Воркер конвертации завершился с кодом {status}", "worker")
        report = json.loads(report_path.read_text(encoding="utf-8"))
        if "error" in report:
            raise ConversionError(*report["error"])
        def verify_input():
            source_root = resolve_source_root("FULL_PATH" if Path(kb_source).is_absolute() else "SUBFOLDER", kb_source)
            with open_source_file(source_root, source_path) as stream:
                expected = json.loads((work / "source-stat.json").read_text(encoding="ascii"))
                if _fingerprint(stream) != expected:
                    raise ConversionError("FAILED", "Файл изменился до публикации", "input")

        publish(kb_id, doc_id, source_path, staged, verify_input)
        return report["ok"]


if __name__ == "__main__":
    _child(Path(sys.argv[1]))
