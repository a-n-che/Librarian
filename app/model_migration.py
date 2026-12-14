"""Pin the exact embedding checkpoint used by legacy network-source installations."""
import hashlib
import os
from pathlib import Path
import re
from uuid import uuid4

from app import model_downloads_storage as storage


def _pin(repo):
    storage.validate(repo)
    root = Path(os.environ.get("LIBRARIAN_MODEL_CACHE") or "/var/lib/librarian/models")
    return root / ".legacy" / hashlib.sha256(repo.encode()).hexdigest()


def pinned(repo):
    try:
        revision = _pin(repo).read_text("ascii").strip()
    except FileNotFoundError:
        return None
    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("Повреждена привязка старой модели.")
    manifest = storage.get_manifest(repo, revision)
    if "embedding" not in manifest["kinds"]:
        raise ValueError("Установленный набор непригоден для эмбеддингов.")
    return manifest


def prepare(repo, revision):
    from filelock import FileLock

    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("Для переноса нужен точный commit работающей модели.")
    destination = _pin(repo)
    destination.parent.mkdir(exist_ok=True, parents=True)
    with FileLock(str(destination) + ".lock"):
        current = pinned(repo)
        if current:
            if current["revision"] != revision:
                raise ValueError("Для этого репозитория уже закреплена другая ревизия. Выберите новую через настройки.")
            return current
        installed = storage.fetch(repo, revision, required_kind="embedding")
        temp = destination.with_suffix("." + uuid4().hex)
        try:
            temp.write_text(installed["revision"], "ascii")
            os.replace(temp, destination)
        finally:
            temp.unlink(missing_ok=True)
        return installed
