"""Publish an archive and its viewer together by switching one revision pointer."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

from .conversion_package import ConversionError, relative_path


def storage_root():
    return Path(os.getenv("LIBRARIAN_RESULTS_DIR", "/results")).resolve()


def sync_directory(path):
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def sync_release(staged):
    if os.name == "posix":
        for folder, _, names in os.walk(staged, topdown=False):
            for name in names:
                with (Path(folder) / name).open("rb") as handle:
                    os.fsync(handle.fileno())
            sync_directory(folder)


@contextmanager
def staging_directory():
    """Recover incomplete private releases left by a killed worker on the shared volume."""
    root = storage_root()
    staging = root / ".librarian-staging"
    staging.mkdir(parents=True, exist_ok=True)
    if os.name != "posix":
        with tempfile.TemporaryDirectory(dir=staging) as temp:
            yield Path(temp)
        return

    import fcntl

    with locked(root, "staging"):
        for old in staging.glob("job-*"):
            marker = old / "lease"
            try:
                with marker.open("rb") as lease:
                    fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            except FileNotFoundError:
                pass
            shutil.rmtree(old, ignore_errors=True)
        folder = Path(tempfile.mkdtemp(dir=staging, prefix="job-"))
        lease = (folder / "lease").open("wb")
        fcntl.flock(lease, fcntl.LOCK_EX)
    try:
        yield folder
    finally:
        with locked(root, "staging"):
            lease.close()
            shutil.rmtree(folder, ignore_errors=True)


@contextmanager
def locked(root, kb_id):
    directory = root / ".librarian-locks"
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / (kb_id + ".lock")).open("a+b") as handle:
        if os.name == "posix":
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX)
        else:
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        yield directory


def layout(kb, source_path):
    rel = relative_path(source_path)
    parent = kb / rel.parent
    if parent.resolve() != parent:
        raise ConversionError("CORRUPTED", "Конфликт имён в каталоге результатов")
    key = hashlib.sha256(rel.as_posix().encode()).hexdigest()
    vault = kb / ".librarian-data" / key
    return vault, parent / (rel.name + ".md.zip"), parent / (rel.name + ".md")


def _alias(target, link, is_dir):
    dest = os.path.relpath(target, link.parent)
    if link.is_symlink():
        if os.readlink(link) != dest:
            raise ConversionError("FAILED", "Конфликт имени результата")
        return
    link.symlink_to(dest, target_is_directory=is_dir)


def publish(kb_id, document_id, rel, staged, verify_input):
    kb_id = str(UUID(str(kb_id)))
    root = storage_root()
    kb = root / kb_id
    with locked(root, kb_id) as locks:
        if (locks / (kb_id + ".deleted")).exists() or (document_id and (locks / (document_id + ".deleted")).exists()):
            raise ConversionError("FAILED", "База знаний или документ удалены")
        vault, archive, viewer = layout(kb, rel)
        vault.mkdir(parents=True, exist_ok=True)
        archive.parent.mkdir(parents=True, exist_ok=True)
        version = vault / uuid4().hex
        current = vault / "current"
        pointer = vault / (version.name + ".link")
        previous = os.readlink(current) if current.is_symlink() else None
        try:
            verify_input()
            os.rename(staged, version)
            _alias(current / "document.zip", archive, False)
            _alias(current / "root", viewer, True)
            pointer.symlink_to(version.name, target_is_directory=True)
            os.replace(pointer, current)
            sync_directory(vault)
            sync_directory(archive.parent)
        finally:
            pointer.unlink(missing_ok=True)
            if not current.is_symlink() or os.readlink(current) != version.name:
                shutil.rmtree(version, ignore_errors=True)
        # Keep the preceding complete revision for readers that resolved it before the switch.
        for child in vault.iterdir():
            if child.name in ("current", previous, version.name):
                continue
            if child.is_symlink():
                child.unlink()
            elif child.is_dir():
                shutil.rmtree(child)


def delete_results(kb_id: str, documents: list[dict] | None = None):
    kb_id = str(UUID(str(kb_id)))
    root = storage_root()
    kb = root / kb_id
    with locked(root, kb_id) as locks:
        if documents is None:
            (locks / (kb_id + ".deleted")).touch()
            if kb.is_dir() and kb.resolve() == kb:
                shutil.rmtree(kb)
            return
        for doc in documents:
            doc_id = str(UUID(str(doc["id"])))
            vault, archive, viewer = layout(kb, doc["source_path"])
            # A delayed job must never resurrect a deleted document or remove its replacement.
            meta = vault / "current" / "meta.json"
            if not meta.exists():
                (locks / (doc_id + ".deleted")).touch()
                continue
            current = json.loads(meta.read_text(encoding="utf-8"))
            if current.get("document_id") != doc_id:
                (locks / (doc_id + ".deleted")).touch()
                continue
            if doc.get("checksum") and current["checksum"] != doc["checksum"].removeprefix("sha256:"):
                continue
            (locks / (doc_id + ".deleted")).touch()
            archive.unlink(missing_ok=True)
            viewer.unlink(missing_ok=True)
            shutil.rmtree(vault)
