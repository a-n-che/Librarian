"""Resolve the two representations of authorized search hits independently."""

from sqlalchemy import text

from app import db
from app.documents_availability import probe


def _lookup(document_ids, chunk_ids, allowed):
    with db.tx() as conn:
        return conn.execute(text("""
            SELECT d.id::text AS document_id, k.id::text AS kb_id, d.source_path, d.archive_name,
                   k.source_kind, k.source_path AS kb_source, c.id::text AS chunk_id, c.seq
            FROM documents d JOIN knowledge_bases k ON k.id=d.kb_id
            LEFT JOIN chunks c ON c.document_id=d.id AND c.kb_id=k.id AND c.id=ANY(CAST(:chunks AS uuid[]))
            WHERE d.id=ANY(CAST(:documents AS uuid[])) AND k.id=ANY(CAST(:bases AS uuid[]))
              AND d.status<>'MISSING'
        """), {"documents": list(document_ids), "chunks": list(chunk_ids),
               "bases": list(allowed)}).mappings().all()


def refresh(findings, allowed):
    """Probe only distinct documents in this result, never enumerate a corpus."""
    visible = set(allowed)
    found = [finding for finding in findings if finding["kb_id"] in visible]
    for item in findings:
        item["available"] = False
        item["links"] = {"source": None, "md": None, "anchor": None}
    if not found:
        return
    rows = _lookup({f["document_id"] for f in found}, {f["chunk_id"] for f in found}, visible)
    docs, anchors = {}, {}
    for row in rows:
        doc = row["document_id"]
        docs[doc] = row
        if row["chunk_id"] is not None:
            anchors[(doc, row["chunk_id"])] = f"#chunk-{row['seq']}"
    readable = probe(docs, ("source", "md"))
    for item in found:
        doc = item["document_id"]
        if doc not in docs or docs[doc]["kb_id"] != item["kb_id"]:
            continue
        links = item["links"]
        if (doc, "source") in readable:
            links["source"] = f"/api/documents/{doc}/source"
        if (doc, "md") in readable:
            links["md"] = f"/api/documents/md/{doc}/"
            links["anchor"] = anchors.get((doc, item["chunk_id"]))
        item["available"] = bool(links["md"] or links["source"])
