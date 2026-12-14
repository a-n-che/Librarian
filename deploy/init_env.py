"""Create .env once for the current Compose project. Never print generated secrets."""
import argparse
import os
import re
import secrets
import tempfile
from pathlib import Path


def migrate_model_settings(path):
    """Convert the previous installer's model overrides to initial database values."""
    if path.is_symlink() or not path.is_file():
        raise ValueError("Для переноса нужен обычный файл .env в каталоге проекта.")
    original = path.read_bytes()
    # The installer emits single-line NAME=value records. Keep values and line
    # endings verbatim, including credentials quoted for Docker Compose.
    old_key = re.compile(rb"^LIBRARIAN_((?:LLM|EMBEDDING)_(?:MODE|URL|MODEL|API_KEY))(?==)", re.M)
    for field in old_key.findall(original):
        if re.search(rb"^LIBRARIAN_INITIAL_" + field + rb"=", original, re.M):
            raise ValueError("В .env одновременно заданы начальное и принудительное значения одного поля.")
    updated, count = old_key.subn(rb"LIBRARIAN_INITIAL_\1", original)
    if not count:
        return 0
    backup = path.with_name(".env.before-model-settings")
    # Never overwrite a previous recovery copy. A failed migration can be
    # retried while the original and its backup still agree.
    try:
        fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if backup.is_symlink() or backup.read_bytes() != original:
            raise ValueError("Сохраните существующую резервную копию .env.before-model-settings отдельно.")
    else:
        with os.fdopen(fd, "wb") as stream:
            stream.write(original)
            stream.flush()
            os.fsync(stream.fileno())
    fd, temp = tempfile.mkstemp(prefix=".env.install-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(updated)
            stream.flush()
            os.fsync(stream.fileno())
        if path.read_bytes() != original:
            raise ValueError("Во время переноса файл .env изменился. Повторите проверку.")
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)
    return count


def upgrade_existing(path):
    # An explicitly requested upgrade on the Linux Compose host. Serialize readers
    # and append missing keys; do not reserialize the administrator's configuration.
    import fcntl

    with path.open("r+", encoding="utf-8", newline="") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        old = stream.read()
        values = {}
        for line in old.splitlines():
            key, separator, value = line.partition("=")
            if separator:
                values[key.strip()] = value.strip()
        missing = [key for key in ("PG_MIGRATOR_PASSWORD", "PG_RUNTIME_PASSWORD")
                   if values.get(key, "") in {"", "''", '""'}]
        if missing:
            if old and not old.endswith("\n"):
                stream.write("\n")
            stream.write("".join(f"{key}={secrets.token_hex(32)}\n" for key in missing))
        print(f"Added {len(missing)} missing PostgreSQL role credentials.")


def dotenv_value(value):
    """Quote a literal, single-line value for Compose's dotenv parser."""
    if any(char in value for char in "\x00\r\n"):
        raise ValueError("Значение .env должно занимать одну строку.")
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "$$")
    return '"' + escaped + '"'


def create_env(project, entry, model_options=None):
    """Publish a complete, private configuration without replacing an existing file."""
    entry = entry.expanduser().resolve()
    if not entry.is_dir():
        raise ValueError("Укажите существующий каталог с документами.")
    processors = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else (os.cpu_count() or 1)
    lines = [
        f"LIBRARIAN_ENTRY_HOST={dotenv_value(entry.as_posix())}",
        "LIBRARIAN_HTTP_PORT=8000",
        f"LIBRARIAN_CONVERT_CPUS={min(processors, 4)}",
        f"LIBRARIAN_SECRET_KEY={secrets.token_hex(32)}",
        f"LIBRARIAN_SETUP_TOKEN={secrets.token_urlsafe(32)}",
        f"POSTGRES_PASSWORD={secrets.token_hex(32)}",
        f"PG_MIGRATOR_PASSWORD={secrets.token_hex(32)}",
        f"PG_RUNTIME_PASSWORD={secrets.token_hex(32)}",
        f"VALKEY_PASSWORD={secrets.token_hex(32)}",
    ]
    for name, value in (model_options or {}).items():
        if not name.startswith(("LIBRARIAN_INITIAL_LLM_", "LIBRARIAN_INITIAL_EMBEDDING_",
                                "LIBRARIAN_LLM_", "LIBRARIAN_EMBEDDING_", "LIBRARIAN_BUNDLE_")) or not all(
                char in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_" for char in name):
            raise ValueError("Некорректный ключ настройки моделей.")
        lines.append(f"{name}={dotenv_value(value)}")
    path = project / ".env"
    fd, temp = tempfile.mkstemp(prefix=".env.install-", dir=project)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            if os.name == "posix":
                os.fchmod(stream.fileno(), 0o600)
            stream.write("\n".join(lines) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        if os.name == "nt":
            # Windows rename is atomic and refuses to replace an existing target.
            os.rename(temp, path)
        else:
            os.link(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("entry", nargs="?", type=Path, help="existing host directory of source documents")
    updates = parser.add_mutually_exclusive_group()
    updates.add_argument("--upgrade-existing", action="store_true", help="Linux: add missing PostgreSQL role passwords to an existing .env")
    updates.add_argument("--migrate-model-settings", action="store_true",
                         help="Convert model settings from the previous installer into editable initial values, saving a backup")
    args = parser.parse_args()
    project = Path(__file__).resolve().parents[1]
    if args.migrate_model_settings:
        if args.entry:
            parser.error("--migrate-model-settings takes no directory argument")
        try:
            count = migrate_model_settings(project / ".env")
        except (OSError, ValueError) as exc:
            parser.exit(1, f"{exc}\n")
        print(f"Перенесено настроек моделей: {count}.")
        return
    if args.upgrade_existing:
        if os.name != "posix" or args.entry or not (project / ".env").is_file():
            parser.error("--upgrade-existing requires an existing .env on Linux and no directory argument")
        upgrade_existing(project / ".env")
        return
    if args.entry is None:
        parser.error("provide the source directory")
    try:
        create_env(project, args.entry)
    except FileExistsError:
        parser.exit(1, ".env already exists; existing credentials were preserved.\n")
    except ValueError as exc:
        parser.error(str(exc))
    print("Created .env. Use LIBRARIAN_SETUP_TOKEN from this file for initial setup.")


if __name__ == "__main__":
    main()
