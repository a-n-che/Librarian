import zipfile
from uuid import uuid4

import pytest
from qdrant_client import QdrantClient, models as qm

from app import indexing as idx, indexing_channels as channels
from app.config import defaults
from app.conversion_package import ConversionError
from app.indexing_chunks import chunk_markdown, summary_chunks


def test_heading_chunks_overlap_offsets_and_fenced_code():
    text = "# Акт\n## Глава\n\n" + "Порядок ведения дела.\n\n" * 22 + "\n```md\n# Не заголовок\n```\n### Срок\nТри дня."
    chunks = chunk_markdown(text, {"pipeline.chunking.target_size": 110, "pipeline.chunking.overlap": 11})
    assert [c["seq"] for c in chunks] == list(range(1, len(chunks) + 1))
    assert all(len(c["body"]) <= 110 and text[c["start_offset"]:].startswith(c["body"]) for c in chunks)
    assert all(c["start_line"] == text[:c["start_offset"]].count("\n") + 1 for c in chunks)
    assert chunks[-1]["heading_chain"] == ["Акт", "Глава", "Срок"]
    assert all("Не заголовок" not in c["heading_chain"] for c in chunks)
    first, second = [c for c in chunks if c["heading_chain"] == ["Акт", "Глава"]][:2]
    assert second["start_offset"] < first["start_offset"] + len(first["body"])


def test_hierarchical_summaries_propagate_or_skip():
    chunks = chunk_markdown("# Глава\nВведение\n## Срок\nТри дня.\n## Порядок\nОтправить.", {})
    inputs = []
    def summarize(value, settings):
        inputs.append(value)
        return f"Итог-{len(inputs)}"
    result = summary_chunks(chunks, {}, summarize)
    assert result[-1]["heading_chain"] == []
    assert [r["seq"] for r in result] == list(range(len(chunks) + 1, len(chunks) + 1 + len(result)))
    assert "Итог-1" in inputs[2] and "Итог-2" in inputs[2]
    assert all(r["record_type"] == "SUMMARY" for r in result)
    assert summary_chunks(chunks, {}, lambda *a: None) == []


def test_long_summary_consumes_the_tail_and_stops_if_reduction_stalls():
    source = "а" * 16000 + "Контрольный хвост"
    inputs = []
    def summarize(text, _settings):
        inputs.append(text)
        return "Контрольный хвост" if "Контрольный хвост" in text else "Описание"
    chunks = [{"heading_chain": [], "body": source}]
    assert summary_chunks(chunks, {}, summarize)[0]["body"] == "Контрольный хвост"
    assert "".join(inputs[:3]) == source and all(len(part) <= 8000 for part in inputs)
    assert summary_chunks(chunks, {}, lambda value, _settings: value) == []


def test_index_uses_queued_pipeline_settings_and_current_models():
    global_settings = {"pipeline.max_unpacked_mb": 400, "models.embedding.model": "current"}
    overrides = {"pipeline.chunking.target_size": 3000}
    snapshot = {"pipeline.max_unpacked_mb": 200, "pipeline.chunking.target_size": 1500,
                "models.embedding.model": "old", "channels.vector.enabled": False}
    settings = idx._kb_settings(global_settings, overrides, snapshot)
    assert settings["pipeline.max_unpacked_mb"] == 200
    assert settings["pipeline.chunking.target_size"] == 1500
    assert settings["models.embedding.model"] == "current" and settings["channels.vector.enabled"]
    assert idx._kb_settings(global_settings, overrides)["pipeline.chunking.target_size"] == 3000


def test_six_markdown_heading_levels_are_opt_in():
    text = "\n".join("#" * i + f" Раздел {i}" for i in range(1, 7))
    assert len(chunk_markdown(text, {})) == 3
    settings = {"channels.summary.heading_depth": 6}
    chunks = chunk_markdown(text, settings)
    assert [len(chunk["heading_chain"]) for chunk in chunks] == list(range(1, 7))
    result = summary_chunks(chunks, settings, lambda text, _settings: "Резюме")
    assert result[0]["summary_level"] == 6


def test_read_only_published_archive_and_validation(monkeypatch, tmp_path):
    monkeypatch.setenv("LIBRARIAN_RESULTS_DIR", str(tmp_path))
    kb = uuid4()
    archive = tmp_path / str(kb) / "Папка" / "Акт.pdf.md.zip"
    archive.parent.mkdir(parents=True)
    doc = {"kb_id": kb, "source_path": "Папка/Акт.pdf"}
    with zipfile.ZipFile(archive, "w") as out:
        out.writestr("имя.md", "# Название")
    assert idx._read_markdown(doc, {}) == "# Название"
    with zipfile.ZipFile(archive, "a") as out:
        out.writestr("другое.md", "# Другое")
    with pytest.raises(ConversionError):
        idx._read_markdown(doc, {})


def test_qdrant_channel_executes_real_filtered_query_and_delete(monkeypatch):
    store = QdrantClient(location=":memory:")
    monkeypatch.setattr(channels, "_qd", lambda: store)
    cfg = {**defaults(), "channels.summary.enabled": True}
    vector = [1., 0.]
    collection = channels._vector_name(cfg, 2)
    store.create_collection(collection, vectors_config=qm.VectorParams(size=2, distance=qm.Distance.COSINE))
    monkeypatch.setattr(idx.models, "embed", lambda texts, settings: [vector] * len(texts))
    kb, other = str(uuid4()), str(uuid4())
    doc = str(uuid4())
    records = [{"chunk_id": str(uuid4()), "kb_id": owner, "document_id": doc, "text": "мастер-текст",
                "record_type": kind, "summary_level": 1}
               for owner, kind in [(kb, "TEXT"), (kb, "SUMMARY"), (other, "TEXT")]]
    channel = channels.CHANNELS["vector"]
    channel.put(records, cfg)
    assert "text" not in store.retrieve(collection, [records[0]["chunk_id"]])[0].payload
    q = {"kb_ids": [kb], "text": "", "vector": vector, "settings": cfg}
    assert {h["chunk_id"] for h in idx.search("vector", **q)} == {r["chunk_id"] for r in records[:2]}
    # Even the first nearest neighbour is irrelevant if its cosine is weak.
    assert idx.search("vector", **{**q, "vector": [.1, .99]}) == []
    relaxed = {**cfg, "search.min_vector_similarity": 0}
    assert len(idx.search("vector", **{**q, "vector": [.1, .99], "settings": relaxed})) == 2
    assert idx.search("vector", **q, chunk_ids=[records[2]["chunk_id"]]) == []
    assert [h["chunk_id"] for h in idx.search("vector", **q, record_types=["SUMMARY"])] == [records[1]["chunk_id"]]
    channel.delete({"kb_id": [kb]})
    assert store.count(collection).count == 1
    store.close()


def test_empty_acl_filter_never_contacts_search_engines(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("queried channel for an empty access list")
    monkeypatch.setattr(idx, "active_settings", unexpected)
    for name in channels.CHANNELS:
        assert idx.search(name, kb_ids=[], text="секрет") == []
    with pytest.raises(ValueError):
        idx.delete_records()


def test_fulltext_search_filters_before_ranking(monkeypatch):
    from types import SimpleNamespace
    expected_id = str(uuid4())
    def query(index, body):
        boolean = body["query"]["bool"]
        assert boolean["must"][0]["multi_match"]["fields"] == ["text", "text.en"]
        assert boolean["filter"] == [{"terms": {"kb_id": ["kb"]}}, {"terms": {"record_type": ["TEXT"]}},
                                     {"ids": {"values": [expected_id]}}]
        return {"hits": {"hits": [{"_id": expected_id, "_score": 2.8}]}}
    monkeypatch.setattr(channels, "_os", lambda: SimpleNamespace(search=query))
    hits = idx.search("fulltext", kb_ids=["kb"], text="книги", record_types=["TEXT"], settings=defaults(),
                      chunk_ids=[expected_id])
    assert hits == [{"chunk_id": expected_id, "score": 2.8}]


def test_extra_channel_can_use_only_the_public_operations(monkeypatch):
    from types import SimpleNamespace
    removed = []
    extra = SimpleNamespace(put=lambda items, settings: None, delete=removed.append,
                            search=lambda **kwargs: [{"chunk_id": "item", "score": 1.}])
    monkeypatch.setattr(idx, "CHANNELS", {"future": extra})
    idx._prune({"id": "doc", "kb_id": "kb"}, set(), before_write=True)
    idx._prune({"id": "doc", "kb_id": "kb"}, {"item"})
    assert removed == [{"kb_id": ["kb"], "document_id": ["doc"]}]
    assert idx.search("future", kb_ids=["kb"], text="слово", settings={})[0]["chunk_id"] == "item"
