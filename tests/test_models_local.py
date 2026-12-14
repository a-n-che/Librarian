"""Optional CPU tests for model-worker images; no network downloads during testing."""
import math
import os

import pytest

from app import models


def test_real_bge_offline_snapshot(monkeypatch):
    location = os.getenv("LIBRARIAN_TEST_BGE_PATH")
    if not location:
        pytest.skip("set LIBRARIAN_TEST_BGE_PATH to the offline BAAI/bge-m3 snapshot")
    torch = pytest.importorskip("torch")
    pytest.importorskip("transformers")
    torch.set_num_threads(min(4, torch.get_num_threads()))
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("TRANSFORMERS_OFFLINE", "1")
    monkeypatch.setattr(models, "_metric", lambda name: None)
    settings = {"models.embedding.source": "file", "models.embedding.model": location,
                "models.embedding.device": "cpu"}
    models._load("embedding", settings)
    question, relevant, unrelated = models.embed(
        ["В какой срок подаются документы?",
         "Документы подают не позднее десяти дней со дня получения уведомления.",
         "В субботу в городском парке откроется выставка комнатных растений."], settings)
    assert {len(v) for v in (question, relevant, unrelated)} == {1024}
    assert math.sqrt(sum(x*x for x in question)) == pytest.approx(1., abs=1e-5)
    assert sum(q*r for q, r in zip(question, relevant)) > sum(q*u for q, u in zip(question, unrelated))


def test_transformers_local_generation_cpu(tmp_path, monkeypatch):
    torch = pytest.importorskip("torch")
    tf = pytest.importorskip("transformers")
    from tokenizers import Tokenizer
    from tokenizers.models import WordLevel
    from tokenizers.pre_tokenizers import Whitespace

    # An actual tiny Qwen checkpoint whose first output is deterministic. This covers
    # tokenizer chat formatting, local-only loading, CPU inference and slicing the prompt.
    engine = Tokenizer(WordLevel({"[PAD]": 0, "[UNK]": 1, "[EOS]": 2, "готово": 3}, unk_token="[UNK]"))
    engine.pre_tokenizer = Whitespace()
    tokenizer = tf.PreTrainedTokenizerFast(tokenizer_object=engine, pad_token="[PAD]", unk_token="[UNK]", eos_token="[EOS]")
    tokenizer.chat_template = "{% for m in messages %}{{ m.content }} {% endfor %}"
    tokenizer.save_pretrained(tmp_path)
    config = tf.Qwen2Config(vocab_size=4, hidden_size=16, intermediate_size=32, num_hidden_layers=1,
                            num_attention_heads=2, num_key_value_heads=1, eos_token_id=3, pad_token_id=0)
    fixture = tf.Qwen2ForCausalLM(config)
    with torch.no_grad():
        for parameter in fixture.parameters():
            parameter.zero_()
        fixture.model.embed_tokens.weight[:, 0] = 1.
        fixture.model.norm.weight.fill_(1.)
        fixture.lm_head.weight[3, 0] = 2.
    fixture.save_pretrained(tmp_path)
    monkeypatch.setattr(models, "_metric", lambda name: None)
    monkeypatch.setattr(models, "_local_spec", lambda *_: (str(tmp_path), "file", "cpu"))
    result = models.summarize("Это данные документа", {"models.llm.timeout_s": 8})
    assert result == "готово"
