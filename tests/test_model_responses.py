import json

import pytest

from app import models


@pytest.mark.parametrize("wrapper", ["{}", "```json\n{}\n```", "```JSON\r\n{}\r\n```", "```\n{}\n```"])
def test_fenced_plan_keeps_validation_and_permissions(wrapper):
    question = "В какой срок сдать отчёт?"
    plan = models.as_is(question)
    plan["sub_questions"][0]["kb_hints"] = ["Финансы", "Скрытая база"]
    raw = wrapper.format(json.dumps(plan, ensure_ascii=False))
    parsed = models._parse_decomposition(raw, question, [{"name": "Финансы"}], 5)
    assert parsed["sub_questions"][0]["kb_hints"] == ["Финансы"]


@pytest.mark.parametrize("raw", ['```json\n{}\n```', '{} {}', '```json\n{"mode": "as_is"\n```'])
def test_invalid_plan_reports_invalid_response(monkeypatch, raw):
    monkeypatch.setattr(models, "_metric", lambda *_: None)
    monkeypatch.setattr(models, "_chat", lambda *_args, **_kwargs: raw)
    assert models.decompose_result("Вопрос?", [], {}) == (models.as_is("Вопрос?"), "invalid_response")
    assert models.probe("llm", {})["details"]["reason"] == "invalid_response"


def test_local_json_generation_stops_after_complete_object():
    class Tokens:
        def __init__(self, pieces):
            self.pieces = pieces

        def __getitem__(self, index):
            row, interval = index
            assert row == 0
            return self.pieces[interval]

    class Tokenizer:
        def decode(self, pieces, **kwargs):
            return "".join(pieces)

    parts = ["prompt containing {} and examples", "```json\n", '{"x":[', '{"a":"}"', '}', ']}']
    criterion = models._CompletePlan(Tokenizer(), 1)
    for length in range(2, len(parts)):
        assert not criterion(Tokens(parts[:length]), None)
    assert criterion(Tokens(parts), None)
    assert json.loads(criterion.text) == {"x": [{"a": "}"}]}


def test_singleton_plan_returned_by_real_qwen_3b(monkeypatch):
    question = "Как часто проводится подписание договоров?"
    sub = {"id": "q1", "type": "independent", "parent": None,
           "text": "Как часто проводится подписание договоров",
           "search_hint": ["периодичность подписания договоров", "сроки подписания договоров"],
           "kb_hints": ["Сроки подписания договоров", "Закрытая база"]}
    raw = json.dumps({"mode": "decomposed", "sub_questions": [sub]}, ensure_ascii=False)
    monkeypatch.setattr(models, "_chat", lambda *args, **kwargs: raw)
    result, reason = models.decompose_result(question, [{"name": "Сроки подписания договоров"}], {})
    assert reason is None
    assert result == {"mode": "as_is", "sub_questions": [
        {**sub, "text": question, "kb_hints": ["Сроки подписания договоров"]}]}


@pytest.mark.parametrize("sub", [
    {"id": "q1", "type": "refinement", "parent": "q9", "text": "детали"},
    {"id": "q1", "type": "independent", "parent": "q9", "text": "детали"},
    {"id": "q1", "type": "independent", "text": 123},
])
def test_singleton_plan_still_requires_valid_independent_question(sub, monkeypatch):
    raw = json.dumps({"mode": "decomposed", "sub_questions": [sub]}, ensure_ascii=False)
    monkeypatch.setattr(models, "_chat", lambda *args, **kwargs: raw)
    monkeypatch.setattr(models, "_metric", lambda *_: None)
    assert models.decompose_result("Вопрос?", [], {}) == (models.as_is("Вопрос?"), "invalid_response")


def test_probe_uses_configured_plan_limit_and_reports_per_request_error(monkeypatch):
    limits = []
    def fake_chat(instructions, data, settings, *, plan):
        assert plan
        limits.append(settings["models.llm.max_subquestions"])
        raise models.ModelContextError("context too small")

    monkeypatch.setattr(models, "_chat", fake_chat)
    monkeypatch.setattr(models, "_metric", lambda *_: None)
    result = models.probe("llm", {"models.llm.max_subquestions": 9})
    assert limits == [9]
    assert not result["ok"] and result["details"]["reason"] == "context_length"
    assert "контекст" in result["message"]
