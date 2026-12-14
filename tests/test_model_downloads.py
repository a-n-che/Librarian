from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import config, identity, model_downloads as downloads, model_migration, models
from app.errors import AppError
from app.indexing_channels import _vector_name
from app.knowledge_pipeline import REINDEX_KEYS
from app.main import create_app


URL = "/api/admin/models/downloads"
SHA = "c" * 40


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("LIBRARIAN_MODEL_CACHE", str(tmp_path))
    monkeypatch.setattr(identity, "principal", lambda req: SimpleNamespace(
        kind="user" if req.headers.get("role") else "anonymous", role=req.headers.get("role")))
    return TestClient(create_app(background=False), headers={"role": "ADMIN"})


def job_state(client, status):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        result = client.get(URL)
        assert result.status_code == 200, result.text
        for job in result.json()["jobs"]:
            if job["status"] == status:
                return job
        time.sleep(.02)
    pytest.fail(f"Download did not reach {status}")


def test_admin_only_and_invalid_input(server):
    body = {"repo_id": "owner/encoder", "kind": "embedding"}
    for role, code in (("USER", 403), ("", 401)):
        assert server.get(URL, headers={"role": role}).status_code == code
        assert server.post(URL, json=body, headers={"role": role}).status_code == code
    assert server.post(URL, json={**body, "repo_id": "../owner/name"}).status_code == 422
    assert server.get(URL).json() == {"jobs": [], "installed": []}


def test_background_progress_duplicate_failure_and_explicit_selection(server, monkeypatch):
    started, release = threading.Event(), threading.Event()
    installed = []
    manifest = {"repo_id": "owner/encoder", "revision": SHA, "size_bytes": 20, "kinds": ["embedding"],
                "path": "/private/test/path", "files": []}
    def fetch(repo, revision, progress, *, required_kind):
        assert required_kind == "embedding"
        progress(9, 20)
        started.set()
        assert release.wait(5)
        if repo != manifest["repo_id"]:
            raise ValueError("HF_ERROR signed-secret")
        installed.append(manifest)
        return manifest
    monkeypatch.setattr(downloads.storage, "fetch", fetch)
    monkeypatch.setattr(downloads.storage, "list_installed", lambda: installed)
    selection = config.defaults()
    old = deepcopy(selection)
    body = {"repo_id": manifest["repo_id"], "kind": "embedding"}
    queued = server.post(URL, json=body)
    assert queued.status_code == 202
    try:
        assert started.wait(3)
        current = job_state(server, "downloading")
        assert current["downloaded_bytes"] == 9 and current["total_bytes"] == 20
        assert server.post(URL, json=body).json()["id"] == queued.json()["id"]
        assert server.post(URL, json={**body, "repo_id": "another/encoder"}).status_code == 409
    finally:
        release.set()
    completed = job_state(server, "ready")
    assert completed["model"] == "owner/encoder@" + SHA
    assert "path" not in server.get(URL).json()["installed"][0]
    assert server.post(URL, json={**body, "repo_id": "another/encoder"}).status_code == 202
    failed = job_state(server, "failed")
    assert "signed-secret" not in str(failed)
    assert server.get(URL).json()["installed"][0]["model"] == completed["model"]
    assert config.defaults() == old
    selection.update({"models.embedding.source": "cache", "models.embedding.model": completed["model"]})
    monkeypatch.setattr(downloads.storage, "get_manifest", lambda repo, rev: manifest)
    config.validate(selection, {"models.embedding.model": completed["model"]})
    assert models.local_path("embedding", selection) == manifest["path"]
    assert {"models.embedding.source", "models.embedding.model"} <= REINDEX_KEYS
    assert _vector_name(selection, 32) != _vector_name(old, 32)
    wrong = {**selection, "models.llm.source": "cache", "models.llm.model": completed["model"]}
    with pytest.raises(AppError) as exc:
        config.validate(wrong, {"models.llm.source": "cache"})
    assert exc.value.code == "MODEL_NOT_INSTALLED"


def test_resume_reads_a_pending_job_and_reuses_immutable_version(server, monkeypatch):
    original_start = downloads._start
    monkeypatch.setattr(downloads, "_start", lambda kind: None)
    payload = {"kind": "llm", "repo_id": "owner/chat", "revision": SHA}
    queued = server.post(URL, json=payload).json()
    assert queued["status"] == "queued"
    calls = []
    def fetch(repo, revision, progress, *, required_kind):
        calls.append((repo, revision))
        return dict(repo_id=repo, revision=revision, kinds=[required_kind], size_bytes=10)
    monkeypatch.setattr(downloads.storage, "fetch", fetch)
    monkeypatch.setattr(downloads, "_start", original_start)
    downloads.resume()
    assert job_state(server, "ready")["id"] == queued["id"]
    downloads.resume()
    assert calls == [(payload["repo_id"], SHA)]


@pytest.mark.parametrize("status,expected", [(401, "отказал в доступе"), (403, "отказал в доступе"),
                                             (404, "не нашёл"), (None, "доступность сервиса")])
def test_provider_failure_has_actionable_sanitized_status(server, monkeypatch, status, expected):
    def denied(*args, **kwargs):
        raise downloads.storage.HubDownloadError(status) from ValueError("credentials-never-exposed")
    monkeypatch.setattr(downloads.storage, "fetch", denied)
    result = server.post(URL, json={"kind": "embedding", "repo_id": "private/encoder"})
    assert result.status_code == 202
    job = job_state(server, "failed")
    assert expected in job["error"] and "credentials-never-exposed" not in str(job)


def test_status_can_finish_while_an_admin_has_a_read_handle(server, monkeypatch):
    monkeypatch.setattr(downloads, "_start", lambda _kind: None)
    queued = server.post(URL, json={"kind": "embedding", "repo_id": "owner/encoder"}).json()
    status_path = downloads._status_dir() / "embedding.json"
    opened, release, finishing = threading.Event(), threading.Event(), threading.Event()
    original = Path.read_text
    def hold_read(path, *args, **kwargs):
        if path == status_path and not opened.is_set():
            with path.open("r", encoding="utf8") as status_file:
                opened.set()
                assert release.wait(5)
                return status_file.read()
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "read_text", hold_read)
    def finish():
        finishing.set()
        downloads._save({**queued, "status": "failed", "error": "Проверочная ошибка"})
    with ThreadPoolExecutor(max_workers=2) as pool:
        reader = pool.submit(server.get, URL)
        try:
            assert opened.wait(3)
            writer = pool.submit(finish)
            assert finishing.wait(3)
            with pytest.raises(TimeoutError):
                writer.result(timeout=.15)
        finally:
            release.set()
        assert reader.result().json()["jobs"][0]["status"] == "queued"
        writer.result(timeout=3)
    assert server.get(URL).json()["jobs"][0]["status"] == "failed"


def test_legacy_migration_keeps_same_namespace_and_works_offline(tmp_path, monkeypatch):
    hub = pytest.importorskip("huggingface_hub")
    monkeypatch.setenv("LIBRARIAN_MODEL_CACHE", str(tmp_path))
    manifest = dict(repo_id="owner/encoder", revision=SHA, kinds=["embedding"], path=str(tmp_path / "checked"))
    monkeypatch.setattr(downloads.storage, "fetch", lambda repo, revision, required_kind: manifest)
    monkeypatch.setattr(downloads.storage, "get_manifest", lambda repo, revision: manifest)
    assert model_migration.prepare(manifest["repo_id"], SHA) == manifest
    monkeypatch.setattr(hub, "snapshot_download", lambda *a, **kw: pytest.fail("Unexpected HF call"))
    values = {**config.defaults(), "models.embedding.source": "network", "models.embedding.model": manifest["repo_id"]}
    assert models.local_path("embedding", values) == manifest["path"]
    with pytest.raises(ValueError):
        model_migration.prepare(manifest["repo_id"], "f" * 40)
    assert model_migration.pinned(manifest["repo_id"]) == manifest
