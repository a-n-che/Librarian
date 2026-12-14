"""Runtime embedded in the standalone release patch by scripts/build_release.py."""
import argparse
import base64
import contextlib
import gzip
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath


PAYLOAD = b""
PAYLOAD_SHA256 = ""


def release_data():
    compressed = base64.b64decode(PAYLOAD)
    if hashlib.sha256(compressed).hexdigest() != PAYLOAD_SHA256:
        raise ValueError("Повреждён патч. Сверьте SHA-256 скачанного файла.")
    return json.loads(gzip.decompress(compressed))


def file_path(root, name):
    relative = PurePosixPath(name)
    if (not relative.parts or relative.as_posix() != name or relative.is_absolute()
            or ".." in relative.parts or "\\" in name or ":" in name
            or any(part == ".git" or (part.startswith(".env") and part != ".env.example")
                   for part in relative.parts)):
        raise ValueError(f"Недопустимый путь в релизе: {name}")
    path = root
    for part in relative.parts:
        if path.exists() and not path.is_dir():
            raise ValueError(f"Путь занят локальным файлом: {path}")
        path = path / part
        if path.is_symlink():
            raise ValueError(f"Символическая ссылка в пути: {name}")
    return path


def contents(entry):
    return base64.b64decode(entry["data"]) if entry is not None else None


def with_local_http_port(current, known, desired):
    """Carry a local ports line only if it is the sole difference and upstream retained it."""
    if current is None or known is None or desired is None:
        return None
    def port_line(data):
        lines = [line for line in data.splitlines(keepends=True) if line.lstrip().startswith(b"ports:")]
        return lines[0] if len(lines) == 1 else None
    local, stock = port_line(current), port_line(known)
    if local and stock and stock == port_line(desired) and current.replace(local, stock, 1) == known:
        return desired.replace(stock, local, 1)
    return None


def get_plan(root, changes, rollback):
    plan, conflicts = [], []
    for name, versions in changes.items():
        path = file_path(root, name)
        if path.exists() and not path.is_file():
            conflicts.append(name)
            continue
        current = path.read_bytes() if path.is_file() else None
        old, new = reversed(versions) if rollback else versions
        before, after = contents(old), contents(new)
        if current == after:
            continue
        if current != before:
            if name == "compose.yml":
                if with_local_http_port(current, after, before) is not None:
                    continue
                merged = with_local_http_port(current, before, after)
                if merged is not None:
                    after = merged
                else:
                    conflicts.append(name)
                    continue
            else:
                conflicts.append(name)
                continue
        plan.append((name, path, current, after, new["mode"] if new else None))
    if conflicts:
        raise ValueError("Обнаружены локальные изменения. Сохраните их и совместите с релизом:\n  "
                         + "\n  ".join(conflicts))
    return plan


def apply_files(plan):
    for name, path, expected, desired, new_mode in plan:
        if path.is_symlink() or (path.read_bytes() if path.exists() else None) != expected:
            raise ValueError(f"Файл изменился после проверки: {name}. Повторите проверку.")
        if desired is None:
            path.unlink()
        else:
            previous = path.stat() if path.exists() else None
            mode = stat.S_IMODE(previous.st_mode) & 0o777 if previous else new_mode
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix=".librarian-patch-", dir=path.parent)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(desired)
                    stream.flush()
                    os.fsync(stream.fileno())
                if previous and os.name == "posix" and os.geteuid() == 0:
                    os.chown(temporary, previous.st_uid, previous.st_gid)
                os.chmod(temporary, mode)
                os.replace(temporary, path)
            finally:
                Path(temporary).unlink(missing_ok=True)
        print(f"  {name}", flush=True)


@contextlib.contextmanager
def project_lock(root):
    if os.name == "nt":
        # A named mutex disappears when the last process closes its handle.
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        kernel.CreateMutexW.restype = wintypes.HANDLE
        kernel.ReleaseMutex.argtypes = kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        lock_id = hashlib.sha256(os.fsencode(os.path.normcase(str(root)))).hexdigest()
        handle = kernel.CreateMutexW(None, True, "Local\\librarian-patch-" + lock_id)
        error = ctypes.get_last_error()
        if not handle:
            raise ctypes.WinError(error)
        try:
            if error == 183:  # ERROR_ALREADY_EXISTS
                raise BlockingIOError("Другой процесс уже проверяет или обновляет этот проект.")
            yield
        finally:
            if error != 183:
                kernel.ReleaseMutex(handle)
            kernel.CloseHandle(handle)
        return
    import fcntl
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def compose(root, *args, capture=False):
    return subprocess.run(["docker", "compose", *args], cwd=root, check=True, text=True,
                          stdout=subprocess.PIPE if capture else None)


def check_stack_exists(root):
    compose(root, "config", "--quiet")
    if not compose(root, "ps", "--all", "--quiet", "librarian-app", capture=True).stdout.strip():
        raise ValueError("В выбранном проекте Compose отсутствует контейнер librarian-app. "
                         "Проверьте имя проекта и конфигурацию Docker.")


def run(args):
    data = release_data()
    root = Path.cwd().resolve()
    if not file_path(root, "app/__init__.py").is_file() or not file_path(root, "compose.yml").is_file():
        raise ValueError("Запустите патч из каталога установленного проекта (обычно /opt/librarian).")
    source, target = (data["target"], data["base"]) if args.rollback else (data["base"], data["target"])
    print(f"{root}: {source} -> {target}", flush=True)
    with project_lock(root):
        plan = get_plan(root, data["files"], args.rollback)
        print(f"Файлов к изменению: {len(plan)}.", flush=True)
        if args.check:
            for name, *_ in plan:
                print(f"  {name}")
            return
        if not args.files_only:
            if not (root / ".env").is_file():
                raise ValueError("Требуется .env действующей установки.")
            if not args.rollback:
                check_stack_exists(root)
        apply_files(plan)
        if args.files_only:
            print(f"Исходники версии {target} готовы.")
            return
        # The failed candidate Compose config may itself need to be rolled back.
        # Recheck the project in the target configuration before rebuilding.
        if args.rollback or any(name.startswith("compose.") and name.endswith((".yml", ".yaml"))
                                for name, *_ in plan):
            check_stack_exists(root)
        compose(root, "build")
        compose(root, "up", "-d", "--wait", "--wait-timeout", "600")
        compose(root, "exec", "-T", "librarian-app", "python", "-c",
                "import sys; from app import __version__; print(__version__); "
                "sys.exit(0 if __version__ == sys.argv[1] else 1)", target)
        print(f"Контейнер приложения работает на версии {target}.")


if __name__ == "__main__":
    # Console redirection can select a legacy Windows code page. A path or
    # operator message that cannot be represented must not abort deployment.
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(description="Обновление исходников и контейнеров Библиотекаря в текущем каталоге.")
    parser.add_argument("--check", action="store_true", help="проверить файлы и вывести список изменений")
    parser.add_argument("--files-only", action="store_true", help="обновить только исходники")
    parser.add_argument("--rollback", action="store_true", help="вернуть предыдущую версию этого релиза")
    try:
        run(parser.parse_args())
    except KeyboardInterrupt:
        sys.exit("Операция прервана. Повторите ту же команду или запустите патч с --rollback.")
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Патч остановлен: {exc}")
