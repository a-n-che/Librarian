import fnmatch
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from deploy import fetch_models


@pytest.mark.parametrize("legacy,embedding,llm,requested", [
    (None, None, None, {"BAAI/bge-m3", "Qwen/Qwen2.5-7B-Instruct"}),
    ("1", "", "", {"BAAI/bge-m3", "Qwen/Qwen2.5-7B-Instruct"}),
    ("0", None, None, set()),
    ("1", None, "0", {"BAAI/bge-m3"}),
    ("0", "1", None, {"BAAI/bge-m3"}),
    ("0", None, "1", {"Qwen/Qwen2.5-7B-Instruct"}),
    ("1", "0", "0", set()),
])
def test_image_model_selection(monkeypatch, tmp_path, legacy, embedding, llm, requested):
    remote_calls = []
    repositories = {
        "BAAI/bge-m3": {"pytorch_model.bin": "bge", "sentencepiece.bpe.model": "vocabulary"},
        "Qwen/Qwen2.5-7B-Instruct": {
            "model.safetensors.index.json": '{"weight_map":{"weights":"model-1.safetensors"}}',
            "model-1.safetensors": "qwen",
        },
    }

    def snapshot_download(*, repo_id, revision, local_dir, allow_patterns):
        remote_calls.append(repo_id)
        assert len(revision) == 40
        files = {"config.json": "{}", "tokenizer.json": "{}", "tokenizer_config.json": "{}",
                 "LICENSE": "license", "unused.onnx": "ignored", **repositories[repo_id]}
        for name, data in files.items():
            if any(fnmatch.fnmatchcase(name, pattern) for pattern in allow_patterns):
                (Path(local_dir) / name).write_text(data)

    for name, value in [("BUNDLE_SEARCH_MODELS", legacy), ("BUNDLE_EMBEDDING", embedding), ("BUNDLE_LLM", llm)]:
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    monkeypatch.setattr(fetch_models, "MODELS_DIR", tmp_path)
    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(snapshot_download=snapshot_download))
    for target, repo in [("embedding", "BAAI/bge-m3"), ("llm", "Qwen/Qwen2.5-7B-Instruct")]:
        fetch_models.main([target])
        assert (tmp_path / target).is_dir()
        contents = {path.name for path in (tmp_path / target).iterdir()}
        if repo in requested:
            assert set(repositories[repo]) | {"LICENSE"} <= contents
            assert "unused.onnx" not in contents
        else:
            assert contents == set()
    assert sorted(remote_calls) == sorted(requested)


def test_invalid_bundle_flag_does_not_download(monkeypatch, tmp_path):
    monkeypatch.setattr(fetch_models, "MODELS_DIR", tmp_path)
    monkeypatch.setenv("BUNDLE_LLM", "yes")
    with pytest.raises(SystemExit) as exc:
        fetch_models.main(["llm"])
    assert exc.value.code == 2
    assert not list(tmp_path.iterdir())
