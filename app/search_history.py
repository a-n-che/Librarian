"""Owned search sessions, immutable revisions and in-place block retries."""

import json
from copy import deepcopy
from time import monotonic

from sqlalchemy import text

from app import config, db, search_links
from app.contracts import validator
from app.errors import AppError
from app.search_core import FAST_SEARCH_TIMEOUT, annotate_duplicates, available_bases, search_block, validate_question


def not_found():
    return AppError(404, "not_found", "Запись истории или блок не найден.")


def session(conn, owner, session_id, *, lock=False):
    query = """SELECT id, kb_mode, kb_ids, revision_count, created_at, last_run_at
               FROM search_sessions WHERE id=:id AND user_id=:owner"""
    row = conn.execute(text(query + (" FOR UPDATE" if lock else "")),
                       {"id": session_id, "owner": owner}).mappings().one_or_none()
    if row is None:
        raise not_found()
    return dict(row)


def save_answer(owner, session_id, is_revision, question, mode, kb_ids, answer):
    selection = {"kb_mode": mode, "kb_ids": sorted(set(map(str, kb_ids))) if mode == "EXPLICIT" else []}
    # 1.2.0 validates stored revisions against a closed schema on a block retry.
    # Keep the per-request diagnostic in the live response.
    snapshot = {**answer, **selection}
    snapshot.pop("degraded_reason", None)
    with db.tx() as conn:
        params = {"id": session_id, "owner": owner, "mode": mode,
                  "kbs": json.dumps(selection["kb_ids"])}
        if is_revision:
            stored = session(conn, owner, session_id, lock=True)
            number = stored["revision_count"] + 1
            # The session's current selection still describes the last legacy
            # revision at this point. Earlier revisions may have used other bases.
            conn.execute(text("""
                UPDATE search_revisions SET answer_snapshot = answer_snapshot || CAST(:selection AS jsonb)
                WHERE session_id=:id AND revision_no=:previous AND NOT (answer_snapshot ? 'kb_mode')
            """), {"id": session_id, "previous": number - 1, "selection": json.dumps({
                "kb_mode": stored["kb_mode"], "kb_ids": stored["kb_ids"] if stored["kb_mode"] == "EXPLICIT" else []})})
            conn.execute(text("""
                UPDATE search_sessions SET revision_count=:number, last_run_at=now(),
                    kb_mode=:mode, kb_ids=CAST(:kbs AS jsonb) WHERE id=:id
            """), {**params, "number": number})
        else:
            number = 1
            conn.execute(text("""
                INSERT INTO search_sessions(id,user_id,kb_mode,kb_ids,created_at,last_run_at)
                VALUES (:id,:owner,:mode,CAST(:kbs AS jsonb),now(),now())
            """), params)
        conn.execute(text("""
            INSERT INTO search_revisions(id,session_id,revision_no,question,
                                         answer_snapshot,created_at,updated_at)
            VALUES (:rev,:id,:number,:question,CAST(:snapshot AS jsonb),now(),now())
        """), {"rev": db.uuid7(), "id": session_id, "number": number,
               "question": question, "snapshot": json.dumps(snapshot, ensure_ascii=False)})


def resolve(actor, question, mode, kb_ids):
    question = validate_question(question)
    selected = set(map(str, kb_ids))
    visible = set(map(str, actor.visible_kb_ids()))
    if mode == "EXPLICIT" and (not selected or selected - visible):
        raise not_found()
    if mode != "EXPLICIT" and selected:
        raise AppError(422, "invalid_kb_selection", "Список баз применяется только при явном выборе.")
    with db.tx() as conn:
        match = conn.execute(text("""
            SELECT s.id AS session_id,r.id AS revision_id
            FROM search_sessions s JOIN search_revisions r ON r.session_id=s.id
            JOIN search_revisions latest ON latest.session_id=s.id AND latest.revision_no=s.revision_count
            WHERE s.user_id=:owner AND r.question=:question
              AND COALESCE(r.answer_snapshot->>'kb_mode', s.kb_mode::text)=:mode
              AND (:mode <> 'EXPLICIT' OR (
                    COALESCE(r.answer_snapshot->'kb_ids',s.kb_ids) @> CAST(:selected AS jsonb)
                AND COALESCE(r.answer_snapshot->'kb_ids',s.kb_ids) <@ CAST(:selected AS jsonb)))
              AND (r.answer_snapshot ? 'kb_mode' OR (
                    NOT (latest.answer_snapshot ? 'kb_mode')
                AND COALESCE(r.answer_snapshot->'used_kb_ids','[]'::jsonb) <@ CAST(:visible AS jsonb)
                AND (r.revision_no=s.revision_count OR :mode <> 'EXPLICIT' OR
                     (r.answer_snapshot->'used_kb_ids' @> CAST(:selected AS jsonb) AND
                      r.answer_snapshot->'used_kb_ids' <@ CAST(:selected AS jsonb)))))
            ORDER BY r.created_at DESC,r.id DESC LIMIT 1
        """), {"owner": actor.user_id, "question": question, "mode": mode,
               "selected": json.dumps(sorted(selected)), "visible": json.dumps(sorted(visible))}).mappings().first()
    if match is None:
        raise not_found()
    return dict(match)


def list_sessions(owner, q, limit, offset):
    source = """ FROM search_sessions s JOIN search_revisions r
                 ON r.session_id=s.id AND r.revision_no=s.revision_count
                 WHERE s.user_id=:owner AND strpos(lower(r.question),lower(:q))>0"""
    params = {"owner": owner, "q": q, "limit": limit, "offset": offset}
    with db.tx() as conn:
        total = conn.execute(text("SELECT count(*)" + source), params).scalar_one()
        rows = conn.execute(text("""
            SELECT s.id,s.revision_count,s.created_at,s.last_run_at,r.question"""
            + source + " ORDER BY s.last_run_at DESC,s.id DESC LIMIT :limit OFFSET :offset"),
            params).mappings().all()
    return {"items": [dict(row) for row in rows], "total": total}


def mask_snapshot(snapshot, visible, bases):
    """Deleted sources remain in an owner's snapshot. Revoked live bases cannot leak content."""
    hidden = set(bases) - visible
    snapshot["used_kb_ids"] = [kb for kb in snapshot.get("used_kb_ids", []) if kb not in hidden]
    if "kb_ids" in snapshot:
        snapshot["kb_ids"] = [kb for kb in snapshot["kb_ids"] if kb in visible]
    forbidden_names = {bases[kb]["name"] for kb in hidden}
    for question in snapshot.get("sub_questions", []):
        if "kb_hints" in question:
            question["kb_hints"] = [hint for hint in question["kb_hints"]
                                    if hint not in hidden and hint not in forbidden_names]
    for block in snapshot["blocks"]:
        block["findings"] = [item for item in block["findings"] if item["kb_id"] not in hidden]
        if not block["findings"]:
            block["status"] = "not_found"
    annotate_duplicates(snapshot["blocks"])


def get_detail(actor, session_id):
    visible = set(map(str, actor.visible_kb_ids()))
    with db.tx() as conn:
        result = session(conn, actor.user_id, session_id)
        result["show_first"] = config.settings(conn)["search.show_first"]
        revisions = [dict(r) for r in conn.execute(text("""
            SELECT id,question,created_at,updated_at,answer_snapshot
            FROM search_revisions WHERE session_id=:id ORDER BY revision_no
        """), {"id": session_id}).mappings()]
        kbs = set(map(str, result["kb_ids"]))
        for revision in revisions:
            snap = revision["answer_snapshot"]
            kbs.update(snap.get("used_kb_ids", []))
            kbs.update(snap.get("kb_ids", []))
            for block in snap["blocks"]:
                for finding in block["findings"]:
                    kbs.add(finding["kb_id"])
        bases = {str(row["id"]): row for row in conn.execute(text("""
            SELECT id,name,updated_at FROM knowledge_bases WHERE id=ANY(CAST(:ids AS uuid[]))
        """), {"ids": list(kbs)}).mappings()}
    result["kb_ids"] = [kb for kb in result["kb_ids"] if kb not in bases or kb in visible]
    for rev in revisions:
        snap = rev["answer_snapshot"]
        stamp = rev.pop("updated_at")
        rev["bases_updated"] = any(kb not in bases or bases[kb]["updated_at"] > stamp
                                   for kb in snap.get("used_kb_ids", []) if kb not in bases or kb in visible)
        mask_snapshot(snap, visible, bases)
    search_links.refresh([hit for rev in revisions for block in rev["answer_snapshot"]["blocks"]
                          for hit in block["findings"]], visible)
    result["question"] = revisions[-1]["question"]
    result["revisions"] = revisions
    return result


def latest_revision(conn, stored):
    return conn.execute(text("""
        SELECT id, answer_snapshot FROM search_revisions
        WHERE session_id=:id AND revision_no=:n
    """), {"id": stored["id"], "n": stored["revision_count"]}).mappings().one()


def retry(actor, session_id, question_id, changes, show_close):
    with db.tx() as conn:
        original = session(conn, actor.user_id, session_id)
        revision = latest_revision(conn, original)
    snapshot = revision["answer_snapshot"]
    old_questions = snapshot["sub_questions"]
    members = {q["id"]: deepcopy(q) for q in old_questions
               if q["id"] == question_id or q.get("parent") == question_id}
    if question_id not in members or members[question_id]["type"] != "independent":
        raise not_found()
    edited_ids = set()
    for change in changes:
        key = change["id"]
        current = members.get(key)
        if (not current or key in edited_ids or change.get("type", current["type"]) != current["type"]
                or change.get("parent", current.get("parent")) != current.get("parent")):
            raise AppError(422, "invalid_sub_question", "Можно править формулировки и поисковые подсказки этого блока.")
        edited_ids.add(key)
        phrase = validate_question(change["text"])
        if phrase != current["text"]:
            current.setdefault("original_text", current["text"])
            current["text"] = phrase
            current.pop("search_hint", None)
            current.pop("kb_hints", None)
        if "search_hint" in change:
            current["search_hint"] = [validate_question(hint) for hint in change["search_hint"]]
    bases = available_bases(actor, original["kb_mode"], original["kb_ids"])
    settings = config.settings()
    children = [q for q in members.values() if q.get("parent") == question_id]
    try:
        new_block, scanned = search_block(members[question_id], children, bases, original["kb_mode"],
                                          settings, monotonic() + FAST_SEARCH_TIMEOUT, show_close)
    except TimeoutError as exc:
        raise AppError(503, "search_timeout", "Превышено время поиска.") from exc
    if scanned - set(map(str, actor.visible_kb_ids())):
        raise AppError(403, "forbidden", "Права доступа к базе изменились.")
    with db.tx() as conn:
        stored = session(conn, actor.user_id, session_id, lock=True)
        latest = latest_revision(conn, stored)
        state = latest["answer_snapshot"]
        def group(items):
            return [q for q in items if q["id"] == question_id or q.get("parent") == question_id]
        if latest["id"] != revision["id"] or group(state["sub_questions"]) != group(old_questions):
            raise AppError(409, "revision_changed", "Вопрос изменился. Откройте последнюю редакцию.")
        state["blocks"] = [new_block if b["sub_question_id"] == question_id else b
                           for b in state["blocks"]]
        state["sub_questions"] = [members.get(q["id"], q) for q in state["sub_questions"]]
        state["used_kb_ids"] = sorted(set(state.get("used_kb_ids", [])) | scanned)
        annotate_duplicates(state["blocks"])
        validator("answer_block").validate(state)
        conn.execute(text("""
            UPDATE search_revisions SET answer_snapshot=CAST(:data AS jsonb),updated_at=now()
            WHERE id=:id
        """), {"data": json.dumps(state, ensure_ascii=False), "id": latest["id"]})
        conn.execute(text("UPDATE search_sessions SET last_run_at=now() WHERE id=:id"),
                     {"id": session_id})
    return new_block
