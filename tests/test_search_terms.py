import os
from uuid import uuid4

import pytest

from app import indexing, indexing_channels as channels
from app.config import defaults
from app.search_terms import content_terms


def test_distinct_content_terms_keep_identifiers_and_other_scripts():
    assert content_terms("А какие сроки для 44-ФЗ и для ГОСТ ISO 9001?") == [
        "сроки", "44", "фз", "гост", "iso", "9001"]
    assert content_terms("THE reports and reports on 東京") == ["reports", "東京"]


@pytest.mark.parametrize("question", ["в и на с", "a and of the", "…?!"])
def test_empty_lexical_query_does_not_contact_engine(monkeypatch, question):
    monkeypatch.setattr(channels, "_os", lambda: pytest.fail("empty query reached OpenSearch"))
    assert indexing.search("fulltext", kb_ids=["kb"], text=question, hints=["посторонний"],
                           settings=defaults()) == []


def test_bm25_evidence_on_existing_russian_and_english_fields(monkeypatch):
    url = os.getenv("LIBRARIAN_TEST_OPENSEARCH_URL")
    if not url:
        pytest.skip("set LIBRARIAN_TEST_OPENSEARCH_URL for the live BM25 test")
    monkeypatch.setenv("LIBRARIAN_OPENSEARCH_URL", url)
    monkeypatch.setenv("LIBRARIAN_INDEX_PREFIX", "p" + uuid4().hex)
    channel = channels.CHANNELS["fulltext"]
    settings = defaults()
    base = str(uuid4())
    texts = {
        "relevant": "Сроки сдачи квартальных отчётов установлены на десятое число.",
        "partial": "В какие сроки выполняется сдача оборудования в ремонт?",
        "glue": "Какие двигатели устанавливают в цехах и на складах?",
        "en": "Annual payroll audits cover all contractors.",
        "generic": "The annual company picnic is in the park.",
        "hint": "Плановый аудит расчётов заработной платы.",
        "keyword": "Специалист проверяет график перед командировкой.",
    }
    ids = {label: str(uuid4()) for label in texts}
    try:
        channel.put([{"chunk_id": ids[label], "document_id": str(uuid4()), "kb_id": base,
                      "text": body, "record_type": "TEXT"} for label, body in texts.items()], settings)
        channel.refresh()
        def results(question, hints=()):
            hits = indexing.search("fulltext", kb_ids=[base], text=question, hints=hints, settings=settings)
            return {hit["chunk_id"] for hit in hits}
        # Russian stemming keeps the financial document and removes matches
        # based on two generic words, prepositions or unrelated LLM hints.
        assert results("Какие сроки сдачи квартального отчёта?", ["ремонт", "двигатель"]) == {ids["relevant"]}
        assert results("What are the annual payroll audits?", ["плановый аудит расчётов заработной платы"]) == {
            ids["en"], ids["hint"]}
        assert results("поездки", ["командировка"]) == {ids["keyword"]}
        assert results("длывеоруыколерывлкер") == set()
    finally:
        channels._os().indices.delete(index=channels._fulltext_name(), ignore=[404])
