from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import sys
import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import config, db, models


def test_warm_local_requests_share_one_checkpoint_until_selection_changes(monkeypatch):
    loads, paths, forwards = [], [], []
    monkeypatch.setattr(models, "_loaded", {})
    monkeypatch.setattr(models, "_selected_local", {})
    monkeypatch.setattr(models, "_states", {})
    selection = {"models.llm.mode": "local", "models.llm.source": "cache", "models.llm.model": "org/a@sha"}
    def local_spec(kind, settings):
        paths.append(settings["models.llm.model"])
        return paths[-1], "cache", "cpu"
    class Tokens(dict):
        def to(self, device):
            assert device == "cpu"
            return self
    class Tokenizer:
        @classmethod
        def from_pretrained(cls, path, **options):
            assert options["local_files_only"] is True
            loads.append(path)
            return cls()
        def __call__(self, text, **options):
            return Tokens(input_ids=[1])
    class Model(Tokenizer):
        def eval(self):
            return self
        def __call__(self, **tokens):
            forwards.append(tokens)
    monkeypatch.setattr(models, "_local_spec", local_spec)
    monkeypatch.setattr(models, "_verified_weight_format", lambda *args: {"use_safetensors": True})
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(inference_mode=nullcontext))
    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace(AutoTokenizer=Tokenizer, AutoModel=Model,
                                                                    AutoModelForCausalLM=Model))

    models.warmup(selection, kinds=("llm",))
    assert models.health("llm", selection)["state"] == "ok"
    with ThreadPoolExecutor(max_workers=5) as pool:
        residents = list(pool.map(lambda _: models._load("llm", selection), range(10)))
    assert all(item is residents[0] for item in residents)
    assert models._load("llm", {**selection, "models.llm.timeout_s": 300}) is residents[0]
    assert paths == ["org/a@sha"]
    assert loads == paths * 2  # One tokenizer and one set of weights.
    assert len(forwards) == 1

    replacement = {**selection, "models.llm.model": "org/b@sha"}
    models.select_runtime("llm", replacement)
    models.warmup(replacement, kinds=("llm",))
    assert models._load("llm", replacement) is not residents[0]
    with pytest.raises(models.ModelUnavailable):
        models._load("llm", selection)
    assert paths == ["org/a@sha", "org/b@sha"]
    assert len(forwards) == 2
    disabled = {**replacement, "models.llm.mode": "off"}
    models.select_runtime("llm", disabled)
    models.warmup(disabled, kinds=("llm",))
    assert "llm" not in models._loaded


def test_lifespan_loads_llm_independently_and_reacts_to_saved_selection(monkeypatch):
    from app import jobs, main

    llm_ready = threading.Event()
    switched = threading.Event()
    embedding_started, release = threading.Event(), threading.Event()
    selection = {"models.llm.mode": "local", "models.llm.model": "org/qwen@sha", "models.embedding.mode": "local"}
    callbacks = []
    monkeypatch.setattr(models, "_selected_local", {})
    monkeypatch.setattr(config, "subscribe", lambda f: callbacks.append(f) or (lambda: None))
    monkeypatch.setattr(config, "settings", lambda conn: dict(selection))
    monkeypatch.setattr(db, "migrate", lambda: None)
    monkeypatch.setattr(db, "tx", nullcontext)
    monkeypatch.setattr(main.model_downloads, "resume", lambda: None)
    monkeypatch.setattr(main.monitor, "start", lambda: None)
    monkeypatch.setattr(main.monitor, "stop", lambda: None)
    monkeypatch.setattr(jobs, "start_scheduler", lambda: SimpleNamespace(stop=lambda: None))
    def warm(settings, *, kinds):
        if kinds == ("embedding",):
            embedding_started.set()
            release.wait(10)
        elif kinds == ("llm",):
            (llm_ready if settings["models.llm.model"] == "org/qwen@sha" else switched).set()
    monkeypatch.setattr(models, "warmup", warm)
    with TestClient(main.create_app()):
        try:
            assert embedding_started.wait(5)
            assert llm_ready.wait(5)
            selection["models.llm.model"] = "org/replacement@sha"
            callbacks[0]({"models.llm.model"}, selection)
            assert switched.wait(5)
        finally:
            release.set()
