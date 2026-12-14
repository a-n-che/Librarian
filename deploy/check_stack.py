"""Verify a running Compose deployment without changing the database or source documents."""
import argparse
import json
import subprocess
from pathlib import Path
from textwrap import dedent

ROOT = Path(__file__).resolve().parents[1]
SERVICES = {"librarian-app", "librarian-convert", "librarian-index", "postgres", "valkey", "qdrant", "opensearch"}


def output(*args, script=None):
    return subprocess.run(args, text=True, input=script, capture_output=True, check=True, cwd=ROOT).stdout


def check(gpu=False):
    compose = ["docker", "compose"]
    if gpu:
        compose += ["-f", "compose.yml", "-f", "compose.gpu.yml"]
    names = set(output(*compose, "config", "--services").split())
    if names != SERVICES:
        raise RuntimeError(f"Unexpected Compose services: {sorted(names)}")
    protected = []
    model_sources = set()
    for service in sorted(SERVICES):
        ids = output(*compose, "ps", "-q", service).split()
        if not ids:
            raise RuntimeError(f"{service}: service is not running")
        for container in ids:
            health = output("docker", "inspect", "--format", "{{.State.Health.Status}}", container).strip()
            if health != "healthy":
                raise RuntimeError(f"{service}: {health}")
            if service in {"librarian-app", "librarian-index"}:
                mounts = json.loads(output("docker", "inspect", "--format", "{{json .Mounts}}", container))
                cache = next((m for m in mounts if m["Destination"] == "/var/lib/librarian/models"), None)
                if not cache or cache["RW"] != (service == "librarian-app"):
                    raise RuntimeError(f"{service}: incorrect model cache mount or access mode")
                model_sources.add(cache["Source"])
            if service in {"postgres", "qdrant", "opensearch"}:
                addresses = json.loads(output("docker", "inspect", "--format", "{{json .NetworkSettings.Networks}}", container))
                port = {"postgres": 5432, "qdrant": 6333, "opensearch": 9200}[service]
                protected.extend((network["IPAddress"], port) for network in addresses.values())
        print(service, "healthy")
    if len(model_sources) != 1:
        raise RuntimeError("The app and index worker must share the same model cache")
    # Prove an actual write by the app UID and read from the read-only worker mount.
    write_marker = """
        import os, pathlib, tempfile
        assert os.getuid() == 10001
        with tempfile.NamedTemporaryFile(dir=os.environ["LIBRARIAN_MODEL_CACHE"], prefix=".volume-check-",
                                         delete=False) as marker:
            marker.write(b"librarian model cache")
            print(pathlib.Path(marker.name).name)
    """
    read_marker = """
        import os, pathlib, sys
        assert os.getuid() == 10001
        path = pathlib.Path(os.environ["LIBRARIAN_MODEL_CACHE"]) / sys.argv[1]
        assert path.read_bytes() == b"librarian model cache"
    """
    marker = output(*compose, "exec", "-T", "librarian-app", "python", "-", script=dedent(write_marker)).strip()
    if Path(marker).name != marker or not marker.startswith(".volume-check-"):
        raise RuntimeError("Unexpected model cache probe name")
    try:
        output(*compose, "exec", "-T", "librarian-index", "python", "-", marker, script=dedent(read_marker))
    finally:
        output(*compose, "exec", "-T", "librarian-app", "python", "-c",
               "import os,pathlib,sys; (pathlib.Path(os.environ['LIBRARIAN_MODEL_CACHE'])/sys.argv[1]).unlink()", marker)
    internal = """
        from urllib.error import HTTPError
        from urllib.request import urlopen
        assert urlopen("http://localhost:8001/health", timeout=10).status == 200
        assert urlopen("http://localhost:8000/", timeout=10).status == 200
        try:
            urlopen("http://localhost:8000/health", timeout=10)
        except HTTPError as exc:
            assert exc.code == 404
        else:
            raise RuntimeError("Internal health route is exposed")
        from pathlib import Path
        from time import monotonic, sleep
        from sqlalchemy import text
        from app import db
        from app.config import settings
        from app.models import local_path
        deadline = monotonic() + 60
        while True:
            with db.tx() as conn:
                ready = conn.scalar(text("SELECT to_regclass('public.audit_log') IS NOT NULL"))
                if ready:
                    role, superuser, audit_update = conn.execute(text(
                        "SELECT current_user, rolsuper, has_table_privilege(current_user,'public.audit_log','UPDATE') "
                        "FROM pg_roles WHERE rolname=current_user"
                    )).one()
                    assert role == "librarian_runtime" and not superuser and not audit_update
                    break
            if monotonic() >= deadline:
                raise RuntimeError("Database migration did not finish")
            sleep(1)
        active = settings()
        for kind in ("embedding", "llm"):
            if active[f"models.{kind}.mode"] == "local":
                folder = Path(local_path(kind, active))
                assert (folder / "config.json").is_file(), f"Missing local {kind} configuration"
                assert any(folder.glob("*.safetensors")) or any(folder.glob("*.bin")), f"Missing local {kind} weights"
    """
    output(*compose, "exec", "-T", "librarian-app", "python", "-", script=dedent(internal))
    converter = """
        import os, socket, subprocess, sys
        from pathlib import Path
        from shutil import which
        for binary in ("ddjvu", "pandoc", "gs", "pdfinfo", "pdftotext", "pdfimages", "tesseract", "/opt/ocr/bin/ocrmypdf", "/opt/docling/bin/python"):
            assert which(binary), binary
        for command in (["pandoc", "--version"], ["/opt/ocr/bin/ocrmypdf", "--version"],
                        ["/opt/docling/bin/python", "-c", "from docling.document_converter import DocumentConverter"]):
            subprocess.run(command, check=True, timeout=90, stdout=subprocess.DEVNULL)
        mounts = {f[4]: f[5].split(",") for line in Path("/proc/self/mountinfo").read_text().splitlines() if (f := line.split())}
        assert "ro" in mounts["/entry"] and "rw" in mounts["/results"]
        assert os.access("/results", os.W_OK)
        assert list(Path("/opt/docling-models").rglob("*.safetensors"))
        for i in range(1, len(sys.argv), 2):
            try:
                connection = socket.create_connection((sys.argv[i], int(sys.argv[i+1])), timeout=2)
            except OSError:
                continue
            connection.close()
            raise RuntimeError("Converter can reach a protected database")
    """
    addresses = [str(part) for host_and_port in protected for part in host_and_port]
    output(*compose, "exec", "-T", "librarian-convert", "python", "-", *addresses, script=dedent(converter))
    print("Public/internal HTTP, packaged models, converter tools, mounts and isolation verified.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gpu", action="store_true", help="include compose.gpu.yml")
    args = parser.parse_args()
    try:
        check(args.gpu)
    except subprocess.CalledProcessError as exc:
        raise SystemExit(exc.stderr or f"Command failed with status {exc.returncode}") from exc
