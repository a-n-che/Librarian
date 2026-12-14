"""Optional live-channel acceptance on an isolated synthetic corpus.

LIBRARIAN_TEST_DB_URL, LIBRARIAN_TEST_QDRANT_URL and LIBRARIAN_TEST_OPENSEARCH_URL
must point to disposable local test services. Only this run's schema, collection
and index are removed. This tests transport, filters, RRF and relational lookups.
Set LIBRARIAN_TEST_BGE_URL to a BGE-M3 OpenAI-compatible endpoint to measure
neural inference too. Without it a 32-D hashing encoder isolates channel latency.
"""

import hashlib
import math
import os
import re
from concurrent.futures import ThreadPoolExecutor
from statistics import median, quantiles
from time import perf_counter
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app import config, db, indexing, indexing_channels as channels, models, search
from app.transport import Transport, bind_contracts
from search_files import publish, volumes


def hash_vectors(texts, _settings):
    vectors = []
    for item in texts:
        vector = [0.] * 32
        for token in re.findall(r"\w+", item.casefold()):
            slot = hashlib.blake2b(token.encode(), digest_size=2).digest()
            vector[int.from_bytes(slot, "big") % 32] += 1
        norm = math.sqrt(sum(value * value for value in vector))
        vectors.append([value / (norm or 1) for value in vector])
    return vectors


def test_public_hybrid_search_20_concurrent_clients(monkeypatch, tmp_path):
    database = os.getenv("LIBRARIAN_TEST_DB_URL")
    qdrant = os.getenv("LIBRARIAN_TEST_QDRANT_URL")
    opensearch = os.getenv("LIBRARIAN_TEST_OPENSEARCH_URL")
    if not all([database, qdrant, opensearch]):
        pytest.skip("Requires local test PostgreSQL, Qdrant and OpenSearch")
    parsed = make_url(database).set(drivername="postgresql+psycopg")
    admin_engine = create_engine(parsed)
    namespace = "s" + uuid4().hex[:6]
    pg_schema = "search_acceptance_" + namespace
    with admin_engine.begin() as conn:
        conn.exec_driver_sql(f"CREATE SCHEMA {pg_schema}")
    isolated = parsed.update_query_dict({"options": f"-csearch_path={pg_schema}"})
    monkeypatch.setenv("LIBRARIAN_DB_URL", isolated.render_as_string(hide_password=False))
    monkeypatch.setenv("LIBRARIAN_INDEX_PREFIX", namespace)
    monkeypatch.setenv("LIBRARIAN_QDRANT_URL", qdrant)
    monkeypatch.setenv("LIBRARIAN_OPENSEARCH_URL", opensearch)
    monkeypatch.setenv("LIBRARIAN_LLM_MODE", "off")
    bge_url = os.getenv("LIBRARIAN_TEST_BGE_URL")
    if bge_url:
        monkeypatch.setenv("LIBRARIAN_EMBEDDING_MODE", "api")
        monkeypatch.setenv("LIBRARIAN_EMBEDDING_URL", bge_url)
    else:
        monkeypatch.setattr(models, "embed", hash_vectors)
    settings = config.defaults()
    vector = lexical = None
    roots = volumes(tmp_path, monkeypatch)
    try:
        db.migrate()
        settings = config.settings()
        # Derive exact resource names using the same model identity as search.
        example_vector = models.embed(["Проверка размерности модели"], settings)[0]
        assert len(example_vector) == (1024 if bge_url else 32)
        vector = channels._vector_name(settings, len(example_vector))
        lexical = channels._fulltext_name()
        public, private = str(uuid4()), str(uuid4())
        documents, entries = [], []
        phrases = ["Закупка материалов", "Срок представления отчёта", "Распорядок рабочего дня",
                   "Командировка и аванс", "Ремонт помещения", "Работа комиссии"]
        for i in range(200):
            did, kb = str(uuid4()), private if i % 4 == 0 else public
            filename = f"Положение {i}.md"
            paragraphs = []
            for seq in range(1, 5):
                content = f"{phrases[(i+seq)%6]}. Порядок № {i}, раздел {seq}."
                paragraphs.append(f"## Раздел {seq}\n\n{content}")
                entries.append(dict(chunk_id=str(uuid4()), document_id=did, kb_id=kb, seq=seq,
                                    record_type="TEXT", headings="[]", text=content))
            archive = publish(roots, kb, "Служебные" if kb == private else "Публичные",
                              filename, "\n\n".join(paragraphs))
            documents.append({"id": did, "kb": kb, "name": filename, "archive": archive})
        with db.tx() as conn:
            conn.execute(text("""INSERT INTO knowledge_bases (id,name,description,source_kind,source_path,
                status,is_public,indexing_settings,created_at,updated_at)
                VALUES (:id,:name,'','SUBFOLDER',:name,'READY',:open,'{}',now(),now())"""),
                [{"id": public, "name": "Публичные", "open": True},
                 {"id": private, "name": "Служебные", "open": False}])
            conn.execute(text("""INSERT INTO documents(id,kb_id,source_path,file_name,format,checksum,
                size_bytes,status,archive_name,created_at,updated_at) VALUES (:id,:kb,:name,:name,'MD','0',
                200,'INDEXED',:archive,now(),now())"""), documents)
            conn.execute(text("""INSERT INTO chunks(id,document_id,kb_id,seq,record_type,heading_chain,
                body,created_at,updated_at) VALUES (:chunk_id,:document_id,:kb_id,:seq,:record_type,
                '[]',:text,now(),now())"""), entries)
        batch_size = 16 if bge_url else 128
        for batch in range(0, len(entries), batch_size):
            for channel in channels.CHANNELS.values():
                channel.put(entries[batch:batch+batch_size], settings)
        channels.CHANNELS["fulltext"].refresh()
        app = FastAPI()
        app.add_middleware(Transport)
        app.include_router(search.router)
        bind_contracts(app)
        with TestClient(app) as browser:
            def request(i):
                begin = perf_counter()
                answer = browser.post("/api/search", json={"question": phrases[i % 6], "stream": False})
                elapsed = (perf_counter() - begin) * 1000
                assert answer.status_code == 200, answer.text
                payload = answer.json()
                assert payload["used_kb_ids"] == [public] and not payload["degraded"]
                findings = payload["blocks"][0]["findings"]
                assert findings and all(hit["kb_id"] == public for hit in findings)
                assert all(hit["available"] and all(hit["links"].values()) for hit in findings)
                assert any(f["score"] > .02 for f in findings)
                return elapsed
            request(0)
            with ThreadPoolExecutor(max_workers=20) as workers:
                durations = list(workers.map(request, range(60)))
        p95 = quantiles(durations, n=100, method="inclusive")[94]
        encoder = "BGE-M3 API, 1024-D" if bge_url else "32-D token hash"
        print(f"hybrid ASGI/SQL/Qdrant/OpenSearch: 60 requests at concurrency 20; "
              f"200 synthetic documents, 800 chunks; p50={median(durations):.0f} ms, "
              f"p95={p95:.0f} ms, max={max(durations):.0f} ms; {encoder}, LLM off", flush=True)
        cleanup_vector = models.embed([phrases[0]], settings)[0]
        def hits(kb, kind):
            return indexing.search(kind, kb_ids=[kb], text=phrases[0], settings=settings,
                                   vector=cleanup_vector)
        assert all(hits(private, kind) for kind in ("vector", "fulltext"))
        indexing.delete_records(kb_id=private)
        channels.CHANNELS["fulltext"].refresh()
        for kind in ("vector", "fulltext"):
            assert not hits(private, kind)
            assert hits(public, kind)
        assert p95 <= 2000
    finally:
        try:
            if vector and channels._qd().collection_exists(vector):
                from qdrant_client.http.exceptions import UnexpectedResponse
                try:
                    channels._qd().delete_collection(vector)
                except UnexpectedResponse:
                    # Native Windows Qdrant can report a locked transient file after
                    # unregistering the collection. Verify the resulting API state.
                    if channels._qd().collection_exists(vector):
                        raise
        finally:
            try:
                if lexical and channels._os().indices.exists(index=lexical):
                    channels._os().indices.delete(index=lexical)
            finally:
                db.engine().dispose()
                with admin_engine.begin() as conn:
                    conn.exec_driver_sql(f"DROP SCHEMA {pg_schema} CASCADE")
                admin_engine.dispose()
