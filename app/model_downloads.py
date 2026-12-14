"""Durable administrative download status for the shared, offline model catalog."""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict

from app import identity, model_downloads_storage as storage
from app.errors import AppError

router = APIRouter()
log = logging.getLogger(__name__)
KINDS = ("llm", "embedding")
PENDING = ("queued", "downloading")


class Download(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["llm", "embedding"]
    repo_id: str
    revision: str | None = None


def _status_dir():
    return Path(os.environ.get("LIBRARIAN_MODEL_CACHE") or "/var/lib/librarian/models") / ".downloads"


def _status_lock(path):
    from filelock import FileLock
    return FileLock(path.with_suffix(".status.lock"))


def _read(kind):
    path = _status_dir() / f"{kind}.json"
    if not path.is_file():
        return None
    # A reader's open handle prevents replacement of the target on Windows.
    # The same short lock protects readers in other app processes as well.
    with _status_lock(path):
        return json.loads(path.read_text("utf8"))


def _save(job):
    path = _status_dir() / (job["kind"] + ".json")
    temporary = path.with_suffix(".tmp-" + uuid4().hex)
    job["updated_at"] = datetime.now(UTC).isoformat()
    try:
        with temporary.open("x", encoding="utf8") as target:
            json.dump(job, target, ensure_ascii=False)
            target.flush()
            os.fsync(target.fileno())
        with _status_lock(path):
            os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _public(manifest):
    return {key: manifest[key] for key in ("repo_id", "revision", "size_bytes", "kinds")} | {
        "model": manifest["repo_id"] + "@" + manifest["revision"]}


def _work(kind):
    from filelock import FileLock

    directory = _status_dir()
    with FileLock(directory / (kind + ".worker.lock")):
        job = _read(kind)
        if not job or job["status"] not in PENDING:
            return
        job.update(status="downloading", error=None, downloaded_bytes=0, total_bytes=None)
        _save(job)
        last_update = 0
        def progress(done, total):
            nonlocal last_update
            now = time.monotonic()
            if now - last_update >= 0.5 or (total is not None and done == total):
                job.update(downloaded_bytes=done, total_bytes=total)
                _save(job)
                last_update = now
        try:
            manifest = storage.fetch(job["repo_id"], job["revision"], progress, required_kind=kind)
            published = _public(manifest)
            job.update(status="ready", model=published["model"], downloaded_bytes=published["size_bytes"],
                       total_bytes=published["size_bytes"])
        except Exception as exc:
            # Provider URLs can carry signed credentials. Keep them out of API responses and logs.
            log.warning("Model download %s failed (%s)", job["id"], type(exc).__name__)
            if isinstance(exc, storage.HubDownloadError):
                if exc.status_code in (401, 403):
                    message = "Hugging Face отказал в доступе. Проверьте права на репозиторий и токен чтения."
                elif exc.status_code == 404:
                    message = "Hugging Face не нашёл доступный репозиторий, ревизию или файл."
                else:
                    message = "Не удалось получить данные из Hugging Face. Проверьте доступность сервиса и сети."
            elif isinstance(exc, OSError) and exc.errno == 28:
                message = "В хранилище моделей недостаточно места."
            elif isinstance(exc, ValueError):
                message = "Набор файлов несовместим с выбранным типом модели или не прошёл проверку."
            else:
                message = "Не удалось загрузить модель. Проверьте имя, ревизию, доступность Hugging Face и хранилища."
            job.update(status="failed", error=message)
        _save(job)


def _start(kind):
    threading.Thread(target=_work, args=(kind,), name=f"download-{kind}", daemon=True).start()


def resume():
    """Recover a queued or interrupted transfer after application restart."""
    for kind in KINDS:
        job = _read(kind)
        if job and job["status"] in PENDING:
            _start(kind)


@router.get("/api/admin/models/downloads", operation_id="modelDownloads")
def downloads(request: Request):
    identity.admin(request)
    try:
        return {"jobs": [job for kind in KINDS if (job := _read(kind))],
                "installed": [_public(manifest) for manifest in storage.list_installed()]}
    except OSError:
        raise AppError(503, "MODEL_STORAGE_UNAVAILABLE", "Не удалось прочитать каталог моделей.") from None


@router.post("/api/admin/models/downloads", status_code=202, operation_id="downloadModel")
def enqueue(request: Request, body: Download):
    from filelock import FileLock

    identity.admin(request)
    try:
        storage.validate(body.repo_id, body.revision)
    except ValueError:
        raise AppError(422, "INVALID_MODEL_NAME", "Укажите имя репозитория Hugging Face и допустимую ревизию.") from None
    revision = body.revision or "main"
    directory = _status_dir()
    try:
        directory.mkdir(exist_ok=True, parents=True)
        with FileLock(directory / (body.kind + ".request.lock")):
            previous = _read(body.kind)
            if previous and previous["status"] in PENDING:
                if (previous["repo_id"], previous["revision"]) == (body.repo_id, revision):
                    return previous
                raise AppError(409, "MODEL_DOWNLOAD_BUSY", "Для этого типа модели уже идёт загрузка.")
            job = {"id": str(uuid4()), "kind": body.kind, "repo_id": body.repo_id, "revision": revision,
                   "status": "queued", "created_at": datetime.now(UTC).isoformat(),
                   "downloaded_bytes": 0, "total_bytes": None, "model": None, "error": None}
            _save(job)
            _start(body.kind)
        return job
    except OSError:
        raise AppError(503, "MODEL_STORAGE_UNAVAILABLE", "Не удалось записать задание загрузки.") from None


if __name__ == "__main__":
    import argparse
    from app.model_migration import prepare

    parser = argparse.ArgumentParser(description="Подготовить перенос сетевой модели из предыдущей версии.")
    commands = parser.add_subparsers(dest="command", required=True)
    legacy = commands.add_parser("prepare-legacy")
    legacy.add_argument("repo_id")
    legacy.add_argument("revision")
    args = parser.parse_args()
    print(json.dumps(_public(prepare(args.repo_id, args.revision)), ensure_ascii=False))
