"""Opt-in full CPU regression with Qwen2.5-3B-Instruct, BGE-M3 and both search engines."""
import json
import os
import time
import weakref
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from qdrant_client.http.exceptions import UnexpectedResponse
from sqlalchemy import text

from app import config, db, indexing, indexing_channels, models
from app.main import create_app
from test_indexing_integration import archive_db, seed_document


pytestmark = pytest.mark.skipif(os.getenv("LIBRARIAN_TEST_QWEN_SEARCH") != "1",
                                reason="set LIBRARIAN_TEST_QWEN_SEARCH=1 for the full CPU model test")
REPO = "Qwen/Qwen2.5-3B-Instruct"
REVISION = "aa8e72537993ba99e69dfaafa59ed015b17504d1"


@pytest.fixture
def services(archive_db, monkeypatch):
    # archive_db creates a fresh schema and a unique index prefix on each run.
    for key in ("OPENSEARCH", "QDRANT", "VALKEY"):
        address = os.getenv(f"LIBRARIAN_TEST_{key}_URL")
        if not address:
            pytest.skip(f"set the dedicated LIBRARIAN_TEST_{key}_URL")
        monkeypatch.setenv(f"LIBRARIAN_{key}_URL", address)
    try:
        yield
    finally:
        for name in indexing_channels._vector_collections():
            try:
                indexing_channels._qd().delete_collection(name)
            except UnexpectedResponse:
                if indexing_channels._qd().collection_exists(name):
                    raise
        indexing_channels._os().indices.delete(index=indexing_channels._fulltext_name(), ignore=[404])


def stream_events(response):
    response.raise_for_status()
    events = {}
    for frame in response.text.split("\n\n"):
        lines = frame.splitlines()
        kind = next((line[7:] for line in lines if line.startswith("event: ")), None)
        if kind:
            data = next(line[6:] for line in lines if line.startswith("data: "))
            events.setdefault(kind, []).append(json.loads(data))
    return events


def test_full_qwen_download_preload_probe_and_repeated_search(services, archive_db, monkeypatch):
    torch = pytest.importorskip("torch")
    from transformers import AutoModelForCausalLM
    bge = os.getenv("LIBRARIAN_TEST_BGE_PATH")
    if not bge or not Path(bge).is_dir():
        pytest.skip("set LIBRARIAN_TEST_BGE_PATH to the complete BGE-M3 checkpoint")
    monkeypatch.setenv("LIBRARIAN_DEVICE", "cpu")
    for name in tuple(os.environ):
        if name.startswith(("LIBRARIAN_LLM_", "LIBRARIAN_EMBEDDING_")):
            monkeypatch.delenv(name, raising=False)
    # An explicitly supplied cache is a disposable writable test volume. Pinned
    # snapshots already installed there can be selected without Internet access.
    cache = os.getenv("LIBRARIAN_TEST_QWEN_CACHE", str(archive_db / "models"))
    monkeypatch.setenv("LIBRARIAN_MODEL_CACHE", cache)
    monkeypatch.setenv("LIBRARIAN_SECRET_KEY", "temporary-qwen-search-key")
    monkeypatch.setenv("LIBRARIAN_SETUP_TOKEN", "temporary-qwen-setup")
    monkeypatch.setattr(models, "_loaded", {})
    monkeypatch.setattr(models, "_selected_local", {})
    monkeypatch.setattr(models, "_states", {})
    loads = []
    load = AutoModelForCausalLM.from_pretrained

    def track_load(*args, **kwargs):
        model = load(*args, **kwargs)
        loads.append(weakref.ref(model))
        return model

    monkeypatch.setattr(AutoModelForCausalLM, "from_pretrained", track_load)
    account = {"username": "admin", "password": "temporary-test-password"}
    with TestClient(create_app(background=False)) as client:
        setup = client.post("/api/auth/setup", json={
            **account, "token": "temporary-qwen-setup", "full_name": "Qwen QA"})
        setup.raise_for_status()
        client.headers["X-CSRF-Token"] = setup.json()["csrf_token"]
        url = "/api/admin/models/downloads"
        submitted = client.post(url, json={"repo_id": REPO, "revision": REVISION, "kind": "llm"})
        submitted.raise_for_status()
        job_id = submitted.json()["id"]
        deadline = time.monotonic() + 3600
        while True:
            progress = next(job for job in client.get(url).json()["jobs"] if job["id"] == job_id)
            if progress["status"] in {"ready", "failed"} or time.monotonic() > deadline:
                break
            time.sleep(.5)
        assert progress["status"] == "ready", progress
        assert progress["model"] == f"{REPO}@{REVISION}"
        client.patch("/api/admin/settings", json={
            "models.llm.mode": "local", "models.llm.source": "cache", "models.llm.model": progress["model"],
            "models.llm.timeout_s": 300, "models.llm.use_summarization": False,
            "models.embedding.mode": "local", "models.embedding.source": "file",
            "models.embedding.model": str(Path(bge).resolve()),
        }).raise_for_status()

    with TestClient(create_app(background=True)) as client:
        start = time.monotonic()
        while time.monotonic() - start < 300:
            if loads and models.health("llm", config.settings())["state"] == "ok":
                break
            time.sleep(.2)
        assert len(loads) == 1 and loads[0]() is not None
        assert models.health("llm", config.settings())["state"] == "ok"
        print(f"CPU preload ready in {time.monotonic() - start:.2f}s")
        login = client.post("/api/auth/login", json=account)
        login.raise_for_status()
        client.headers["X-CSRF-Token"] = login.json()["csrf_token"]
        kb, doc, _ = seed_document(archive_db, "Сроки подписания договоров")
        with db.tx() as conn:
            conn.execute(text("UPDATE knowledge_bases SET description=:description WHERE id=:kb"),
                         {"description": "Периодичность подписания договоров: документы и сроки", "kb": kb})
        assert indexing.index_kb(kb)["indexed"] == 1
        probe = client.post("/api/admin/settings/check", json={"target": "llm"})
        assert probe.status_code == 200 and probe.json()["ok"], probe.text
        print(f"Admin probe {probe.json()['details']['latency_ms']} ms")
        for iteration in range(2):
            start = time.monotonic()
            ticket = client.post("/api/search", json={"question": "Как часто проводится подписание договоров?",
                                                       "kb_mode": "AUTO"})
            ticket.raise_for_status()
            events = stream_events(client.get(ticket.json()["stream_url"]))
            assert not events["search.framework"][0]["degraded"]
            assert not events["search.done"][0]["degraded"]
            assert any(hit["document_id"] == str(doc) for block in events["search.block"] for hit in block["findings"])
            print(f"SSE search {iteration + 1} completed in {time.monotonic() - start:.2f}s")
        assert len(loads) == 1 and loads[0]() is not None
