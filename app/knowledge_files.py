"""Read-only source validation and scanning, shared by app and isolated worker."""

import hashlib
import os
import stat
import unicodedata
from contextlib import contextmanager
from pathlib import Path, PurePosixPath


def entry_point():
    return Path(os.getenv("LIBRARIAN_ENTRY_POINT", "/entry"))


def _parts(relative):
    if not isinstance(relative, str) or not relative or "\x00" in relative:
        raise ValueError("Некорректный путь")
    parts = relative.split("/")
    for part in parts:
        normalized = unicodedata.normalize("NFKC", part)
        if normalized in ("", ".", "..") or "/" in normalized or "\\" in normalized or ":" in normalized:
            raise ValueError("Недопустимое имя в пути")
    return parts


def resolve_source_root(source_kind: str, source_path: str) -> Path:
    entry = entry_point()
    if source_kind == "SUBFOLDER":
        if len(_parts(source_path)) != 1:
            raise ValueError("Выберите подпапку первого уровня")
        root = entry.resolve(strict=True)
        path = (root / source_path).resolve(strict=True)
        if path == root or not path.is_relative_to(root):
            raise ValueError("Папка находится за пределами точки входа")
    elif source_kind == "FULL_PATH":
        path = Path(source_path)
        if not path.is_absolute():
            raise ValueError("Укажите абсолютный путь")
        path = path.resolve(strict=True)
        extra = os.getenv("LIBRARIAN_EXTRA_SOURCE_ROOTS", "").split(os.pathsep)
        allowed = [entry] + [Path(item) for item in extra if item and Path(item).is_absolute()]
        if not any(path.is_relative_to(p.resolve()) for p in allowed):
            raise ValueError("Каталог не входит в перечень смонтированных источников")
    else:
        raise ValueError("Неизвестный вид источника")
    if not path.is_dir():
        raise NotADirectoryError(source_path)
    with os.scandir(path):
        pass
    return path


def resolve_source_file(root: Path, relative: str) -> Path:
    parts = _parts(relative)
    path = root
    for part in parts:
        path = path / part
        if path.is_symlink():
            raise ValueError("Символическая ссылка в пути файла")
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(root.resolve(strict=True)) or not resolved.is_file():
        raise ValueError("Ожидается файл в каталоге источника")
    return resolved


def _open_directory(path, flags):
    # Start at the filesystem root. A renamed ancestor must not turn a formerly
    # validated source into a link to a different volume between resolve and open.
    directory = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=directory)
            os.close(directory)
            directory = child
    except BaseException:
        os.close(directory)
        raise
    return directory


@contextmanager
def open_source_file(root: Path, relative: str):
    """Pin parent directories and prevent symlink substitution during Linux reads."""
    parts = _parts(relative)
    if os.open not in os.supports_dir_fd or not hasattr(os, "O_NOFOLLOW"):
        with resolve_source_file(root, relative).open("rb") as stream:
            yield stream
        return
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = _open_directory(root, directory_flags)
    try:
        for part in parts[:-1]:
            child = os.open(part, directory_flags, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("Ожидается обычный файл")
            yield stream
    finally:
        os.close(directory)


def _raise(error):
    raise error


def source_files(root, file_error=None, *, directory_error=_raise):
    for folder, dirs, files in os.walk(root, onerror=directory_error, followlinks=False):
        current = Path(folder)
        dirs[:] = sorted(name for name in dirs if not (current / name).is_symlink())
        for name in sorted(files):
            path = current / name
            relative = path.relative_to(root).as_posix()
            try:
                if not stat.S_ISREG(path.lstat().st_mode):
                    continue
            except OSError as exc:
                if file_error is None:
                    raise
                file_error(relative, exc)
                continue
            yield relative


def scan_source(job: dict) -> dict:
    """Return a complete inventory or fail the scan. An incomplete list must never delete rows."""
    payload = job["payload"]
    source = payload["kb_source"]
    root = resolve_source_root("FULL_PATH" if Path(source).is_absolute() else "SUBFOLDER", source)
    original = root.stat()
    files = []
    read_errors = []

    def file_error(path, exc):
        if isinstance(exc, PermissionError):
            reason = "Нет доступа на чтение файла"
        elif isinstance(exc, ValueError):
            reason = "Некорректное имя или тип файла"
        else:
            reason = "Файл недоступен или изменился во время сканирования"
        read_errors.append({"source_path": path, "message": reason})

    for relative in source_files(root, file_error):
        try:
            with open_source_file(root, relative) as stream:
                before = os.fstat(stream.fileno())
                checksum = hashlib.file_digest(stream, "sha256").hexdigest()
                after = os.fstat(stream.fileno())
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise OSError("Источник изменился во время сканирования")
        except (ValueError, OSError) as exc:
            # This name was positively observed. Keep its previous revision while
            # allowing the rest of the complete directory inventory to reconcile.
            file_error(relative, exc)
            continue
        name = PurePosixPath(relative).name
        fmt = "MD.ZIP" if name.lower().endswith(".md.zip") else PurePosixPath(name).suffix[1:].upper()
        fmt = {"HTM": "HTML", "DJV": "DJVU", "MARKDOWN": "MD"}.get(fmt, fmt)
        files.append(dict(source_path=relative, file_name=name, format=fmt or "UNKNOWN",
                          checksum=checksum, size_bytes=after.st_size))
    if not os.path.samestat(original, root.stat()):
        raise OSError("Источник сменился во время обхода")
    return {"files": files, "read_errors": read_errors} if read_errors else {"files": files}
