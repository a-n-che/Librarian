"""Offline CPU checks of the embedding gateway with real Transformers encoders."""
import os

import pytest

from app import models, models_vectors


@pytest.fixture
def runtimes():
    torch = pytest.importorskip("torch")
    transformers = pytest.importorskip("transformers")
    old_threads = torch.get_num_threads()
    torch.set_num_threads(2)
    try:
        yield torch, transformers
    finally:
        torch.set_num_threads(old_threads)


def _encoder(tmp_path, runtime, positions, fast):
    torch, tf = runtime
    words = ["[CLS]", "[PAD]", "[SEP]", "[UNK]", "[MASK]", "слово", "хвост", "вопрос"]
    vocab = tmp_path / "vocab.txt"
    vocab.write_text("\n".join(words), "utf-8")
    tokenizer_cls = tf.BertTokenizerFast if fast else tf.BertTokenizer
    tokenizer = tokenizer_cls(vocab_file=str(vocab), do_lower_case=False)
    config = tf.XLMRobertaConfig(vocab_size=len(words), hidden_size=16, num_hidden_layers=1,
                                 num_attention_heads=2, intermediate_size=32, max_position_embeddings=positions)
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(17)
        model = tf.XLMRobertaModel(config).eval()
    return tokenizer, model, "cpu"


@pytest.mark.parametrize("fast", [True, False])
@pytest.mark.parametrize("model_name", ["bge-m3", "multilingual-e5-base"])
def test_real_embedding_uses_all_windows_and_their_content_weights(tmp_path, runtimes, monkeypatch,
                                                                  fast, model_name):
    torch, _ = runtimes
    tokenizer, encoder, device = _encoder(tmp_path, runtimes, 10, fast)
    monkeypatch.setattr(models, "_load", lambda *_: (tokenizer, encoder, device))
    monkeypatch.setattr(models, "_metric", lambda *_: None)
    cfg = {"models.embedding.model": model_name}
    # XLM-R's absolute positions start at 2. Ten table rows allow eight
    # positions, six content tokens plus CLS/SEP, even with an unlimited tokenizer.
    assert models_vectors._window_length(tokenizer, encoder) == 8
    prefix, tail = " ".join(["слово"] * 6), "хвост"
    texts = [prefix + " " + tail, tail, prefix]
    actual = torch.tensor(models.embed(texts, cfg))
    with torch.inference_mode():
        tokens = tokenizer([tail, prefix], padding=True, return_tensors="pt")
        hidden = encoder(**tokens).last_hidden_state
        if model_name == "bge-m3":
            pooled = hidden[:, 0]
        else:
            mask = tokens.attention_mask.unsqueeze(-1)
            pooled = (hidden * mask).sum(1) / mask.sum(1)
        expected = torch.nn.functional.normalize(pooled)
        combined = torch.nn.functional.normalize(6 * expected[1] + expected[0], dim=0)
    torch.testing.assert_close(actual[1:], expected)
    torch.testing.assert_close(actual[0], combined)
    assert (actual[0] - expected[1]).norm().item() > 1e-6


def test_long_single_window_does_not_pad_sixteen_short_requests(tmp_path, runtimes, monkeypatch):
    tokenizer, encoder, device = _encoder(tmp_path, runtimes, 1026, True)
    tokenizer.model_max_length = 700
    assert models_vectors._window_length(tokenizer, encoder) == 700
    monkeypatch.setattr(models, "_load", lambda *_: (tokenizer, encoder, device))
    calls = []
    def record(_model, _args, kwargs):
        calls.append(tuple(kwargs["input_ids"].shape))
    hook = encoder.register_forward_pre_hook(record, with_kwargs=True)
    try:
        texts = ["слово"] * 8 + [" ".join(["хвост"] * 650)] + ["вопрос"] * 8
        assert len(models._local_vectors(texts, {})) == 17
    finally:
        hook.remove()
    assert sorted(calls) == [(1, 652), (16, 3)]


def test_canonical_bge_tokenizer_keeps_every_token(runtimes):
    location = os.getenv("LIBRARIAN_TEST_BGE_TOKENIZER_PATH")
    if not location:
        pytest.skip("set LIBRARIAN_TEST_BGE_TOKENIZER_PATH to the release tokenizer and config")
    torch, tf = runtimes
    tokenizer = tf.AutoTokenizer.from_pretrained(location, local_files_only=True)
    config = tf.AutoConfig.from_pretrained(location, local_files_only=True)
    # The canonical position table size, pad ID, vocab and tokenizer are unchanged.
    # Reduce attention width/layers so this check needs no full upstream weights.
    config.hidden_size, config.num_attention_heads, config.num_hidden_layers, config.intermediate_size = 8, 1, 1, 16
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(17)
        encoder = tf.XLMRobertaModel(config).eval()
    window = models_vectors._window_length(tokenizer, encoder)
    assert window == 8192
    text = " документ" * 9000 + " приложение"
    ids = tokenizer(text, add_special_tokens=False, verbose=False)["input_ids"]
    parts = [row["input_ids"] for _, row in models_vectors._windows([text], tokenizer, window, 2)]
    assert len(parts) >= 2 and len(parts[0]) == window
    assert [token for part in parts for token in part[1:-1]] == ids
    vector, = models_vectors.encode([text], tokenizer, encoder, "cpu", mean_pooling=False)
    assert torch.tensor(vector).norm().item() == pytest.approx(1.0, abs=1e-6)
