"""Transactional reindex acceptance. Test engines are explicitly opt-in and namespaced."""
import os
import zipfile
from uuid import uuid4

import pytest
from qdrant_client import QdrantClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app import config, db, indexing, indexing_channels as channels, models


@pytest.fixture
def archive_db(monkeypatch, tmp_path):
    address = os.getenv("LIBRARIAN_TEST_DB_URL")
    if not address:
        pytest.skip("set LIBRARIAN_TEST_DB_URL for transactional reindex tests")
    base = make_url(address).set(drivername="postgresql+psycopg")
    server = create_engine(base)
    scope = "index_test_" + uuid4().hex
    with server.begin() as conn:
        conn.exec_driver_sql(f"CREATE SCHEMA {scope}")
    url = base.update_query_dict({"options": f"-csearch_path={scope}"})
    monkeypatch.setenv("LIBRARIAN_DB_URL", url.render_as_string(hide_password=False))
    monkeypatch.setenv("LIBRARIAN_RESULTS_DIR", str(tmp_path))
    monkeypatch.setenv("LIBRARIAN_INDEX_PREFIX", "t" + uuid4().hex[:8])
    try:
        db.migrate()
        yield tmp_path
    finally:
        db.engine().dispose()
        with server.begin() as conn:
            conn.exec_driver_sql(f"DROP SCHEMA {scope} CASCADE")
        server.dispose()


def seed_document(root, title):
    kb, doc = db.uuid7(), db.uuid7()
    path = root / str(kb) / "акт.md.md.zip"
    path.parent.mkdir()
    write_archive(path, title)
    with db.tx() as conn:
        conn.execute(text("""
            INSERT INTO knowledge_bases (id,name,description,source_kind,source_path,status,
              indexing_settings,created_at,updated_at) VALUES (:kb,:name,'test','SUBFOLDER',:name,
              'CONVERTING','{}'::jsonb,now(),now())
        """), {"kb": kb, "name": title})
        conn.execute(text("""
            INSERT INTO documents (id,kb_id,source_path,file_name,format,checksum,size_bytes,status,
                archive_name,created_at,updated_at) VALUES (:doc,:kb,'акт.md','акт.md','MD','123',128,
                'CONVERTED','акт.md.md.zip',now(),now())
        """), {"kb": kb, "doc": doc})
    return kb, doc, path


def write_archive(path, title):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("document.md", "# " + title + "\nПодписание договоров проводится ежегодно.")


def chunk_rows(doc):
    with db.tx() as conn:
        return list(conn.execute(text("SELECT id,body FROM chunks WHERE document_id=:doc ORDER BY seq"), {"doc": doc}))


def exercise_reindex(root, monkeypatch, *, fulltext):
    monkeypatch.setattr(models, "embed", lambda texts, cfg: [[1., 0., .3] for _ in texts])
    if not fulltext:
        monkeypatch.delitem(channels.CHANNELS, "fulltext")
        with db.tx() as conn:
            conn.execute(text("""INSERT INTO settings(key,value,updated_at)
                              VALUES ('channels.fulltext.enabled','false',now())"""))
    # One real (isolated) collection shared by two KBs.
    first, doc, path = seed_document(root, "Приказы")
    second, _, _ = seed_document(root, "Положения")
    assert indexing.index_kb(first)["indexed"] == 1
    assert indexing.index_kb(second)["indexed"] == 1
    before = chunk_rows(doc)
    assert len(before) == 1
    assert indexing.index_kb(first)["documents"] == 0
    assert chunk_rows(doc) == before

    cfg = config.settings()
    query = {"text": "договор", "vector": [1., 0., .3], "kb_ids": [str(first)], "settings": cfg}
    for name in channels.CHANNELS:
        assert [h["chunk_id"] for h in indexing.search(name, **query)] == [str(before[0].id)]
    write_archive(path, "Новая редакция")
    vector = channels.CHANNELS["vector"]
    original_put = vector.put
    def fail_after_external_write(records, settings):
        original_put(records, settings)
        raise RuntimeError("simulated broker interruption")
    with monkeypatch.context() as local:
        local.setattr(vector, "put", fail_after_external_write)
        with pytest.raises(RuntimeError, match="simulated broker interruption"):
            indexing.index_kb(first, reindex=True)
    assert chunk_rows(doc) == before
    assert channels._qd().count(channels._vector_name(cfg, 3)).count == 2
    assert indexing.index_kb(first, reindex=True)["indexed"] == 1
    after = chunk_rows(doc)
    assert after[0].id != before[0].id and "Новая редакция" in after[0].body
    for name in channels.CHANNELS:
        assert [h["chunk_id"] for h in indexing.search(name, **query)] == [str(after[0].id)]
    assert channels._qd().count(channels._vector_name(cfg, 3)).count == 2
    indexing.delete_records(first, document_id=doc)
    for name in channels.CHANNELS:
        assert indexing.search(name, **query) == []
    assert channels._qd().count(channels._vector_name(cfg, 3)).count == 1


def test_postgres_and_local_qdrant_atomic_reindex(archive_db, monkeypatch):
    qd = QdrantClient(location=":memory:")
    monkeypatch.setattr(channels, "_qd", lambda: qd)
    try:
        exercise_reindex(archive_db, monkeypatch, fulltext=False)
    finally:
        qd.close()


def test_index_failure_preserves_ignored_status_and_checks_document_version(archive_db, monkeypatch):
    kb, doc, path = seed_document(archive_db, "Повреждённый архив")
    path.write_bytes(b"unreadable")
    # A broken archive fails before embedding or external writes.
    monkeypatch.setattr(indexing, "CHANNELS", {})
    settings = {**config.defaults(), "channels.fulltext.enabled": False}
    assert indexing.index_kb(kb, settings=settings)["errors"] == 1
    with db.tx() as conn:
        key = conn.execute(text("""UPDATE pipeline_errors SET status='IGNORED',resolved_at=now()
                                   WHERE document_id=:doc AND stage='INDEX' RETURNING id"""), {"doc": doc}).scalar_one()
        conn.execute(text("UPDATE documents SET status='CONVERTED' WHERE id=:doc"), {"doc": doc})
    assert indexing.index_kb(kb, settings=settings)["errors"] == 1
    with db.tx() as conn:
        row = conn.execute(text("SELECT id,status,attempts,resolved_at,tool FROM pipeline_errors")).one()
        assert (row.id, row.status, row.attempts, row.tool) == (key, "IGNORED", 2, "indexer")
        assert row.resolved_at is not None
        conn.execute(text("UPDATE documents SET checksum='updated',status='CONVERTED',error_note=NULL WHERE id=:doc"),
                     {"doc": doc})
    indexing._record_error({"kb_id": kb, "id": doc, "source_path": "акт.md", "checksum": "123"},
                           "CORRUPTED", "Ошибка прежней версии")
    with db.tx() as conn:
        assert conn.execute(text("SELECT status,error_note FROM documents WHERE id=:doc"), {"doc": doc}).one() == (
            "CONVERTED", None)
        assert conn.exec_driver_sql("SELECT attempts FROM pipeline_errors").scalar_one() == 2


def test_real_search_services_reindex(archive_db, monkeypatch):
    for engine in ("QDRANT", "OPENSEARCH"):
        endpoint = os.getenv(f"LIBRARIAN_TEST_{engine}_URL")
        if not endpoint:
            pytest.skip("set LIBRARIAN_TEST_QDRANT_URL and LIBRARIAN_TEST_OPENSEARCH_URL")
        monkeypatch.setenv(f"LIBRARIAN_{engine}_URL", endpoint)
    try:
        exercise_reindex(archive_db, monkeypatch, fulltext=True)
    finally:
        from qdrant_client.http.exceptions import UnexpectedResponse
        try:
            for name in channels._vector_collections():
                try:
                    channels._qd().delete_collection(name)
                except UnexpectedResponse:
                    # Native Windows Qdrant may remove the collection from its catalog,
                    # then report a locked RocksDB file during deferred directory cleanup.
                    if os.name != "nt" or channels._qd().collection_exists(name):
                        raise
        finally:
            channels._os().indices.delete(index=channels._fulltext_name(), ignore=[404])
