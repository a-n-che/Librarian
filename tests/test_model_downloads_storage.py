"""Verified snapshot publication using tiny local HF fixtures and an optional public smoke."""
from concurrent.futures import ThreadPoolExecutor
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import threading
import time
from types import SimpleNamespace

import pytest

from app import model_downloads_storage as storage


def test_verifying_download_keeps_live_tensor_allocations_on_cpu():
    torch = pytest.importorskip("torch")
    entered, release = threading.Event(), threading.Event()
    class Config:
        pass
    class Model(torch.nn.Module):
        base_model_prefix = "model"
        def __init__(self):
            super().__init__()
            self.weight = torch.nn.Parameter(torch.zeros(3))
        def tie_weights(self):
            pass
    class Factory:
        _model_mapping = {Config: Model}
        @classmethod
        def from_config(cls, config, **options):
            model = Model()
            assert model.weight.device.type == "meta"
            entered.set()
            assert release.wait(10)
            return model
    with ThreadPoolExecutor(max_workers=1) as pool:
        check = pool.submit(storage._matches, Factory, Config(), {"weight": (3,)})
        try:
            assert entered.wait(5)
            assert torch.zeros(2).tolist() == [0, 0]
        finally:
            release.set()
        assert check.result()


class Hub:
    repo = "test/tiny-encoder"

    def __init__(self, source, monkeypatch):
        hub = pytest.importorskip("huggingface_hub")
        self.source = source
        self.sha = "a" * 40
        self.tag = "feature-extraction"
        self.calls = []
        self.metadata_calls = 0
        self.slow_file = None
        self.credential = False
        self.origins = []
        self.model_info = self.info
        monkeypatch.delenv("LIBRARIAN_HF_TOKEN", raising=False)
        monkeypatch.setattr(hub, "HfApi", self.api)
        monkeypatch.setattr(hub, "hf_hub_download", self.download)

    def api(self, *, endpoint, token):
        assert token == self.credential
        self.origins.append(("metadata", endpoint))
        return self

    def info(self, repo_id, *, revision, files_metadata, timeout, token):
        assert repo_id == self.repo and files_metadata and timeout and token == self.credential
        self.metadata_calls += 1
        result = []
        for file in self.source.rglob("*"):
            if not file.is_file():
                continue
            data = file.read_bytes()
            lfs = (SimpleNamespace(sha256=hashlib.sha256(data).hexdigest()) if file.suffix in
                   {".bin", ".safetensors"} else None)
            blob = hashlib.sha1(f"blob {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest()
            result.append(SimpleNamespace(rfilename=file.relative_to(self.source).as_posix(), size=len(data),
                                          lfs=lfs, blob_id=blob))
        return SimpleNamespace(sha=self.sha, siblings=result, pipeline_tag=self.tag)

    def download(self, *, repo_id, filename, revision, local_dir, etag_timeout, token, endpoint):
        assert repo_id == self.repo and revision == self.sha and etag_timeout and token == self.credential
        self.origins.append(("file", endpoint))
        self.calls.append(filename)
        dest = local_dir / filename
        dest.parent.mkdir(parents=True, exist_ok=True)
        if self.slow_file == filename:
            partial = dest.with_suffix(".incomplete")
            partial.write_bytes(b"x" * 51)
            time.sleep(1.0)
            partial.unlink()
        shutil.copyfile(self.source / filename, dest)
        return dest


@pytest.fixture
def hub(tmp_path, monkeypatch):
    tf = pytest.importorskip("transformers")
    pytest.importorskip("torch")
    source = tmp_path / "source"
    source.mkdir()
    vocab = source / "vocab.txt"
    vocab.write_text("[PAD]\n[UNK]\n[CLS]\n[SEP]\n[MASK]\nпоиск\nакт", "utf-8")
    tokenizer = tf.BertTokenizerFast(vocab_file=str(vocab))
    tokenizer.save_pretrained(source)
    config = tf.BertConfig(vocab_size=7, num_hidden_layers=1, num_attention_heads=2, hidden_size=8,
                           intermediate_size=16, max_position_embeddings=64)
    tf.BertModel(config).save_pretrained(source, safe_serialization=True, max_shard_size="2KB")
    (source / "modeling_custom.py").write_text("# excluded", "utf-8")
    (source / "pytorch_model.bin").write_bytes(b"excluded")
    monkeypatch.setenv("LIBRARIAN_MODEL_CACHE", str(tmp_path / "cache"))
    return Hub(source, monkeypatch)


def test_atomic_download_shards_and_offline_use(hub):
    from transformers import AutoModel, AutoTokenizer

    hub.slow_file = "config.json"
    progress = []
    installed = storage.fetch(hub.repo, progress=lambda n, total: progress.append((n, total)),
                              required_kind="embedding")
    assert installed["revision"] == hub.sha and installed["kinds"] == ["embedding"]
    assert len([n for n in hub.calls if n.endswith(".safetensors")]) > 1
    assert {"modeling_custom.py", "pytorch_model.bin"}.isdisjoint(hub.calls)
    assert 51 in [n for n, total in progress]  # intermediate bytes before config.json completed
    assert progress == sorted(progress) and progress[-1] == (installed["size_bytes"],) * 2
    assert storage.list_installed() == [installed]
    path = storage.resolve(hub.repo)
    assert path == installed["path"] == storage.resolve(hub.repo, hub.sha)
    tokens = AutoTokenizer.from_pretrained(path, local_files_only=True)("поиск", return_tensors="pt")
    assert AutoModel.from_pretrained(path, local_files_only=True)(**tokens).last_hidden_state.shape[-1] == 8
    assert storage.fetch(hub.repo, hub.sha, required_kind="embedding") == installed and hub.metadata_calls == 1
    with pytest.raises(ValueError, match="роль"):
        storage.fetch(hub.repo, hub.sha, required_kind="llm")
    assert not any(t.name == "hf-transfer-progress" for t in threading.enumerate())


@pytest.mark.parametrize("problem", ["missing_shard", "wrong_shape", "wrong_role", "pooling", "external_vocab"])
def test_bad_revision_cannot_replace_installed_model(hub, problem):
    installed = storage.fetch(hub.repo)
    hub.sha = "b" * 40
    role = "embedding"
    index = hub.source / "model.safetensors.index.json"
    if problem == "missing_shard":
        next(hub.source.glob("*.safetensors")).unlink()
    elif problem == "wrong_shape":
        import numpy as np
        from safetensors.numpy import save_file
        index.unlink()
        save_file({"meaningless": np.ones((3, 4))}, hub.source / "model.safetensors")
    elif problem == "wrong_role":
        role = "llm"
    elif problem == "pooling":
        (hub.source / "modules.json").write_text(json.dumps([{"type": "sentence_transformers.models.Dense",
                                                              "path": "2_Dense"}]), "utf-8")
    else:
        tok = hub.source / "tokenizer_config.json"
        data = json.loads(tok.read_text("utf-8"))
        tok.write_text(json.dumps({**data, "vocab_file": "../external.txt"}), "utf-8")
    with pytest.raises(ValueError):
        storage.fetch(hub.repo, required_kind=role)
    assert storage.get_manifest(hub.repo) == installed == storage.list_installed()[0]
    with pytest.raises(FileNotFoundError):
        storage.resolve(hub.repo, hub.sha)
    assert not list(Path(installed["path"]).parent.glob(".stage-*"))


def test_concurrent_installs_publish_only_one_copy(hub):
    with ThreadPoolExecutor(max_workers=2) as executor:
        installs = list(executor.map(lambda _: storage.fetch(hub.repo, revision="topic/a"), range(2)))
    assert installs[0] == installs[1] == storage.get_manifest(hub.repo, "topic/a")
    assert len(hub.calls) == len(set(hub.calls))
    assert len(storage.list_installed()) == 1
    with pytest.raises(FileNotFoundError):
        storage.resolve(hub.repo)


def test_restart_discards_incomplete_stage_and_preserves_published_copy(hub):
    installed = storage.fetch(hub.repo)
    stage = Path(installed["path"]).parent / ".stage-interrupted"
    stage.mkdir()
    (stage / "partial.incomplete").write_bytes(b"half")
    assert storage.list_installed() == [installed]
    assert storage.fetch(hub.repo, hub.sha) == installed
    assert not stage.exists()


def test_hub_credentials_are_explicit_and_errors_do_not_echo_them(hub, monkeypatch):
    monkeypatch.setenv("HF_TOKEN", "ambient-test-token")
    storage.fetch(hub.repo)
    hub.sha = "b" * 40
    hub.credential = "test-authorization-value"
    monkeypatch.setenv("LIBRARIAN_HF_TOKEN", hub.credential)
    assert storage.fetch(hub.repo)["revision"] == hub.sha
    def fail(**kwargs):
        error = RuntimeError("provider echo " + kwargs["token"])
        error.response = SimpleNamespace(status_code=403)
        raise error
    hub.model_info = fail
    with pytest.raises(storage.HubDownloadError, match="Hugging Face") as error:
        storage.fetch(hub.repo)
    assert hub.credential not in str(error.value) and error.value.status_code == 403


def test_credentials_pin_metadata_and_downloads_to_official_hub(hub, monkeypatch):
    monkeypatch.setenv("HF_ENDPOINT", "https://mirror.example.invalid")
    storage.fetch(hub.repo)
    assert set(hub.origins) == {("metadata", None), ("file", None)}
    hub.origins.clear()
    hub.sha = "b" * 40
    hub.credential = "test-hub-token"
    monkeypatch.setenv("LIBRARIAN_HF_TOKEN", hub.credential)
    storage.fetch(hub.repo)
    assert set(hub.origins) == {("metadata", "https://huggingface.co"), ("file", "https://huggingface.co")}


def test_disk_full_is_not_a_remote_error():
    def no_space():
        raise OSError(errno.ENOSPC, "full")
    with pytest.raises(OSError) as error:
        storage._hub_call(no_space)
    assert error.value.errno == errno.ENOSPC


def test_causal_checkpoint_and_pooling_role(hub):
    from transformers import AutoTokenizer, Qwen2Config, Qwen2ForCausalLM

    for path in hub.source.glob("*.safetensors*"):
        path.unlink()
    cfg = Qwen2Config(vocab_size=7, num_hidden_layers=1, num_attention_heads=2, num_key_value_heads=1,
                      hidden_size=8, intermediate_size=16, max_position_embeddings=64)
    Qwen2ForCausalLM(cfg).save_pretrained(hub.source, safe_serialization=True)
    tokenizer = AutoTokenizer.from_pretrained(hub.source, local_files_only=True)
    tokenizer.chat_template = "{% for message in messages %}{{ message.content }} {% endfor %}"
    tokenizer.save_pretrained(hub.source)
    hub.tag = "text-generation"
    assert storage.fetch(hub.repo, required_kind="llm")["kinds"] == ["llm"]
    hub.sha = "c" * 40
    hub.tag = "feature-extraction"
    directory = hub.source / "1_Pooling"
    directory.mkdir()
    (directory / "config.json").write_text(json.dumps({"word_embedding_dimension": 8,
                                                       "pooling_mode_mean_tokens": True}), "utf-8")
    assert set(storage.fetch(hub.repo, required_kind="embedding")["kinds"]) == {"embedding", "llm"}
    assert "1_Pooling/config.json" in hub.calls


def test_only_canonical_bin_with_original_digest_is_allowed(hub):
    for path in hub.source.glob("*.safetensors*"):
        path.unlink()
    with pytest.raises(ValueError, match="safetensors"):
        storage.fetch(hub.repo)
    hub.repo, hub.sha = "BAAI/bge-m3", storage.BGE_REVISION
    with pytest.raises(ValueError, match="Контрольная сумма"):
        storage.fetch(hub.repo)
    assert not storage.list_installed()


@pytest.mark.parametrize("repo,revision", [("../other", None), ("https://host/repo", None),
                                           ("org/repo", "../escape"), ("org/repo", "/local/file")])
def test_validate_identifiers(repo, revision):
    with pytest.raises(ValueError):
        storage.validate(repo, revision)
