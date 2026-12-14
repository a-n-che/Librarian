from contextlib import nullcontext
import json
from copy import deepcopy
from threading import Event
from types import SimpleNamespace
from time import monotonic
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app import config, documents, mcp, search, search_core as core, search_history as history, search_links, search_streams as streams
from app.contracts import validator
from app.errors import AppError, request_deadline
from app.transport import bind_contracts
from search_files import publish, volumes


def test_rrf_reranking_and_empty_refinement():
    a, b, c = "a", "b", "c"
    ranked = core.reciprocal_ranks([[{"chunk_id": a}, {"chunk_id": b}],
                                   [{"chunk_id": a}, {"chunk_id": c}]], 60)
    assert ranked == pytest.approx({a: 2/61, b: 1/62, c: 1/62})
    matched, missing = core.rerank(ranked, [{b: .030}, {"unrelated": .04}], .7, .3)
    assert matched[b] == pytest.approx(.7/62 + .3*.030)
    assert missing and "unrelated" not in matched
    assert core.rerank(ranked, [{}], .7, .3) == (ranked, True)


@pytest.mark.parametrize("weights, expected", [((7, 3), .7), ((.7, .3), .7), ((1, 1), .5),
                                               ((1e308, 1e308), .5), ((10**350, .3), 1),
                                               ((0, 9), 0), ((9, 0), 1)])
def test_relative_weights_and_unmatched_parent_fallback(weights, expected):
    scores, missing = core.rerank({"hit": 1}, [{"hit": .25}], *weights)
    assert not missing and scores["hit"] == pytest.approx(expected + (1 - expected) * .25)
    assert core.rerank({"hit": 1}, [{"another": 1}], *weights) == ({"hit": 1}, True)
    assert core.reciprocal_ranks([[{"chunk_id": "a"}]], 0) == {"a": 1}


def test_ten_results_three_per_document_thresholds_and_close():
    scores = {str(i): .03 - i/10000 for i in range(30)}
    records = {str(i): {"document_id": str(i//5)} for i in range(30)}
    settings = config.defaults()
    block = core.assemble_block("q1", scores, records, settings)
    assert block["status"] == "found"
    assert len(block["findings"]) == 10
    assert [f["document_id"] for f in block["findings"]].count("0") == 3
    assert core.assemble_block("q1", {"0": .015}, records, settings)["status"] == "partial"
    assert core.assemble_block("q1", {"0": .001}, records, settings)["findings"] == []
    assert core.assemble_block("q1", {"0": .001}, records, settings,
                               show_close=True)["status"] == "partial"


def test_explicit_denied_without_calling_search_or_metadata():
    actor = SimpleNamespace(kind="user", visible_kb_ids=lambda: ["one"])
    with pytest.raises(AppError) as denied:
        core.available_bases(actor, "EXPLICIT", ["two"])
    assert denied.value.status == 403
    with pytest.raises(AppError) as anonymous:
        core.available_bases(SimpleNamespace(kind="anonymous", can_search_anonymously=False), "ALL", [])
    assert anonymous.value.status == 401


def test_malformed_plans_are_validation_errors():
    for value in [None, {"mode": "as_is", "sub_questions": [{}]},
                  {"mode": "as_is", "sub_questions": [{"id": "q1", "type": "refinement",
                                                       "parent": "q7", "text": "Текст"}]}]:
        with pytest.raises(AppError) as bad:
            core.check_plan(value)
        assert bad.value.status == 422


@pytest.mark.parametrize("question", ["и в на", "the and of", "...?!"])
def test_stopwords_do_not_return_an_arbitrary_nearest_neighbour(pipeline, monkeypatch, question):
    def unexpected(*args, **kwargs):
        pytest.fail("A query without subject terms must not call an encoder, index, or LLM")
    monkeypatch.setattr(core.models, "embed", unexpected)
    monkeypatch.setattr(core.indexing, "search", unexpected)
    submit = core._submit
    def check(pool, *args, **kwargs):
        if pool is core._models:
            unexpected()
        return submit(pool, *args, **kwargs)
    monkeypatch.setattr(core, "_submit", check)
    answer = core.run_search(pipeline.actor, question)
    assert not answer["degraded"] and answer["blocks"][0]["status"] == "not_found"
    assert answer["blocks"][0]["findings"] == []


@pytest.mark.parametrize("keyword", ["длывеоруыколерывлкер", "длывеоруыколерывлкер?", "«ОСАГО»"])
def test_single_keyword_reaches_both_channels_verbatim(pipeline, monkeypatch, keyword):
    # A decoder's invented interpretation could otherwise turn nonsense into
    # vocabulary which *does* occur in the corpus, or change an identifier.
    submit = core._submit
    def check(pool, *args, **kwargs):
        assert pool is not core._models
        return submit(pool, *args, **kwargs)
    monkeypatch.setattr(core, "_submit", check)
    answer = core.run_search(pipeline.actor, keyword)
    assert not answer["degraded"]
    assert {kind for kind, opts in pipeline.calls if opts["text"] == keyword} == {"fulltext", "vector"}


@pytest.fixture
def pipeline(monkeypatch, tmp_path):
    kid, doc, chunk = [str(uuid4()) for _ in range(3)]
    actor = SimpleNamespace(user_id=str(uuid4()), kind="user", visible_kb_ids=lambda: [kid])
    settings = config.defaults()
    bases = [{"id": kid, "name": "Регламент", "description": "Сроки отчётности"}]
    finding = {"chunk_id": chunk, "document_id": doc, "kb_id": kid, "document_name": "Порядок.md",
               "kb_name": "Регламент", "available": True, "fragment": "До 10 числа", "heading_chain": [],
               "links": {"source": f"/api/documents/{doc}/source", "md": f"/api/documents/md/{doc}/",
                         "anchor": "#chunk-1"}, "kb_updating": True}
    roots = volumes(tmp_path, monkeypatch)
    archive = publish(roots, kid, "rules", "Порядок.md", "До 10 числа")
    row = {"document_id": doc, "kb_id": kid, "source_path": "Порядок.md", "kb_source": "rules",
           "source_kind": "SUBFOLDER", "archive_name": archive, "chunk_id": chunk, "seq": 1}
    monkeypatch.setattr(search_links, "_lookup", lambda *args: [row])
    calls, metrics = [], []
    monkeypatch.setattr(core, "available_bases", lambda *args: bases)
    monkeypatch.setattr(search, "available_bases", lambda *args: bases)
    monkeypatch.setattr(core.config, "settings", lambda: settings)
    monkeypatch.setattr(core.db, "tx", lambda: nullcontext(object()))
    monkeypatch.setattr(core, "increment", lambda name, *args, **kwargs: metrics.append(name))
    monkeypatch.setattr(core, "materialize", lambda scores, allowed: {chunk: deepcopy(finding)})
    monkeypatch.setattr(core.models, "embed", lambda texts, config: [[.1, .9]])
    def channel(kind, **kwargs):
        calls.append((kind, kwargs))
        return [{"chunk_id": chunk, "score": .9}]
    monkeypatch.setattr(core.indexing, "search", channel)
    monkeypatch.setattr(core.models, "decompose_result",
                        lambda question, *args: (core.models.as_is(question), None))
    return SimpleNamespace(kid=kid, chunk=chunk, doc=doc, finding=finding, calls=calls,
                           actor=actor, metrics=metrics, bases=bases)


def test_two_channels_use_hints_and_acl_and_shared_snapshot(pipeline):
    q1 = {"id": "q1", "type": "independent", "text": "Срок?", "search_hint": ["тайминг", "дата"],
          "kb_hints": ["Регламент", "Запрещённая база"]}
    q2 = {"id": "q2", "type": "independent", "text": "Ответственный?"}
    q3 = {"id": "q3", "type": "refinement", "parent": "q1", "text": "Для отдела"}
    events = []
    result = core.run_search(pipeline.actor, decomposition={"mode": "decomposed",
                             "sub_questions": [q1, q2, q3]}, on_event=lambda *args: events.append(args))
    assert not list(validator("answer_block").iter_errors(result))
    assert len(result["blocks"]) == 2 and result["used_kb_ids"] == [pipeline.kid]
    assert [block["findings"][0]["also_in_sub_question_id"] for block in result["blocks"]] == ["q2", "q1"]
    assert result["blocks"][0]["findings"][0]["kb_updating"] is True
    assert events[0][0] == "search.framework"
    assert all(params["kb_ids"] == [pipeline.kid] for _, params in pipeline.calls)
    assert any(kind == "vector" and "тайминг" in params["text"] for kind, params in pipeline.calls)
    assert any(kind == "fulltext" and params["text"] == "Срок?" and "тайминг" in params["hints"]
               for kind, params in pipeline.calls)
    assert "search_total" in pipeline.metrics


def test_relative_semantic_cutoff_uses_best_authorized_hit_and_preserves_lexical_evidence(pipeline, monkeypatch):
    # Cosines measured for the Russian BGE-M3 travel query and an incidental
    # mention of paid leave. A separate exact lexical hit still gets its vote.
    def search_channel(kind, **params):
        assert params["kb_ids"] == [pipeline.kid]
        if kind == "fulltext":
            return [{"chunk_id": "lexical", "score": 1.4}]
        if params.get("chunk_ids"):
            return [{"chunk_id": "leave", "score": .562}]
        return [{"chunk_id": "travel", "score": .731}, {"chunk_id": "leave", "score": .562}]
    monkeypatch.setattr(core.indexing, "search", search_channel)
    def ranked(close=False, relative=.8):
        cfg = {**config.defaults(), "search.vector_relative_cutoff": relative}
        return core.hybrid({"text": "Кто оплатит гостиницу?"}, [pipeline.kid], cfg,
                           monotonic() + 2, 40, {}, candidate_ids={"leave"}, show_close=close)[0]
    assert set(ranked()) == {"travel", "lexical"}
    assert set(ranked(close=True)) == set(ranked(relative=0)) == {"travel", "leave", "lexical"}


def test_large_answer_reads_past_one_document_and_original_candidate_window(pipeline, monkeypatch):
    settings = {**config.defaults(), "search.top_k": 125, "search.show_first": 77,
                "search.per_document_limit": 1, "search.threshold_found": .0005,
                "search.threshold_partial": .0001, "search.rrf_k": 1200}
    ids = [str(uuid4()) for _ in range(625)]
    docs = [pipeline.doc] * 500 + [str(uuid4()) for _ in range(125)]
    rows = {key: {**pipeline.finding, "document_id": doc, "chunk_id": key}
            for key, doc in zip(ids, docs)}
    depths = []
    def rank(kind, **params):
        assert params["kb_ids"] == [pipeline.kid]
        depths.append(params["top_k"])
        return [{"chunk_id": key, "score": 1 / n} for n, key in enumerate(ids[:params["top_k"]], 1)]
    embeddings = []
    monkeypatch.setattr(core.models, "embed", lambda phrases, settings: embeddings.append(phrases) or [[1.]])
    monkeypatch.setattr(core.indexing, "search", rank)
    monkeypatch.setattr(core, "materialize", lambda ranked, allowed: {key: rows[key].copy() for key in ranked})
    framework = []
    answer = core.run_search(pipeline.actor, "Длинный вопрос 🧭" * 300, active_settings=settings,
                             on_event=lambda name, data: framework.append(data) if name == "search.framework" else None)
    hits = answer["blocks"][0]["findings"]
    assert len(hits) == len({hit["document_id"] for hit in hits}) == 125
    assert hits[-1]["chunk_id"] == ids[623] and answer["show_first"] == framework[0]["show_first"] == 77
    assert set(depths) == {500, 1000} and len(embeddings) == 1
    validator("answer_block").validate(answer)


@pytest.mark.parametrize("phrase", ["\x00", "\ud800", " \n\t "])
def test_unstorable_or_empty_question_has_public_validation_error(phrase):
    with pytest.raises(AppError) as invalid:
        core.validate_question(phrase)
    assert invalid.value.status == 422


def test_large_plan_runs_every_block_through_bounded_worker_pool(pipeline, monkeypatch):
    questions = [{"id": f"q{n}", "type": "independent", "text": f"Вопрос {n}"} for n in range(1, 70)]
    batches = []
    real_wait = core.wait
    def observe(futures, **params):
        batches.append(len(futures))
        return real_wait(futures, **params)
    monkeypatch.setattr(core, "wait", observe)
    answer = core.run_search(pipeline.actor, decomposition={"mode": "decomposed", "sub_questions": questions})
    assert [b["sub_question_id"] for b in answer["blocks"]] == [q["id"] for q in questions]
    assert len(batches) >= 3 and max(batches) <= core.BLOCK_WORKERS


def test_deadline_propagates_to_model_channel_and_block_threads(pipeline, monkeypatch):
    seen = []
    def capture(fn):
        def wrapped(*args, **kwargs):
            seen.append(request_deadline.get())
            return fn(*args, **kwargs)
        return wrapped
    monkeypatch.setattr(core.models, "decompose_result", capture(core.models.decompose_result))
    monkeypatch.setattr(core.indexing, "search", capture(core.indexing.search))
    monkeypatch.setattr(core, "materialize", capture(core.materialize))
    parent = monotonic() + 5
    previous = request_deadline.set(parent)
    try:
        core.run_search(pipeline.actor, "Какой срок подачи?")
        assert len(seen) == 4 and all(limit == parent for limit in seen)
        assert request_deadline.get() == parent
    finally:
        request_deadline.reset(previous)


def test_model_setting_only_extends_searches_that_need_decomposition():
    settings = config.defaults()
    assert settings["models.llm.timeout_s"] == 8 and core.search_timeout(settings) == 10
    extended = {**settings, "models.llm.timeout_s": 60}
    assert core.search_timeout(extended) == 62
    assert core.search_timeout(extended, predecomposed=True) == 10
    for key, value in [("models.llm.mode", "off"), ("models.llm.use_decomposition", False),
                       ("models.llm.max_subquestions", 1)]:
        assert core.search_timeout({**extended, key: value}) == 10


def model_clock(monkeypatch, duration, midway=None):
    """Advance a virtual monotonic clock while respecting the actual Future timeout."""
    offset = [0.]
    waits = []
    submit = core._submit
    now = lambda: monotonic() + offset[0]
    for module in (core, search, streams):
        monkeypatch.setattr(module, "monotonic", now)
    def dispatch(pool, fn, *args, **kw):
        if pool is not core._models:
            return submit(pool, fn, *args, **kw)
        class ModelCall:
            def result(self, timeout):
                waits.append(timeout)
                offset[0] += min(duration, timeout)
                if midway:
                    midway()
                if duration > timeout:
                    raise TimeoutError
                return core.models.as_is(args[0]), None
            def cancel(self):
                return True
        return ModelCall()
    monkeypatch.setattr(core, "_submit", dispatch)
    return waits


def test_disabled_decomposition_does_not_wait_behind_running_models(pipeline, monkeypatch):
    settings = {**config.defaults(), "models.llm.mode": "off"}
    waits = model_clock(monkeypatch, 300)
    answer = core.run_search(pipeline.actor, "Срок подачи отчёта?", active_settings=settings)
    assert not waits
    assert answer["mode"] == "as_is" and not answer["degraded"] and "degraded_reason" not in answer


@pytest.mark.parametrize("channel,timeout,duration,degraded", [("REST", 45, 31, False), ("MCP", 45, 31, False),
                                                                ("REST", 45, 50, True), ("REST", 300, 59, False)])
def test_long_model_request_and_configured_fallback(pipeline, monkeypatch, channel, timeout, duration, degraded):
    cfg = {**config.defaults(), "models.llm.timeout_s": timeout}
    monkeypatch.setattr(config, "settings", lambda: cfg)
    monkeypatch.setattr(search.identity, "principal", lambda request: pipeline.actor)
    monkeypatch.setattr(mcp, "authenticate", lambda request: pipeline.actor)
    monkeypatch.setattr(history, "save_answer", lambda *a: None)
    monkeypatch.setattr(mcp.metrics, "increment", lambda *a: None)
    waits = model_clock(monkeypatch, duration)
    app = FastAPI()
    for router in (search.router, mcp.router, documents.router):
        app.include_router(router)
    bind_contracts(app)
    with TestClient(app) as browser:
        if channel == "REST":
            response = browser.post("/api/search", json={"question": "Какой срок подачи?", "stream": False})
            result = response.json()
        else:
            response = browser.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "librarian_search", "arguments": {"question": "Какой срок подачи?"}}})
            result = response.json()["result"]["structuredContent"]
        assert response.status_code == 200 and result["degraded"] is degraded
        assert result.get("degraded_reason") == ("timeout" if degraded else None)
        assert result["blocks"][0]["findings"]
        assert len(waits) == 1 and timeout - 1 < waits[0] <= timeout
        assert result["elapsed_ms"] / 1000 == pytest.approx(min(timeout, duration), abs=.25)


def test_long_anonymous_stream_keeps_ticket_and_snapshot(pipeline, monkeypatch):
    settings = {**config.defaults(), "models.llm.timeout_s": 180}
    monkeypatch.setattr(config, "settings", lambda: settings)
    actor = SimpleNamespace(kind="anonymous", role=None, user_id=None, can_search_anonymously=True,
                            visible_kb_ids=lambda: [pipeline.kid])
    monkeypatch.setattr(search.identity, "principal", lambda request: actor)
    started, resume = Event(), Event()
    def midway():
        started.set()
        assert resume.wait(5)
    waits = model_clock(monkeypatch, 130, midway)
    app = FastAPI()
    app.include_router(search.router)
    bind_contracts(app)
    with TestClient(app) as browser:
        response = browser.post("/api/search", json={"question": "Какой срок подачи?"})
        assert response.status_code == 200
        accepted = response.json()
        try:
            assert started.wait(5)
            header = response.headers["set-cookie"].lower()
            assert "max-age=302" in header
            feed = streams.lookup(accepted["search_id"], actor, browser.cookies.get("lb_search"))
            assert not feed.closed and feed.expires > streams.monotonic()
        finally:
            resume.set()
        replay = browser.get(accepted["stream_url"], headers={"Last-Event-ID": "1"})
        assert replay.status_code == 200 and "event: search.done" in replay.text
        assert "event: search.failed" not in replay.text and '"degraded":false' in replay.text
        assert len(waits) == 1 and 179 < waits[0] <= 180


@pytest.mark.parametrize("reason", ["invalid_response", "timeout", "context_length", "unavailable"])
def test_decomposition_failure_in_stream_events(pipeline, monkeypatch, reason):
    monkeypatch.setattr(core.models, "decompose_result", lambda q, *args: (core.models.as_is(q), reason))
    monkeypatch.setattr(search.identity, "principal", lambda _: pipeline.actor)
    monkeypatch.setattr(history, "save_answer", lambda *args: None)
    app = FastAPI()
    app.include_router(search.router)
    bind_contracts(app)
    with TestClient(app) as browser:
        ticket = browser.post("/api/search", json={"question": "Каков срок?"})
        replay = browser.get(ticket.json()["stream_url"])
        assert replay.status_code == 200
    payloads = {}
    for frame in replay.text.strip().split("\n\n"):
        lines = frame.splitlines()
        if len(lines) == 3:
            payloads[lines[1].removeprefix("event: ")] = json.loads(lines[2].removeprefix("data: "))
    for payload in (payloads["search.framework"], payloads["search.done"]):
        assert payload["degraded"] is True and payload["degraded_reason"] == reason


def test_llm_degradation_and_single_channel_failure(pipeline, monkeypatch):
    monkeypatch.setattr(core.models, "decompose_result", lambda question, *args:
                        (core.models.as_is(question), "unavailable"))
    answer = core.run_search(pipeline.actor, "Какой срок подачи?")
    assert answer["degraded"] and answer["mode"] == "as_is" and answer["degraded_reason"] == "unavailable"
    def unavailable(kind, **kwargs):
        if kind == "vector":
            raise RuntimeError("internal details")
        return []
    monkeypatch.setattr(core.indexing, "search", unavailable)
    with pytest.raises(AppError) as error:
        core.run_search(pipeline.actor, "Вопрос?")
    assert error.value.status == 503
    assert "internal details" not in error.value.message


def test_disabled_channels_differ_from_enabled_channel_failures(pipeline, monkeypatch):
    settings = config.defaults()
    settings["channels.vector.enabled"] = False
    monkeypatch.setattr(core.config, "settings", lambda: settings)
    def no_embedding(*args):
        pytest.fail("Disabled vector channel must not run inference")
    monkeypatch.setattr(core.models, "embed", no_embedding)
    only_lexical = core.run_search(pipeline.actor, "Срок")
    assert only_lexical["blocks"][0]["status"] == "partial"
    assert [kind for kind, _ in pipeline.calls] == ["fulltext"]
    settings["channels.fulltext.enabled"] = False
    with pytest.raises(AppError, match="отключены") as error:
        core.run_search(pipeline.actor, "Срок")
    assert error.value.status == 503
    monkeypatch.setattr(core, "available_bases", lambda *a: [])
    assert core.run_search(pipeline.actor, "Срок")["blocks"][0]["status"] == "not_found"
    monkeypatch.setattr(core, "available_bases", lambda *a: pipeline.bases)
    settings["channels.vector.enabled"] = True
    monkeypatch.setattr(core.models, "embed", lambda *a: [[.1, .9]])
    assert core.run_search(pipeline.actor, "Срок")["blocks"][0]["status"] == "partial"
    assert [kind for kind, _ in pipeline.calls] == ["fulltext", "vector"]


def test_history_preserves_deleted_document_and_hides_revoked_base(pipeline, monkeypatch):
    snap = core.run_search(pipeline.actor, "Вопрос?")
    revoked = str(uuid4())
    other = {**pipeline.finding, "kb_id": revoked, "fragment": "закрытый текст", "score": .025}
    snap["blocks"][0]["findings"].append(other)
    snap["used_kb_ids"].append(revoked)
    history.mask_snapshot(snap, {pipeline.kid}, {pipeline.kid: {"name": "Регламент"},
                          revoked: {"name": "Закрытая база"}})
    monkeypatch.setattr(search_links, "_lookup", lambda *args: [])
    search_links.refresh(snap["blocks"][0]["findings"], {pipeline.kid})
    assert snap["used_kb_ids"] == [pipeline.kid]
    [stored] = snap["blocks"][0]["findings"]
    assert stored["fragment"] == "До 10 числа" and not stored["available"]
    assert stored["links"] == {"md": None, "source": None, "anchor": None}
    assert validator("answer_block").is_valid(snap)


def test_anonymous_stream_creator_replay_and_no_history(pipeline, monkeypatch):
    class Visitor:
        kind, user_id, can_search_anonymously = "anonymous", None, True
        def visible_kb_ids(self):
            return [pipeline.kid]
    monkeypatch.setattr(search.identity, "principal", lambda request: Visitor())
    saved = []
    monkeypatch.setattr(history, "save_answer", lambda *args: saved.append(args))
    api = FastAPI()
    api.include_router(search.router)
    @api.exception_handler(AppError)
    async def handler(request, exc):
        return JSONResponse(exc.payload(), status_code=exc.status)
    with TestClient(api) as browser, TestClient(api) as stranger:
        created = browser.post("/api/search", json={"question": "Срок?"})
        assert created.status_code == 200
        url = created.json()["stream_url"]
        assert stranger.get(url).status_code == 403
        replay = browser.get(url, headers={"last-event-id": "1"})
        assert replay.status_code == 200
        assert "search.accepted" not in replay.text and "search.framework" in replay.text
        assert "event: search.block" in replay.text and "event: search.done" in replay.text
        assert '"diagnostics"' not in replay.text
        assert browser.get(url).status_code == 404
        sync = browser.post("/api/search", json={"question": "Срок?", "stream": False})
        assert sync.status_code == 200 and validator("answer_block").is_valid(sync.json())
    assert not saved


def test_completed_stream_wait_and_safe_frames():
    feed = streams.Stream(owner="owner", visible=set())
    feed.send("search.accepted", {"search_id": "id"})
    feed.send("search.done", {"elapsed_ms": 12})
    events, closed = feed.receive(1)
    assert closed and [x[0] for x in events] == ["search.done"]
    assert "\nevent: injected" not in streams.frame(2, "search.block", {"fragment": "\nevent: injected"})
