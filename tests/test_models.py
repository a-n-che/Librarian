import json
import time
from collections import Counter

import httpx
import pytest

from app import models
from app.config import defaults


@pytest.fixture
def counters(monkeypatch):
    counts = Counter()
    monkeypatch.setattr(models, "_metric", lambda name: counts.update([name]))
    return counts


def test_off_and_limit_skip_inference(counters, monkeypatch):
    monkeypatch.setattr(models, "_chat", lambda *a, **kw: pytest.fail("model unexpectedly called"))
    for settings in [{"models.llm.mode": "off"}, {"models.llm.max_subquestions": 1}]:
        result, degraded = models.decompose_with_status("Срок?", [], settings)
        assert not degraded and result == models.as_is("Срок?")
    assert counters["llm_as_is"] == 2


def test_decomposition_clips_before_validation_and_filters_kb_hints(counters, monkeypatch):
    response = {"mode": "decomposed", "sub_questions": [
        {"type": "independent", "id": "q1", "text": "Родитель", "kb_hints": ["SECRET", "one"]},
        {"type": "refinement", "id": "q2", "parent": "q1", "text": "Подробности"},
        {"type": "independent", "id": "q3", "text": "Ещё вопрос"}]}
    def chat(prompt, data, settings, **kw):
        assert "от 1 до 2" in prompt and "Особый вопрос" not in prompt
        assert "Особый вопрос" in data
        return json.dumps(response)
    monkeypatch.setattr(models, "_chat", chat)
    result, degraded = models.decompose_with_status("Особый вопрос?", [{"id": "one", "name": "Стандарты"}],
                                                  {"models.llm.max_subquestions": 2})
    assert not degraded
    assert [s["id"] for s in result["sub_questions"]] == ["q1", "q3"]
    assert result["sub_questions"][0]["kb_hints"] == ["Стандарты"]


@pytest.mark.parametrize("result", ["{}", "not json", json.dumps({"mode": "decomposed", "sub_questions": [
    {"type": "independent", "id": "q1", "text": "Основной"}, {"type": "refinement", "id": "q2", "text": "зимой"}]}),
    json.dumps({"mode": "decomposed", "sub_questions": [
        {"type": "independent", "id": "q1", "text": "Основной"},
        {"type": "refinement", "id": "q2", "text": "зимой", "parent": "q9"}]})])
def test_invalid_decomposition_is_counted_and_degrades(counters, monkeypatch, result):
    monkeypatch.setattr(models, "_chat", lambda *args, **kw: result)
    plan, degraded = models.decompose_with_status("Когда?", [], {})
    assert degraded and plan == models.as_is("Когда?")
    assert counters == Counter(llm_invalid=1, llm_as_is=1)


def test_timed_out_local_inference_does_not_queue_or_retry(counters, monkeypatch):
    calls = []
    def slow_load(*args):
        calls.append(1)
        time.sleep(.12)
        raise models.ModelUnavailable()
    # Exercise the actual gateway budget without requiring model weights in the unit suite.
    import sys
    monkeypatch.setitem(sys.modules, "torch", object())
    monkeypatch.setattr(models, "_load", slow_load)
    start = time.monotonic()
    result, degraded = models.decompose_with_status("Когда?", [], {"models.llm.timeout_s": .02})
    assert degraded and result["mode"] == "as_is" and time.monotonic() - start < .1
    assert len(calls) == counters["llm_timeouts"] == 1


def test_openai_wire_contract_embedding_and_decomposition(counters, monkeypatch):
    import openai
    requests = []
    real_client = openai.OpenAI
    def serve(request):
        route = request.url.path
        requests.append(route)
        assert request.headers["Authorization"] == "Bearer test-key"
        if route == "/v1/models":
            return httpx.Response(200, json={"object": "list", "data": [{"id": "example", "object": "model"}]})
        payload = json.loads(request.content)
        if route == "/v1/embeddings":
            assert payload["input"] == ["ежегодный отчёт", "срок"]
            return httpx.Response(200, json={"data": [
                {"index": 1, "embedding": [0., 1.], "object": "embedding"},
                {"index": 0, "embedding": [1., 0.], "object": "embedding"}], "model": "bge-m3"})
        assert route == "/v1/chat/completions" and payload["model"] == "example"
        return httpx.Response(200, json={"id": "response", "model": "example", "choices": [
            {"index": 0, "message": {"role": "assistant", "content": json.dumps(models.as_is("Вопрос"))}}]})
    def client(**kwargs):
        return real_client(http_client=httpx.Client(transport=httpx.MockTransport(serve)), **kwargs)
    monkeypatch.setattr(openai, "OpenAI", client)
    models._remote_model_name.cache_clear()
    cfg = defaults()
    for kind in ("llm", "embedding"):
        cfg.update({f"models.{kind}.mode": "api", f"models.{kind}.url": "http://fake.invalid/v1",
                    f"models.{kind}.api_key": "test-key"})
    assert models.embed(["ежегодный отчёт", "срок"], cfg) == [[1., 0.], [0., 1.]]
    assert models.embedding_info() == (2, "cosine")
    assert models.decompose_with_status("Вопрос", [], cfg) == (models.as_is("Вопрос"), False)
    assert requests == ["/v1/embeddings", "/v1/models", "/v1/chat/completions"]
    assert models.health("embedding", cfg)["state"] == "ok"


def test_installer_model_ids_and_keys_reach_external_api(monkeypatch):
    from app import config
    import openai
    for kind in ("llm", "embedding"):
        for suffix, value in (("MODE", "api"), ("URL", "https://server.invalid/v1"),
                              ("MODEL", kind + "-custom"), ("API_KEY", "secret-" + kind)):
            monkeypatch.setenv(f"LIBRARIAN_{kind.upper()}_{suffix}", value)
    values = config._overrides(config.defaults())
    original = openai.OpenAI
    def serve(request):
        kind = json.loads(request.content)["model"].removesuffix("-custom")
        assert request.headers["Authorization"] == "Bearer secret-" + kind
        assert request.url.path == ("/v1/chat/completions" if kind == "llm" else "/v1/embeddings")
        return httpx.Response(200, json={"id": "answer", "data": [], "choices": []})
    monkeypatch.setattr(openai, "OpenAI", lambda **kw: original(
        http_client=httpx.Client(transport=httpx.MockTransport(serve)), **kw))
    models._remote("llm", values, 2, lambda c, model: c.chat.completions.create(model=model, messages=[]))
    models._remote("embedding", values, 2, lambda c, model: c.embeddings.create(model=model, input=["test"]))
    public = config.public_values(values)
    for kind in ("llm", "embedding"):
        assert public[f"models.{kind}.api_key"] == config.MASK


@pytest.mark.parametrize("limit,expected", [(None, 5), (8, 8)])
def test_configured_plan_size_through_openai_gateway(counters, monkeypatch, limit, expected):
    import openai

    real_client = openai.OpenAI
    question = "Продолжение вопроса " * 120
    subs = [{"id": f"q{i}", "type": "independent", "text": question + str(i),
             "search_hint": ["срок", "порядок", "акт", "приказ", "решение"]}
            for i in range(1, 10)]
    subs[0]["search_hint"] = []
    subs[1]["search_hint"] = ["срок"]
    def serve(request):
        if request.url.path == "/v1/models":
            assert request.extensions["timeout"]["read"] == 37
            return httpx.Response(200, json={"data": [{"id": "test-model", "object": "model"}]})
        payload = json.loads(request.content)
        assert "max_tokens" not in payload
        assert f"от 1 до {expected}" in payload["messages"][0]["content"]
        content = json.dumps({"mode": "decomposed", "sub_questions": subs}, ensure_ascii=False)
        return httpx.Response(200, json={"model": "test-model", "choices": [
            {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}]})
    monkeypatch.setattr(openai, "OpenAI", lambda **kwargs: real_client(
        http_client=httpx.Client(transport=httpx.MockTransport(serve)), **kwargs))
    config = {"models.llm.mode": "api", "models.llm.url": "http://plan.test/v1", "models.llm.timeout_s": 37}
    if limit is not None:
        config["models.llm.max_subquestions"] = limit
    result, degraded = models.decompose_with_status(question, [], config)
    assert not degraded and len(result["sub_questions"]) == expected
    assert [q["search_hint"] for q in result["sub_questions"][:2]] == [[], ["срок"]]
    assert result["sub_questions"][-1]["text"] == question + str(expected)
    assert len(result["sub_questions"][-1]["search_hint"]) == 5


def test_local_generation_uses_actual_context_and_preserves_summary(counters, monkeypatch):
    import sys
    from contextlib import nullcontext
    from types import SimpleNamespace

    lengths = iter((9000, 10000))
    budgets = []
    summary = "Развёрнутое описание. " * 200 + "Конец."
    class Encoding(dict):
        def to(self, device):
            return self
    class Tokenizer:
        model_max_length = 10000
        eos_token_id = 0
        def apply_chat_template(self, messages, **kwargs):
            return messages[1]["content"]
        def __call__(self, transcript, **kwargs):
            assert kwargs["truncation"] is False
            encoding = Encoding()
            encoding.input_ids = SimpleNamespace(shape=(1, next(lengths)))
            return encoding
        def decode(self, generated, **kwargs):
            return summary
    class Generated:
        def __getitem__(self, item):
            assert item[1].start == 9000
    def generate(**kwargs):
        budgets.append(kwargs["max_new_tokens"])
        return Generated()
    model = SimpleNamespace(config=SimpleNamespace(max_position_embeddings=12000),
                            generation_config=SimpleNamespace(max_new_tokens=None), generate=generate)
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(inference_mode=nullcontext))
    monkeypatch.setattr(models, "_load", lambda *args: (Tokenizer(), model, "cpu"))
    assert models.summarize("Текст", {}) == summary
    assert models.summarize("Избыточный контекст", {}) is None
    assert budgets == [1000]


def test_embeddings_reject_incompatible_payload(counters, monkeypatch):
    monkeypatch.setattr(models, "_remote", lambda *a: [[1.0, float("nan")]])
    with pytest.raises(models.ModelUnavailable):
        models.embed(["текст"], {"models.embedding.mode": "api"})
    assert counters == Counter(embedding_calls=1, embedding_errors=1)


def test_concurrent_local_embeddings_preserve_request_ownership_and_order(counters, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    groups = []
    def calculate(texts, settings):
        groups.append((tuple(texts), settings["models.embedding.model"]))
        return [[float(value), 1.] for value in texts]
    monkeypatch.setattr(models, "_local_vectors", calculate)
    barrier = Barrier(8)
    def run(i):
        barrier.wait()
        values = [str(i + 1), str(i + 100)]
        return models.embed(values, {"models.embedding.model": "batch-test"})
    with ThreadPoolExecutor(8) as pool:
        result = list(pool.map(run, range(8)))
    assert result == [[[float(i + 1), 1.], [float(i + 100), 1.]] for i in range(8)]
    assert any(len(batch) > 2 for batch, model in groups)
    assert all(len(batch) <= 16 for batch, model in groups)
