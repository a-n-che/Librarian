"""Build a complete source archive and a standalone patch from a previous release."""
import argparse
import ast
import base64
import gzip
import hashlib
import io
import json
import os
import re
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath


VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
RUNTIME = Path(__file__).resolve().parents[1] / "deploy" / "patch_runtime.py"


def version_of(source):
    for expression in ast.parse(source).body:
        if isinstance(expression, ast.Assign) and any(isinstance(item, ast.Name) and item.id == "__version__"
                                                     for item in expression.targets):
            value = ast.literal_eval(expression.value)
            if isinstance(value, str) and VERSION.fullmatch(value):
                return value
    raise ValueError("В app/__init__.py требуется __version__ с номером релиза.")


def source_name(name):
    path = PurePosixPath(name)
    excluded = {"node_modules", "dist", "__pycache__", ".git", ".pytest_cache", "test-results",
                "playwright-report", ".venv", "coverage"}
    if (path.is_absolute() or not path.parts or path.as_posix() != name or ".." in path.parts
            or "\\" in name or ":" in name or any(part in excluded or part.startswith(".qa")
                                                  for part in path.parts)
            or any(part.startswith(".env") and part != ".env.example" for part in path.parts)
            or path.suffix.lower() in {".log", ".pyc", ".pyo", ".bak", ".key", ".pem"}
            or re.match(r"(?:.*/)?librarian-(?:patch-|[0-9].*-src\.tar\.gz$)", name)):
        raise ValueError(f"Путь недопустим для исходного релиза: {name}")
    return name


def read_base(archive):
    files = {}
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            if member.isdir():
                continue
            prefix, separator, name = member.name.partition("/")
            if not separator or not member.isfile() or not prefix.startswith("librarian-"):
                raise ValueError(f"Недопустимый элемент архива: {member.name}")
            name = source_name(name)
            if name in files:
                raise ValueError(f"Дубликат в архиве: {name}")
            files[name] = (tar.extractfile(member).read(), member.mode & 0o777, prefix)
    base = version_of(files["app/__init__.py"][0])
    if any(prefix != f"librarian-{base}" for _, _, prefix in files.values()):
        raise ValueError("Номер версии и префикс путей предыдущего архива различаются.")
    return base, {k: (v[0], v[1]) for k, v in files.items()}


def gzip_bytes(data):
    output = io.BytesIO()
    with gzip.GzipFile(filename="", fileobj=output, mode="wb", mtime=0) as compressed:
        compressed.write(data)
    return output.getvalue()


def source_archive(files, version):
    buffer = io.BytesIO()
    with tarfile.open(mode="w", fileobj=buffer, format=tarfile.PAX_FORMAT) as tar:
        for name, (data, mode) in sorted(files.items()):
            info = tarfile.TarInfo(f"librarian-{version}/{name}")
            info.mode, info.size = mode, len(data)
            tar.addfile(info, io.BytesIO(data))
    return gzip_bytes(buffer.getvalue())


def release_patch(old, new, base, target):
    def record(file):
        if file is None:
            return None
        data, mode = file
        return {"data": base64.b64encode(data).decode("ascii"), "mode": mode}
    changes = {name: [record(old.get(name)), record(new.get(name))]
               for name in sorted(set(old) | set(new)) if old.get(name) != new.get(name)}
    compressed = gzip_bytes(json.dumps({"base": base, "target": target, "files": changes}, ensure_ascii=False,
                                       separators=(",", ":")).encode("utf-8"))
    b64 = base64.b64encode(compressed).decode("ascii")
    code = RUNTIME.read_text(encoding="utf-8")
    code = code.replace('PAYLOAD = b""', f'PAYLOAD = b"{b64}"', 1)
    code = code.replace('PAYLOAD_SHA256 = ""', f'PAYLOAD_SHA256 = "{hashlib.sha256(compressed).hexdigest()}"', 1)
    # This preamble runs with /bin/sh and is a single docstring in Python.
    header = "#!/bin/sh\n''':'\nexec python3 \"$0\" \"$@\"\n':'''\n"
    return (header + code).encode("utf-8")


def publish(path, data, mode):
    fd, temp = tempfile.mkstemp(prefix=".release-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        os.chmod(temp, mode)
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)
    print(hashlib.sha256(data).hexdigest(), path)


def build(base_archive, root, output, added, removed):
    base, old = read_base(base_archive)
    target = version_of((root / "app/__init__.py").read_bytes())
    manifest_name = f"deploy/releases/{target}.json"
    manifest = root / manifest_name
    if manifest.is_file():
        inventory = json.loads(manifest.read_text(encoding="utf-8"))
        if (not isinstance(inventory, dict) or inventory.get("base") != base
                or set(inventory) != {"base", "add", "remove"}
                or any(not isinstance(inventory[key], list)
                       or not all(isinstance(name, str) for name in inventory[key]) for key in ("add", "remove"))):
            raise ValueError(f"Проверьте состав и базовую версию {manifest_name}.")
        added = [*added, *inventory["add"]]
        if manifest_name not in old:
            added.append(manifest_name)
        removed = [*removed, *inventory["remove"]]
    additions, removals = {source_name(n) for n in added}, {source_name(n) for n in removed}
    if removals - old.keys() or additions & old.keys() or additions & removals:
        raise ValueError("Проверьте имена добавляемых и удаляемых файлов относительно предыдущего релиза.")
    files = {}
    for name in sorted((old.keys() | additions) - removals):
        path = root
        for part in PurePosixPath(name).parts:
            path = path / part
            if path.is_symlink():
                raise ValueError(f"Символическая ссылка среди релизных файлов: {name}")
        if not path.is_file():
            raise ValueError(f"Файл отсутствует. При намеренном удалении укажите --remove: {name}")
        mode = old[name][1] if name in old else (0o755 if path.suffix == ".sh" else 0o644)
        files[name] = (path.read_bytes(), mode)
    if version_of(files["app/__init__.py"][0]) != target:
        raise ValueError("Номер версии изменился во время сборки.")
    if tuple(map(int, target.split("."))) <= tuple(map(int, base.split("."))):
        raise ValueError("Номер новой версии должен быть больше номера предыдущей.")
    archive_data = source_archive(files, target)
    patch_data = release_patch(old, files, base, target)
    output.mkdir(parents=True, exist_ok=True)
    publish(output / f"librarian-{target}-src.tar.gz", archive_data, 0o644)
    publish(output / f"librarian-patch-{base}-to-{target}.sh", patch_data, 0o755)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True, help="архив предыдущей версии")
    parser.add_argument("--root", type=Path, default=Path("."), help="каталог новых исходников")
    parser.add_argument("--output", type=Path, default=Path("."), help="каталог двух выходных файлов")
    parser.add_argument("--add", action="append", default=[], metavar="PATH", help="новый файл относительно --root")
    parser.add_argument("--remove", action="append", default=[], metavar="PATH", help="удалённый файл предыдущего релиза")
    try:
        args = parser.parse_args()
        build(args.base, args.root.resolve(), args.output.resolve(), args.add, args.remove)
    except (OSError, ValueError, KeyError, tarfile.TarError) as exc:
        sys.exit(f"Сборка релиза остановлена: {exc}")
