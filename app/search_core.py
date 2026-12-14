"""The shared REST, SSE and MCP search pipeline."""

from collections import Counter, defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextvars import copy_context
from copy import deepcopy
from fractions import Fraction
from time import monotonic

from sqlalchemy import text

from app import config, db, errors, indexing, models, search_links
from app.contracts import validator
from app.errors import AppError, request_deadline
from app.metrics import increment
from app.search_terms import content_terms, needs_decomposition
from app.search_timeouts import RETRIEVAL_SECONDS


BLOCK_WORKERS = 24
_blocks = ThreadPoolExecutor(max_workers=BLOCK_WORKERS, thread_name_prefix="search-block")
_channels = ThreadPoolExecutor(max_workers=48, thread_name_prefix="search-channel")
_models = ThreadPoolExecutor(max_workers=8, thread_name_prefix="decomposition")
_UPDATING = {"IN_QUEUE", "SCANNING", "CONVERTING", "INDEXING"}
FAST_SEARCH_TIMEOUT = 10


def _model_wait(settings, predecomposed):
    if (predecomposed or settings["models.llm.mode"] == "off"
            or not settings["models.llm.use_decomposition"] or settings["models.llm.max_subquestions"] == 1):
        return 0
    return settings["models.llm.timeout_s"]


def search_timeout(settings, *, predecomposed=False):
    return max(FAST_SEARCH_TIMEOUT, _model_wait(settings, predecomposed) + RETRIEVAL_SECONDS)


def search_settings(principal, settings):
    if principal.kind == "anonymous" and not settings.get("security.allow_anonymous_decomposition", True):
        return {**settings, "models.llm.use_decomposition": False}
    return settings


def _submit(pool, call, *args, **kwargs):
    # SQL statement timeouts and the request ID follow search work onto its pools.
    return pool.submit(copy_context().run, call, *args, **kwargs)


def time_left(deadline):
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError
    return remaining


def check_text_encoding(value):
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise AppError(422, "invalid_question", "Вопрос содержит некорректный символ Unicode.") from exc
    if "\x00" in value:
        raise AppError(422, "invalid_question", "Вопрос содержит нулевой символ.")


def validate_question(value):
    if not isinstance(value, str) or not value.strip():
        raise AppError(422, "invalid_question", "Введите вопрос.")
    check_text_encoding(value)
    return value.strip()


def available_bases(actor, mode, ids):
    if actor.kind == "anonymous" and not actor.can_search_anonymously:
        raise AppError(401, "unauthorized", "Для поиска требуется вход.")
    if mode not in {"AUTO", "ALL", "EXPLICIT"}:
        raise AppError(422, "invalid_kb_mode", "Неизвестный режим выбора баз.")
    allowed = set(map(str, actor.visible_kb_ids()))
    chosen = set(map(str, ids or []))
    if mode == "EXPLICIT":
        if not chosen:
            raise AppError(422, "empty_kb_selection", "Выберите базу знаний.")
        if chosen - allowed:
            raise AppError(403, "forbidden", "Нет доступа к выбранной базе знаний.")
        allowed = chosen
    if not allowed:
        return []
    with db.tx() as conn:
        return [dict(row) for row in conn.execute(text("""
            SELECT id::text AS id, name, description FROM knowledge_bases
            WHERE id = ANY(CAST(:ids AS uuid[])) ORDER BY name, id
        """), {"ids": list(allowed)}).mappings()]


def select_bases(question, bases, mode):
    hints = set(question.get("kb_hints", [])) if mode == "AUTO" else set()
    matches = [kb["id"] for kb in bases if kb["name"] in hints or kb["id"] in hints]
    return matches or [kb["id"] for kb in bases]


def reciprocal_ranks(rankings, k):
    scores = defaultdict(float)
    for ranking in rankings:
        # A duplicate within a channel must not acquire a second vote.
        seen = set()
        for rank, hit in enumerate(ranking, 1):
            chunk = str(hit["chunk_id"])
            if chunk not in seen:
                scores[chunk] += 1 / (k + rank)
                seen.add(chunk)
    return dict(scores)


def rerank(parents, refinements, parent_weight, refinement_weight):
    matches = [scores for scores in refinements if parents.keys() & scores.keys()]
    if not matches:
        return parents.copy(), bool(refinements)
    parent_weight, refinement_weight = normalized_weights(parent_weight, refinement_weight)
    combined = {
        chunk: parent_weight * score + refinement_weight *
        sum(ref.get(chunk, 0) for ref in matches) / len(matches)
        for chunk, score in parents.items()
    }
    return combined, len(matches) != len(refinements)


def normalized_weights(parent, refinement):
    # Exact ratios accept large JSON integers mixed with finite floating-point
    # weights. Only the normalized results, each in [0, 1], need to fit a float.
    parent, refinement = Fraction(parent), Fraction(refinement)
    scale = max(parent, refinement)
    parent, refinement = parent / scale, refinement / scale
    total = parent + refinement
    return float(parent / total), float(refinement / total)


def hybrid(query, kb_ids, settings, deadline, limit, embeddings, candidate_ids=None, diagnostics=None,
           show_close=False):
    if not kb_ids:
        return {}, 0
    use_vector = settings["channels.vector.enabled"]
    use_fulltext = settings["channels.fulltext.enabled"]
    if not use_vector and not use_fulltext:
        raise AppError(503, "search_disabled", "Оба поисковых канала отключены в настройках.")
    if not content_terms(query["text"]):
        return {}, 0
    phrase = " ".join([query["text"], *query.get("search_hint", [])])
    def vector_search():
        if phrase not in embeddings:
            embeddings[phrase] = models.embed([phrase], settings)[0]
        time_left(deadline)
        return retrieve("vector", vector=embeddings[phrase])
    def retrieve(kind, **params):
        opts = dict(kb_ids=kb_ids, text=phrase, top_k=limit, settings=settings, **params)
        if kind == "fulltext":
            opts.update(text=query["text"], hints=query.get("search_hint", ()))
        ranking = indexing.search(kind, **opts)
        if candidate_ids:
            opts.update(top_k=len(candidate_ids), chunk_ids=list(candidate_ids))
            targeted = indexing.search(kind, **opts)
            # Incorporate candidates rescued by the targeted search using the channel's native score.
            hits = {str(hit["chunk_id"]): hit for hit in [*ranking, *targeted]}
            ranking = sorted(hits.values(), key=lambda h: (-h["score"], str(h["chunk_id"])))
        if kind == "vector" and ranking and not show_close:
            # Compare to the best authorized hit across both lookups. A strong
            # leader can otherwise be followed by merely adjacent topics.
            cutoff = ranking[0]["score"] * settings["search.vector_relative_cutoff"]
            if cutoff > 0:
                ranking = [hit for hit in ranking if hit["score"] >= cutoff]
        return ranking
    futures = {}
    if use_vector:
        futures[_submit(_channels, vector_search)] = "vector"
    if use_fulltext:
        futures[_submit(_channels, retrieve, "fulltext")] = "fulltext"
    try:
        rankings = [future.result(timeout=time_left(deadline)) for future in futures]
        if diagnostics is not None:
            for kind, ranking in zip(futures.values(), rankings):
                for hit in ranking:
                    scores = diagnostics.setdefault(str(hit["chunk_id"]), {"vector": None, "fulltext": None})
                    scores[kind] = hit["score"]
    except (TimeoutError, AppError):
        raise
    except Exception as exc:
        raise AppError(503, "search_unavailable", "Поисковый канал недоступен.") from exc
    finally:
        for future in futures:
            future.cancel()
    k = settings["search.rrf_k"]
    open_channels = sum(len(ranking) >= limit for ranking in rankings)
    return reciprocal_ranks(rankings, k), open_channels / (k + limit + 1)


def materialize(scores, allowed):
    if not scores or not allowed:
        return {}
    with db.tx() as conn:
        rows = conn.execute(text("""
            SELECT c.id::text AS chunk_id, d.id::text AS document_id, k.id::text AS kb_id,
                   d.file_name AS document_name, k.name AS kb_name, c.body AS fragment,
                   c.heading_chain, k.status, c.record_type
            FROM chunks c JOIN documents d ON d.id=c.document_id AND d.kb_id=c.kb_id
            JOIN knowledge_bases k ON k.id=c.kb_id
            WHERE c.id=ANY(CAST(:chunks AS uuid[])) AND k.id=ANY(CAST(:kbs AS uuid[]))
              AND d.status <> 'MISSING'
        """), {"chunks": list(scores), "kbs": list(allowed)}).mappings().all()
    findings = {}
    for row in rows:
        item = dict(row)
        item["kb_updating"] = item.pop("status") in _UPDATING
        findings[item["chunk_id"]] = item
    return findings


def assemble_block(question_id, scores, records, settings, missing_ref=False, show_close=False):
    findings = []
    counts = Counter()
    for chunk, score in sorted(scores.items(), key=lambda pair: (-pair[1], pair[0])):
        if score <= 0 or (score < settings["search.threshold_partial"] and not show_close):
            break
        item = records.get(chunk)
        if not item or counts[item["document_id"]] >= settings["search.per_document_limit"]:
            continue
        findings.append({**item, "score": score})
        counts[item["document_id"]] += 1
        if len(findings) == settings["search.top_k"]:
            break
    status = "not_found"
    if findings:
        status = "found" if findings[0]["score"] >= settings["search.threshold_found"] else "partial"
    return {"sub_question_id": question_id, "findings": findings, "status": status,
            "refinement_note": "Уточнение не найдено" if missing_ref else None}


def search_block(parent, children, bases, mode, settings, deadline, show_close=False, diagnostics=None):
    selected = select_bases(parent, bases, mode)
    child_bases = [(q, select_bases(q, bases, mode)) for q in children]
    used = set(selected)
    for _, keys in child_bases:
        used.update(keys)
    embeddings = {}
    depth = settings["search.top_k"] * 4
    while True:
        time_left(deadline)
        candidates, tail = hybrid(parent, selected, settings, deadline, depth, embeddings, diagnostics=diagnostics,
                                  show_close=show_close)
        refinements = [hybrid(q, keys, settings, deadline, depth, embeddings, candidate_ids=candidates,
                              show_close=show_close)[0]
                       for q, keys in child_bases] if candidates else []
        scores, missing = rerank(candidates, refinements, settings["search.parent_weight"],
                                 settings["search.refinement_weight"])
        records = materialize(scores, selected)
        block = assemble_block(parent["id"], scores, records, settings, missing or (bool(children) and not candidates),
                               show_close)
        if not tail or len(block["findings"]) == settings["search.top_k"]:
            break
        if not show_close and not can_fill_block(block, candidates, records, tail, children, settings):
            break
        depth *= 2
    for chunk, finding in records.items():
        record_type = finding.pop("record_type", None)
        if diagnostics is not None and chunk in diagnostics:
            diagnostics[chunk]["record_type"] = record_type
    for finding in block["findings"]:
        finding.pop("record_type", None)
    search_links.refresh(block["findings"], selected)
    if diagnostics is not None:
        exposed = {f["chunk_id"] for f in block["findings"]}
        for chunk in diagnostics.keys() - exposed:
            del diagnostics[chunk]
    return block, used


def can_fill_block(block, candidates, records, tail, children, settings):
    """Bound the scores of unexamined chunks before reading deeper engine pages."""
    threshold = settings["search.threshold_partial"]
    parent, refinement = normalized_weights(settings["search.parent_weight"], settings["search.refinement_weight"])
    channels = int(settings["channels.vector.enabled"]) + int(settings["channels.fulltext.enabled"])
    best_child = channels / (settings["search.rrf_k"] + 1)
    def eligible(parent_bound):
        # Missing refinements fall back to the parent's full score.
        return (parent_bound >= threshold or
                (children and parent * parent_bound + refinement * best_child >= threshold))
    if eligible(tail):
        return True
    exposed = {f["chunk_id"] for f in block["findings"]}
    counts = Counter(f["document_id"] for f in block["findings"])
    return any(chunk not in exposed and counts[item["document_id"]] < settings["search.per_document_limit"]
               and eligible(candidates[chunk] + tail) for chunk, item in records.items() if chunk in candidates)


def annotate_duplicates(blocks):
    seen = defaultdict(list)
    for block in blocks:
        for finding in block["findings"]:
            seen[finding["chunk_id"]].append(block["sub_question_id"])
    changed = set()
    for block in blocks:
        key = block["sub_question_id"]
        for finding in block["findings"]:
            other = next((n for n in seen[finding["chunk_id"]] if n != key), None)
            if finding.get("also_in_sub_question_id") != other:
                finding["also_in_sub_question_id"] = other
                changed.add(key)
    return changed


def check_plan(plan):
    if not validator("decomposition").is_valid(plan):
        raise AppError(422, "invalid_decomposition", "Некорректная структура подвопросов.")
    questions = plan["sub_questions"]
    for question in questions:
        validate_question(question["text"])
        for hint in (*question.get("search_hint", []), *question.get("kb_hints", [])):
            check_text_encoding(hint)
    independent = {q["id"] for q in questions if q["type"] == "independent"}
    if (not independent
            or len({q["id"] for q in questions}) != len(questions)
            or any(q.get("parent") not in independent if q["type"] == "refinement"
                   else q.get("parent") is not None for q in questions)):
        raise AppError(422, "invalid_decomposition", "Некорректная структура подвопросов.")


def run_search(principal, question=None, kb_mode="AUTO", kb_ids=(), *, decomposition=None,
               on_event=None, show_close=False, prepared_bases=None, diagnostics=None, active_settings=None):
    settings = search_settings(principal, config.settings() if active_settings is None else active_settings)
    budget = search_timeout(settings, predecomposed=decomposition is not None)
    if _model_wait(settings, predecomposed=decomposition is not None):
        errors.allow_model_wait(budget)
    outer = request_deadline.get()
    deadline = monotonic() + budget
    if outer is not None:
        deadline = min(deadline, outer)
    token = request_deadline.set(deadline)
    try:
        return _run_search(principal, question, kb_mode, kb_ids, decomposition, on_event,
                           show_close, prepared_bases, diagnostics, deadline, settings)
    except AppError as exc:
        if exc.code == "CORE_TIMEOUT" and (outer is None or deadline < outer):
            raise AppError(503, "search_timeout", "Превышено время поиска.") from exc
        raise
    finally:
        request_deadline.reset(token)


def _run_search(principal, question, kb_mode, kb_ids, decomposition, on_event, show_close,
                prepared_bases, diagnostics, deadline, settings):
    start = monotonic()
    emit = on_event or (lambda *_: None)
    if decomposition is None:
        question = validate_question(question)
    else:
        check_plan(decomposition)
    bases = available_bases(principal, kb_mode, kb_ids) if prepared_bases is None else prepared_bases
    if decomposition is not None:
        plan, reason = deepcopy(decomposition), None
    elif not needs_decomposition(question):
        # A literal lookup has no subquestions. Preserve the user's exact input.
        plan, reason = models.as_is(question), None
    elif not _model_wait(settings, predecomposed=False):
        # Decomposition is disabled. A saturated generation pool must not
        # turn this ordinary as-is result into a timeout.
        plan, reason = models.decompose_result(question, [], settings)
    else:
        future = _submit(_models, models.decompose_result, question,
                         bases if kb_mode == "AUTO" else [], settings)
        try:
            model_wait_s = min(settings["models.llm.timeout_s"], max(0, time_left(deadline) - RETRIEVAL_SECONDS))
            plan, reason = future.result(timeout=model_wait_s)
        except TimeoutError:
            future.cancel()
            plan, reason = models.as_is(question), "timeout"
    decomposition_status = {"degraded": reason is not None}
    if reason is not None:
        decomposition_status["degraded_reason"] = reason
    # An early model response must not leave a long model timeout on channel I/O.
    deadline = min(deadline, monotonic() + FAST_SEARCH_TIMEOUT)
    request_deadline.set(deadline)  # run_search restores the caller's context in its finally block.
    questions = plan["sub_questions"]
    parents = [q for q in questions if q["type"] == "independent"]
    children = defaultdict(list)
    for q in questions:
        if q.get("parent") is not None:
            children[q["parent"]].append(q)
    emit("search.framework", {"mode": plan["mode"], "sub_questions": questions,
                              **decomposition_status, "show_first": settings["search.show_first"]})
    futures = {}
    blocks = {}
    used = set()
    pending_parents = iter(parents)
    try:
        while len(blocks) < len(parents):
            while len(futures) < BLOCK_WORKERS:
                parent = next(pending_parents, None)
                if parent is None:
                    break
                key = parent["id"]
                details = diagnostics.setdefault(key, {}) if diagnostics is not None else None
                task = _submit(_blocks, search_block, parent, children[key], bases, kb_mode, settings,
                               deadline, show_close, details)
                futures[task] = key
            finished, _ = wait(futures, timeout=time_left(deadline), return_when=FIRST_COMPLETED)
            if not finished:
                raise TimeoutError
            changed = set()
            for task in finished:
                key = futures.pop(task)
                block, scanned = task.result()
                blocks[key] = block
                used.update(scanned)
                changed.add(key)
            if on_event:
                ordered = [blocks[p["id"]] for p in parents if p["id"] in blocks]
                changed.update(annotate_duplicates(ordered))
                for item in ordered:
                    if item["sub_question_id"] in changed:
                        emit("search.block", deepcopy(item))
        time_left(deadline)
    except TimeoutError as exc:
        raise AppError(503, "search_timeout", "Превышено время поиска.") from exc
    finally:
        for task in futures:
            task.cancel()
    ordered = [blocks[p["id"]] for p in parents]
    if not on_event:
        annotate_duplicates(ordered)
    answer = {"schema_version": "1.1.0", "mode": plan["mode"], "sub_questions": questions,
              "blocks": ordered, "used_kb_ids": sorted(used),
              "elapsed_ms": int((monotonic()-start)*1000), **decomposition_status,
              "show_first": settings["search.show_first"]}
    if used - set(map(str, principal.visible_kb_ids())):
        raise AppError(403, "forbidden", "Права доступа к базе изменились.")
    validator("answer_block").validate(answer)
    with db.tx() as conn:
        increment("search_total", conn=conn)
        increment("search_latency_sum_ms", answer["elapsed_ms"], conn=conn)
        if not any(b["findings"] for b in answer["blocks"]):
            increment("search_empty", conn=conn)
        if answer["mode"] == "as_is":
            increment("search_as_is", conn=conn)
    return answer
