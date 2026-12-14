"""Search, SSE and history through HTTP, PostgreSQL migration and real ACL checks."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app import db, documents, identity, mcp, search, search_core, search_history
from app.errors import AppError
from search_files import publish, volumes


@pytest.fixture
def system(monkeypatch, tmp_path):
    url = os.getenv("LIBRARIAN_TEST_DB_URL") or os.getenv("LIBRARIAN_TEST_DATABASE_URL")
    if not url:
        pytest.skip("LIBRARIAN_TEST_DB_URL is required for PostgreSQL integration tests")
    engine = create_engine(make_url(url).set(drivername="postgresql+psycopg"))
    schema = "search_test_" + uuid4().hex
    with engine.begin() as conn:
        conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
    @contextmanager
    def isolated():
        with engine.begin() as conn:
            conn.exec_driver_sql(f"SET LOCAL search_path TO {schema}")
            yield conn
    try:
        monkeypatch.setattr(db, "tx", isolated)
        monkeypatch.setattr(identity, "tx", isolated)
        monkeypatch.setenv("LIBRARIAN_SECRET_KEY", "integration-secret")
        monkeypatch.setenv("LIBRARIAN_SETUP_TOKEN", "integration-setup")
        db.migrate()
        kid, doc, chunk = [uuid4() for _ in range(3)]
        roots = volumes(tmp_path, monkeypatch)
        archive = publish(roots, kid, "books", "Отчёт.md", "# Отчёт\n\nОтчёт передаётся до 10 числа")
        with isolated() as conn:
            conn.execute(text("""INSERT INTO knowledge_bases(id,name,description,source_kind,
                source_path,status,is_public,indexing_settings,created_at,updated_at)
                VALUES (:id,'Инструкции','Сроки отчётности','SUBFOLDER','books','INDEXING',
                true,'{}',now(),now())"""), {"id": kid})
            conn.execute(text("""INSERT INTO documents(id,kb_id,source_path,file_name,format,checksum,
                size_bytes,status,archive_name,created_at,updated_at) VALUES (:id,:kb,'Отчёт.md','Отчёт.md',
                'md','abc',50,'INDEXED',:archive,now(),now())"""), {"id": doc, "kb": kid, "archive": archive})
            conn.execute(text("""INSERT INTO chunks(id,document_id,kb_id,seq,record_type,heading_chain,
                body,created_at,updated_at) VALUES (:id,:doc,:kb,1,'TEXT','[]',
                'Отчёт передаётся до 10 числа',now(),now())"""), {"id": chunk, "doc": doc, "kb": kid})
        # Both external services and inference are independently exercised by their module tests.
        monkeypatch.setattr(search_core.models, "decompose_result", lambda q, *args:
                            (search_core.models.as_is(q), None))
        monkeypatch.setattr(search_core.models, "embed", lambda texts, config: [[1.0]])
        monkeypatch.setattr(search_core.indexing, "search", lambda channel, **kw:
                            [{"chunk_id": str(chunk), "score": .85}])
        app = FastAPI()
        app.include_router(identity.router)
        app.include_router(search.router)
        app.include_router(documents.router)
        @app.exception_handler(AppError)
        async def handler(request, exc):
            return JSONResponse(exc.payload(), status_code=exc.status)
        with TestClient(app, base_url="https://test.internal") as browser:
            setup = browser.post("/api/auth/setup", json={"token": "integration-setup", "username": "admin",
                                 "full_name": "Администратор", "password": "test-PASS-1234"})
            assert setup.status_code == 200, setup.text
            browser.headers["X-CSRF-Token"] = setup.json()["csrf_token"]
            yield browser, isolated, kid, doc
    finally:
        with engine.begin() as conn:
            conn.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")
        engine.dispose()


def test_live_fallback_reason_keeps_stored_snapshot_compatible_with_1_2_0(system, monkeypatch):
    client, conn_scope, _, _ = system
    monkeypatch.setattr(search_core.models, "decompose_result", lambda q, *args:
                        (search_core.models.as_is(q), "invalid_response"))
    question = "Каков срок представления отчёта?"
    live = client.post("/api/search", json={"question": question, "stream": False}).json()
    assert live["degraded"] and live["degraded_reason"] == "invalid_response"
    with conn_scope() as conn:
        stored = conn.execute(text("SELECT answer_snapshot FROM search_revisions WHERE question=:q"),
                              {"q": question}).scalar_one()
    expected = {**live, "kb_mode": "AUTO", "kb_ids": []}
    del expected["degraded_reason"]
    assert stored == expected


def test_search_to_snapshots_retries_and_serialized_revisions(system):
    client, conn_scope, kid, doc = system
    created = client.post("/api/search", json={"question": "Первый вопрос", "kb_mode": "EXPLICIT",
                                              "kb_ids": [str(kid)]})
    assert created.status_code == 200, created.text
    stream = client.get(created.json()["stream_url"])
    assert "event: search.done" in stream.text, stream.text
    event = next(frame for frame in stream.text.split("\n\n") if "event: search.done" in frame)
    data = json.loads(next(line[6:] for line in event.splitlines() if line.startswith("data: ")))
    [diagnostics] = data["diagnostics"]["q1"].values()
    assert diagnostics == {"vector": .85, "fulltext": .85, "record_type": "TEXT"}
    item = "/api/search/sessions/" + created.json()["search_id"]
    detail = client.get(item).json()
    first = detail["revisions"][0]["answer_snapshot"]
    assert first["blocks"][0]["findings"][0]["fragment"] == "Отчёт передаётся до 10 числа"
    assert first["blocks"][0]["findings"][0]["links"]["anchor"] == "#chunk-1"
    assert first["used_kb_ids"] == [str(kid)]
    retry = client.post(item + "/blocks/q1/retry", json={
        "sub_questions": [{"id": "q1", "text": "Исправленный вопрос"}]})
    assert retry.status_code == 200, retry.text
    detail = client.get(item).json()
    assert detail["revision_count"] == 1
    assert detail["revisions"][0]["answer_snapshot"]["sub_questions"][0]["text"] == "Исправленный вопрос"
    q = client.post(item + "/question", json={"question": "Второй вопрос"})
    assert q.status_code == 200 and "search.done" in client.get(q.json()["stream_url"]).text
    with conn_scope() as conn:
        owner = conn.execute(text("SELECT id FROM users WHERE username='admin'")).scalar_one()
        conn.execute(text("DELETE FROM documents WHERE id=:id"), {"id": doc})
    parallel = ThreadPoolExecutor(max_workers=2)
    try:
        tasks = [parallel.submit(search_history.save_answer, owner, created.json()["search_id"],
                                 True, f"Новая редакция {n}", "ALL", [], first) for n in (3, 4)]
        for task in tasks:
            task.result(timeout=5)
    finally:
        parallel.shutdown()
    detail = client.get(item).json()
    assert detail["revision_count"] == len(detail["revisions"]) == 4
    for revision in detail["revisions"]:
        hit = revision["answer_snapshot"]["blocks"][0]["findings"][0]
        assert hit["fragment"] and not hit["available"] and not any(hit["links"].values())
    listed = client.get("/api/search/sessions?q=Новая").json()
    assert listed["total"] == 1 and listed["items"][0]["question"].startswith("Новая редакция")
    assert client.delete(item).status_code == 200
    assert client.get(item).status_code == 404


def test_retry_keeps_eight_edited_questions_and_current_show_first(system, monkeypatch):
    client, _, _, _ = system
    initial = "Поиск 🧭 " * 310
    questions = [{"id": "q1", "type": "independent", "text": initial}]
    questions += [{"id": f"q{n}", "type": "refinement", "parent": "q1", "text": f"Уточнение {n}"}
                  for n in range(2, 9)]
    monkeypatch.setattr(search_core.models, "decompose_result",
                        lambda *args: ({"mode": "decomposed", "sub_questions": questions}, None))
    shown = 0
    real_settings = search.config.settings
    def configured(conn=None):
        return {**real_settings(conn), "search.show_first": shown}
    monkeypatch.setattr(search.config, "settings", configured)
    ticket = client.post("/api/search", json={"question": initial}).json()
    stream = client.get(ticket["stream_url"]).text
    assert "event: search.done" in stream and '"show_first":0' in stream
    path = "/api/search/sessions/" + ticket["search_id"]
    shown = 17
    detail = client.get(path).json()
    assert detail["question"] == initial.strip() and detail["show_first"] == 17
    assert detail["revisions"][0]["answer_snapshot"]["show_first"] == 0
    edits = [{**q, "text": f"Редакция {q['id']} " + initial.strip()} for q in questions]
    edits[0]["search_hint"] = []
    edits[1]["search_hint"] = ["заявление"]
    response = client.post(path + "/blocks/q1/retry", json={"sub_questions": edits})
    assert response.status_code == 200, response.text
    detail = client.get(path).json()
    saved = detail["revisions"][0]["answer_snapshot"]["sub_questions"]
    assert len(detail["revisions"]) == 1
    assert saved == [{**edit, "original_text": q["text"]} for edit, q in zip(edits, questions, strict=True)]
    assert client.post(path + "/blocks/q1/retry", json={
        "sub_questions": [{"id": "q2", "text": "Ещё одна правка"}]}).status_code == 200
    saved = client.get(path).json()["revisions"][0]["answer_snapshot"]["sub_questions"][1]
    assert saved["text"] == "Ещё одна правка" and saved["original_text"] == questions[1]["text"]


def test_stateless_block_validates_plan_and_acl_and_never_writes_history(system, monkeypatch):
    owner, scope, kb, _ = system
    monkeypatch.setattr(search_core.models, "decompose_result", lambda *_: pytest.fail("Called LLM"))
    with scope() as conn:
        conn.exec_driver_sql("UPDATE chunks SET record_type='SUMMARY'")
    root = {"id": "q4", "text": "Часть", "type": "independent"}
    child = {"id": "q5", "text": "Уточнение", "type": "refinement", "parent": "q4"}
    body = {"question": "Первый вопрос", "kb_mode": "EXPLICIT", "kb_ids": [str(kb)],
            "block": [root, child], "stream": False}
    with TestClient(owner.app, base_url="https://test.internal") as visitor:
        for client in (visitor, owner):
            result = client.post("/api/search", json=body)
            assert result.status_code == 200, result.text
            [block] = result.json()["blocks"]
            assert block["sub_question_id"] == "q4" and block["findings"]
            assert "record_type" not in block["findings"][0] and "diagnostics" not in result.json()
        assert visitor.post("/api/search", json={**body, "stream": True}).status_code == 422
        assert visitor.post("/api/search", json={**body, "block": [root, {**root, "id": "q6"}]}).status_code == 422
        assert visitor.post("/api/search", json={**body, "block": [root, {**child, "parent": "q6"}]}).status_code == 422
        assert visitor.post("/api/search", json={**body, "kb_ids": [str(uuid4())]}).status_code == 403
        with scope() as conn:
            conn.exec_driver_sql("UPDATE knowledge_bases SET is_public=false")
        assert visitor.post("/api/search?show_close=true", json=body).status_code == 403
    assert owner.get("/api/search/sessions").json()["total"] == 0


def test_anonymous_decomposition_setting_applies_to_search_and_stateless_retry(system, monkeypatch):
    owner, _, _, _ = system
    read_settings = search.config.settings
    monkeypatch.setattr(search.config, "settings", lambda conn=None: {
        **read_settings(conn), "security.allow_anonymous_decomposition": False})
    def guarded(question, kbs, settings):
        assert not settings["models.llm.use_decomposition"]
        return search_core.models.as_is(question), None
    monkeypatch.setattr(search_core.models, "decompose_result", guarded)
    with TestClient(owner.app, base_url="https://test.internal") as visitor:
        reply = visitor.post("/api/search", json={"question": "Каков срок?", "stream": False})
        assert reply.status_code == 200 and reply.json()["mode"] == "as_is"
        reply = visitor.post("/api/search", json={"question": "Запрос", "stream": False, "block": [
            {"id": "q1", "text": "Текст", "type": "independent"},
            {"id": "q2", "text": "Условие", "type": "refinement", "parent": "q1"}]})
        assert reply.status_code == 403


def test_history_reads_past_maximum_page(system):
    client, scope, _, _ = system
    with scope() as conn:
        conn.execute(text("""
            WITH inserted AS (
                INSERT INTO search_sessions(id,user_id,kb_mode,kb_ids,created_at,last_run_at)
                SELECT gen_random_uuid(),u.id,'ALL','[]',now(),now()
                FROM users u CROSS JOIN generate_series(1,207) WHERE u.username='admin'
                RETURNING id
            )
            INSERT INTO search_revisions(id,session_id,revision_no,question,answer_snapshot,created_at,updated_at)
            SELECT gen_random_uuid(),id,1,'Общий запрос','{}',now(),now() FROM inserted
        """))
    url = "/api/search/sessions?limit=200&offset="
    first = client.get(url + "0").json()
    second = client.get(url + "200").json()
    assert first["total"] == second["total"] == 207
    assert (len(first["items"]), len(second["items"])) == (200, 7)
    assert len({item["id"] for item in first["items"] + second["items"]}) == 207
    assert client.get(url + str(1 << 63)).status_code == 422


def test_anonymous_public_scope_and_revocation(system):
    owner, scope, kid, _ = system
    with TestClient(owner.app, base_url="https://test.internal") as visitor:
        payload = {"question": "Запрос без истории", "stream": False}
        public = visitor.post("/api/search", json=payload)
        assert public.status_code == 200, public.text
        assert public.json()["blocks"][0]["findings"]
        with scope() as conn:
            conn.execute(text("UPDATE knowledge_bases SET is_public=false WHERE id=:id"), {"id": kid})
            assert conn.execute(text("SELECT count(*) FROM search_sessions")).scalar_one() == 0
        denied = visitor.post("/api/search", json={**payload, "kb_mode": "EXPLICIT", "kb_ids": [str(kid)]})
        assert denied.status_code == 403
        empty = visitor.post("/api/search", json=payload)
        assert empty.json()["blocks"][0]["findings"] == []
        assert visitor.get("/api/search/sessions").status_code == 401


def test_saved_link_resolves_exact_owned_revision_and_selected_bases(system):
    admin, scope, kid, _ = system
    other = uuid4()
    with scope() as conn:
        conn.execute(text("""INSERT INTO knowledge_bases(id,name,description,source_kind,source_path,status,
                     is_public,indexing_settings,created_at,updated_at) VALUES
                     (:id,'Вторая','Описание','SUBFOLDER','other','READY',true,'{}',now(),now())"""), {"id": other})
    response = admin.post("/api/admin/users", json={"username": "reader", "full_name": "Читатель", "role": "USER",
                          "password": "reader-password", "must_change_password": False})
    assert response.status_code == 200, response.text
    endpoint = "/api/search/sessions/resolve"
    original = {"question": "Первоначальная формулировка", "kb_mode": "EXPLICIT", "kb_ids": [str(kid)]}
    changed = {"question": "Редакция", "kb_mode": "EXPLICIT", "kb_ids": [str(other)]}
    with TestClient(admin.app, base_url="https://test.internal") as user:
        assert user.post(endpoint, json=original).status_code == 401
        login = user.post("/api/auth/login", json={"username": "reader", "password": "reader-password"})
        user.headers["X-CSRF-Token"] = login.json()["csrf_token"]
        assert user.post("/api/search", json={**original, "stream": False}).status_code == 200
        sid = user.get("/api/search/sessions").json()["items"][0]["id"]
        path = "/api/search/sessions/" + sid
        rid = user.get(path).json()["revisions"][0]["id"]
        expected = {"session_id": sid, "revision_id": rid}
        assert user.post(endpoint, json=original).json() == expected
        with scope() as conn:
            conn.execute(text("""UPDATE search_revisions SET answer_snapshot=answer_snapshot-'kb_mode'-'kb_ids'
                                 WHERE session_id=:sid"""), {"sid": sid})
        assert user.post(endpoint, json=original).json() == expected
        ticket = user.post(path + "/question", json=changed).json()
        assert "search.done" in user.get(ticket["stream_url"]).text
        detail = user.get(path).json()
        assert len(detail["revisions"]) == 2
        saved = [rev["answer_snapshot"] for rev in detail["revisions"]]
        assert [snap["kb_ids"] for snap in saved] == [original["kb_ids"], changed["kb_ids"]]
        assert user.post(endpoint, json=original).json() == expected
        assert user.post(endpoint, json=changed).json()["revision_id"] == detail["revisions"][1]["id"]
        assert user.post(endpoint, json={**original, "kb_ids": changed["kb_ids"]}).status_code == 404
        assert user.post(endpoint, json={**original, "kb_mode": "ALL", "kb_ids": []}).status_code == 404
        assert admin.post(endpoint, json=original).status_code == 404
        # A previously public source must disappear from the old selection and its fragments.
        with scope() as conn:
            conn.execute(text("UPDATE knowledge_bases SET is_public=false WHERE id=:id"), {"id": kid})
        assert user.post(endpoint, json=original).status_code == 404
        hidden = user.get(path).json()["revisions"][0]["answer_snapshot"]
        assert hidden["kb_ids"] == [] and hidden["used_kb_ids"] == [] and not hidden["blocks"][0]["findings"]
        assert user.get("/api/search/sessions").json()["total"] == 1


def test_representation_outage_and_recovery_across_rest_mcp_and_history(system, tmp_path):
    client, _, _, doc = system
    client.app.include_router(mcp.router)
    assert client.post("/api/me/key").status_code == 200
    key = client.post("/api/me/key/reveal", json={"password": "test-PASS-1234"}).json()["value"]
    query = {"question": "Когда передать отчёт?", "stream": False}
    response = client.post("/api/search", json=query)
    assert response.status_code == 200
    session = client.get("/api/search/sessions").json()["items"][0]["id"]

    def check(source_ok, md_ok):
        live = client.post("/api/search", json=query)
        assert live.status_code == 200, live.text
        via_mcp = client.post("/mcp", headers={"Authorization": "Bearer " + key}, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "librarian_search",
            "arguments": {"question": query["question"]}}})
        assert via_mcp.status_code == 200, via_mcp.text
        snapshot = client.get("/api/search/sessions/" + session).json()["revisions"][0]["answer_snapshot"]
        for payload in (live.json(), via_mcp.json()["result"]["structuredContent"], snapshot):
            [finding] = payload["blocks"][0]["findings"]
            assert finding["fragment"] == "Отчёт передаётся до 10 числа"
            assert finding["available"] == (source_ok or md_ok)
            links = finding["links"]
            if source_ok:
                assert links["source"].endswith(f"/api/documents/{doc}/source")
                assert client.get(links["source"]).status_code == 200
            else:
                assert links["source"] is None
            if md_ok:
                assert links["md"].endswith(f"/api/documents/md/{doc}/") and links["anchor"] == "#chunk-1"
                assert client.get(links["md"]).status_code == 200
            else:
                assert links["md"] is None and links["anchor"] is None
    entry, results = tmp_path / "entry", tmp_path / "results"
    moved_entry, moved_results = tmp_path / "entry-offline", tmp_path / "results-offline"
    check(True, True)
    results.rename(moved_results)
    check(True, False)
    entry.rename(moved_entry)
    check(False, False)
    moved_results.rename(results)
    check(False, True)
    moved_entry.rename(entry)
    check(True, True)
