"""REST search ACL, document downloads and historical snapshots against both search engines."""
import os

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import pytest
from qdrant_client.http.exceptions import UnexpectedResponse
from sqlalchemy import text

from app import db, documents, identity, indexing, indexing_channels, models, search
from app.errors import AppError
from test_indexing_integration import archive_db, seed_document


def test_two_engines_respect_document_access_and_snapshots(archive_db, monkeypatch):
    for engine in ("QDRANT", "OPENSEARCH"):
        url = os.getenv(f"LIBRARIAN_TEST_{engine}_URL")
        if not url:
            pytest.skip("Set dedicated LIBRARIAN_TEST_QDRANT_URL and LIBRARIAN_TEST_OPENSEARCH_URL")
        monkeypatch.setenv(f"LIBRARIAN_{engine}_URL", url)
    monkeypatch.setenv("LIBRARIAN_SECRET_KEY", "database-and-two-search-services")
    monkeypatch.setenv("LIBRARIAN_SETUP_TOKEN", "first-setup")
    monkeypatch.setenv("LIBRARIAN_LLM_MODE", "off")
    # Identical synthetic vectors give restricted documents the same relevance.
    monkeypatch.setattr(models, "embed", lambda words, cfg: [[1.0, .25] for _ in words])
    public_kb, public_doc, _ = seed_document(archive_db, "Открытое положение")
    private_kb, private_doc, _ = seed_document(archive_db, "Внутренний регламент")
    with db.tx() as conn:
        conn.execute(text("UPDATE knowledge_bases SET is_public=true WHERE id=:id"), {"id": public_kb})
    api = FastAPI()
    for router in (identity.router, search.router, documents.router):
        api.include_router(router)

    @api.exception_handler(AppError)
    async def on_error(request, exc):
        return JSONResponse(exc.payload(), status_code=exc.status)

    query = {"question": "Подписание договора", "kb_mode": "ALL", "stream": False}
    try:
        for kb in (public_kb, private_kb):
            assert indexing.index_kb(kb)["indexed"] == 1
        with TestClient(api, base_url="https://system.test") as visitor, TestClient(api, base_url="https://system.test") as reader:
            found = visitor.post("/api/search", json=query)
            assert found.status_code == 200, found.text
            assert {hit["document_id"] for hit in found.json()["blocks"][0]["findings"]} == {str(public_doc)}
            assert visitor.post("/api/search", json={**query, "kb_mode": "EXPLICIT",
                                "kb_ids": [str(private_kb)]}).status_code == 403
            doc_url = f"/api/documents/md/{private_doc}/?download=true"
            assert visitor.get(doc_url).status_code == 403

            setup = reader.post("/api/auth/setup", json={"token": "first-setup", "username": "admin",
                                "full_name": "Администратор", "password": "initial-password"})
            reader.headers["X-CSRF-Token"] = setup.json()["csrf_token"]
            created = reader.post("/api/admin/users", json={"username": "reader", "full_name": "Читатель",
                                  "role": "USER", "password": "reader-password", "must_change_password": False})
            user_id = created.json()["id"]
            assert reader.post("/api/auth/logout").status_code == 200
            logged = reader.post("/api/auth/login", json={"username": "reader", "password": "reader-password"})
            reader.headers["X-CSRF-Token"] = logged.json()["csrf_token"]
            with db.tx() as conn:
                conn.execute(text("""INSERT INTO kb_permissions (id,kb_id,user_id,granted_at)
                             VALUES (:id,:kb,:uid,now())"""), {"id": db.uuid7(), "kb": private_kb, "uid": user_id})
            assert reader.get(doc_url).status_code == 200
            found = reader.post("/api/search", json=query)
            assert found.status_code == 200, found.text
            assert {hit["document_id"] for hit in found.json()["blocks"][0]["findings"]} == {
                str(public_doc), str(private_doc)}
            sessions = reader.get("/api/search/sessions").json()
            assert sessions["total"] == 1
            history_url = "/api/search/sessions/" + sessions["items"][0]["id"]
            with db.tx() as conn:
                conn.execute(text("DELETE FROM kb_permissions WHERE kb_id=:kb AND user_id=:uid"),
                             {"kb": private_kb, "uid": user_id})
            assert reader.get(doc_url).status_code == 403
            snapshot = reader.get(history_url)
            assert snapshot.status_code == 200 and str(private_doc) not in snapshot.text
            indexing.delete_records(public_kb, document_id=public_doc)
            with db.tx() as conn:
                conn.execute(text("DELETE FROM documents WHERE id=:id"), {"id": public_doc})
            final = reader.post("/api/search", json=query)
            assert final.status_code == 200 and not final.json()["blocks"][0]["findings"]
            snap = reader.get(history_url).json()["revisions"][0]["answer_snapshot"]
            hit, = snap["blocks"][0]["findings"]
            assert hit["document_id"] == str(public_doc) and not hit["available"]
            assert hit["fragment"] and not any(hit["links"].values())
    finally:
        try:
            for name in indexing_channels._vector_collections():
                try:
                    indexing_channels._qd().delete_collection(name)
                except UnexpectedResponse:
                    # Windows builds can unregister the collection but fail to unlink an open mmap.
                    if indexing_channels._qd().collection_exists(name):
                        raise
        finally:
            indexing_channels._os().indices.delete(index=indexing_channels._fulltext_name(), ignore=[404])
