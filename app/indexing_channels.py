"""Index channels. All searches are filtered within the engine before ranking."""
from __future__ import annotations

import hashlib
import json
import os
import re
from functools import lru_cache

from app.errors import check_deadline
from app.search_terms import content_terms

# Bound each network response independently of the requested result count.
SEARCH_PAGE_SIZE = 256


def _prefix():
    value = os.getenv("LIBRARIAN_INDEX_PREFIX", "librarian")
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,50}", value):
        raise ValueError("Некорректный префикс поисковых индексов")
    return value


@lru_cache(maxsize=8)
def _qdrant(pid, url):
    from qdrant_client import QdrantClient
    return QdrantClient(url=url, timeout=8)


@lru_cache(maxsize=8)
def _opensearch(pid, url):
    from opensearchpy import OpenSearch
    return OpenSearch(hosts=[url], timeout=8, max_retries=0)


def _qd():
    return _qdrant(os.getpid(), os.environ["LIBRARIAN_QDRANT_URL"])


def _os():
    return _opensearch(os.getpid(), os.environ["LIBRARIAN_OPENSEARCH_URL"])


def _fulltext_name():
    return _prefix() + "-text"


def _vector_name(settings, dim):
    # Equal dimensions do not make vectors produced by two models comparable.
    identity = [settings.get(k) for k in
                ("models.embedding.model", "models.embedding.mode", "models.embedding.source", "models.embedding.url")]
    digest = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()[:16]
    return f"{_prefix()}-vec-{dim}-{digest}"


def _vector_collections():
    pattern = re.compile(re.escape(_prefix()) + r"-vec-[0-9]+-[a-f0-9]{16}\Z")
    return [collection.name for collection in _qd().get_collections().collections if pattern.fullmatch(collection.name)]


def _qfilter(fields):
    from qdrant_client import models as qm
    return qm.Filter(must=[qm.FieldCondition(key=k, match=qm.MatchAny(any=list(values)))
                           for k, values in fields.items()])


def _filters(kb_ids, record_types):
    return {"kb_id": list(dict.fromkeys(map(str, kb_ids))), "record_type": list(record_types)}


class VectorChannel:
    def prepare(self, settings, dim):
        from qdrant_client import models as qm
        from sqlalchemy import text as sql
        from app import db
        name = _vector_name(settings, dim)
        if _qd().collection_exists(name):
            return
        # Serialize the infrequent creation after a model/configuration switch.
        with db.engine().connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(sql("SELECT pg_advisory_lock(382110458214)"))
            try:
                if _qd().collection_exists(name):
                    return
                from app.config import settings as active_settings
                if name != _vector_name(active_settings(), dim):
                    raise RuntimeError("Модель изменена во время индексации")
                _qd().create_collection(name, vectors_config=qm.VectorParams(size=dim, distance=qm.Distance.COSINE))
                for field in ("kb_id", "document_id", "record_type"):
                    _qd().create_payload_index(name, field, qm.PayloadSchemaType.KEYWORD, wait=True)
                for old in _vector_collections():
                    if old != name:
                        _qd().delete_collection(old)
            finally:
                conn.execute(sql("SELECT pg_advisory_unlock(382110458214)"))

    def put(self, records, settings):
        from qdrant_client import models as qm
        from app.models import embed
        vectors = embed([record["text"] for record in records], settings)
        dim = len(vectors[0])
        self.prepare(settings, dim)
        points = []
        for record, vector in zip(records, vectors, strict=True):
            payload = {key: record[key] for key in ("kb_id", "document_id", "record_type")}
            if record["record_type"] == "SUMMARY":
                payload["summary_level"] = record["summary_level"]
            points.append(qm.PointStruct(id=record["chunk_id"], vector=vector, payload=payload))
        _qd().upsert(_vector_name(settings, dim), points=points, wait=True)

    def delete(self, fields):
        for name in _vector_collections():
            _qd().delete(name, points_selector=_qfilter(fields), wait=True)

    def prune_document(self, fields, keep):
        for name in _vector_collections():
            offset = None
            while True:
                page, offset = _qd().scroll(name, scroll_filter=_qfilter(fields), limit=256,
                                            offset=offset, with_payload=False, with_vectors=False)
                remove = [p.id for p in page if str(p.id) not in keep]
                if remove:
                    _qd().delete(name, points_selector=remove, wait=True)
                if offset is None:
                    break

    def search(self, *, kb_ids, record_types, text, vector, top_k, settings, chunk_ids=None):
        if not vector:
            raise ValueError("Требуется вектор запроса")
        from qdrant_client import models as qm
        from qdrant_client.http.exceptions import UnexpectedResponse
        query_filter = _qfilter(_filters(kb_ids, record_types))
        if chunk_ids is not None:
            query_filter.must.append(qm.HasIdCondition(has_id=list(map(str, chunk_ids))))
        found = {}
        offset = 0
        boundary_ids = set()
        boundary_score = None
        client, name = _qd(), _vector_name(settings, len(vector))
        # Deep offsets must use the same exact ranking at every depth. ANN may
        # change the candidate set when its requested neighbourhood increases.
        paging = {"search_params": qm.SearchParams(exact=True)} if top_k > SEARCH_PAGE_SIZE else {}
        while len(found) < top_k:
            check_deadline()
            size = min(top_k - len(found), SEARCH_PAGE_SIZE)
            page_filter = query_filter
            if boundary_ids:
                page_filter = qm.Filter(must=query_filter.must, must_not=[qm.HasIdCondition(has_id=list(boundary_ids))])
            try:
                # RRF ranks cannot distinguish a semantic match from the best of
                # many unrelated points. Apply the cosine cutoff before ranking.
                hits = client.search(name, query_vector=vector, query_filter=page_filter, limit=size,
                                     score_threshold=settings["search.min_vector_similarity"],
                                     offset=offset, with_payload=False, with_vectors=False, **paging)
            except UnexpectedResponse as exc:
                if exc.status_code == 404 and not found:
                    return []
                raise
            before = len(found)
            for hit in hits:
                chunk = str(hit.id)
                found.setdefault(chunk, {"chunk_id": chunk, "score": hit.score})
            if len(hits) < size or len(found) == top_k:
                break
            if before == len(found):
                raise RuntimeError("Векторный индекс не продвинулся к следующей странице")
            # Qdrant may reorder equal scores between requests. Offset only past
            # strictly better scores, then explicitly skip consumed IDs in the tie.
            if hits[-1].score != boundary_score:
                boundary_ids.clear()
                boundary_score = hits[-1].score
            boundary_ids.update(hit.id for hit in hits if hit.score == boundary_score)
            offset = len(found) - len(boundary_ids)
        return list(found.values())


class FulltextChannel:
    def prepare(self):
        from opensearchpy import RequestError
        client, name = _os(), _fulltext_name()
        if client.indices.exists(index=name):
            return
        properties = {k: {"type": "keyword"} for k in ("kb_id", "document_id", "record_type", "chunk_id")}
        properties["text"] = {"type": "text", "analyzer": "russian",
                              "fields": {"en": {"type": "text", "analyzer": "english"}}}
        try:
            client.indices.create(index=name, body={"settings": {"number_of_shards": 1, "number_of_replicas": 0},
                                                   "mappings": {"dynamic": "strict", "properties": properties}})
        except RequestError as exc:
            if exc.error != "resource_already_exists_exception":
                raise

    def put(self, records, settings):
        from opensearchpy.helpers import bulk
        docs = [record for record in records if record["record_type"] == "TEXT"]
        if not docs:
            return
        self.prepare()
        bulk(_os(), ({"_index": _fulltext_name(), "_id": record["chunk_id"],
                      "_source": {k: record[k] for k in ("kb_id", "document_id", "chunk_id", "text", "record_type")}}
                     for record in docs), refresh=False)

    def delete(self, fields):
        from opensearchpy import NotFoundError
        try:
            # Include writes acknowledged just before a retry, prior to automatic refresh.
            client, name = _os(), _fulltext_name()
            client.indices.refresh(index=name)
            result = client.delete_by_query(index=name, refresh=True,
                                            body={"query": {"bool": {"filter": [{"terms": {k: v}} for k, v in fields.items()]}}})
            if result.get("failures") or result.get("timed_out"):
                raise RuntimeError("Поисковый индекс очистился не полностью")
        except NotFoundError:
            pass

    def prune_document(self, fields, keep):
        from opensearchpy import NotFoundError
        from opensearchpy.helpers import bulk, scan
        client, name = _os(), _fulltext_name()
        try:
            client.indices.refresh(index=name)
            query = {"_source": False, "query": {"bool": {"filter": [
                {"terms": {k: v}} for k, v in fields.items()]}}}
            hits = scan(client, query=query, index=name, size=256)
            bulk(client, ({"_op_type": "delete", "_index": name, "_id": hit["_id"]}
                          for hit in hits if hit["_id"] not in keep), refresh=False)
        except NotFoundError:
            pass

    def search(self, *, kb_ids, record_types, text, vector, top_k, settings, chunk_ids=None, hints=()):
        from opensearchpy import NotFoundError
        analyzers = settings.get("channels.fulltext.analyzers", ["russian", "english"])
        fields = ["text" if lang == "russian" else "text.en" for lang in analyzers]
        terms = content_terms(text)
        if not fields or not terms or "TEXT" not in record_types:
            return []
        filters = []
        for key, vals in _filters(kb_ids, record_types).items():
            # OpenSearch defaults index.max_terms_count to 65,536 per terms clause.
            clauses = [{"terms": {key: vals[pos:pos + 65536]}} for pos in range(0, len(vals), 65536)]
            filters.append(clauses[0] if len(clauses) == 1 else {"bool": {"should": clauses, "minimum_should_match": 1}})
        if chunk_ids is not None:
            filters.append({"ids": {"values": list(map(str, chunk_ids))}})
        # Require every term of short queries and at least three quarters of
        # the analysed terms in longer queries. Both 1.2 index fields retain
        # their existing Russian/English stemming and corpus BM25 statistics.
        main = {"multi_match": {"query": " ".join(terms), "fields": fields, "minimum_should_match": "-25%"}}
        required = len(terms) - len(terms) // 4
        alternatives = [main]
        boosts = []
        for synonym in dict.fromkeys(tuple(content_terms(hint)) for hint in hints):
            if not synonym or list(synonym) == terms:
                continue
            match = {"multi_match": {"query": " ".join(synonym), "fields": fields, "operator": "and"}}
            # A complete alternative expression can stand for the question.
            # A shorter hint only boosts candidates already supported by it.
            (alternatives if len(synonym) >= required else boosts).append(match)
        evidence = {"dis_max": {"queries": alternatives}} if len(alternatives) > 1 else main
        boolean = {"filter": filters, "must": [evidence]}
        if boosts:
            boolean["should"] = boosts
        query = {"size": min(top_k, SEARCH_PAGE_SIZE), "_source": False,
                 "sort": [{"_score": "desc"}, {"chunk_id": "asc"}], "query": {"bool": boolean}}
        client = _os()
        found = []
        scroll_id = None
        # A scroll retains the ranked index snapshot across refreshes and avoids max_result_window.
        paging = {"scroll": "1m"} if top_k > SEARCH_PAGE_SIZE else {}
        try:
            check_deadline()
            try:
                result = client.search(index=_fulltext_name(), body=query, **paging)
            except NotFoundError:
                return []
            while True:
                scroll_id = result.get("_scroll_id", scroll_id)
                if result.get("timed_out") or result.get("_shards", {}).get("failed"):
                    raise RuntimeError("Поисковый индекс вернул неполную страницу")
                hits = result["hits"]["hits"]
                found.extend({"chunk_id": hit["_id"], "score": hit["_score"]}
                             for hit in hits[:top_k - len(found)])
                if len(found) == top_k or len(hits) < query["size"]:
                    return found
                check_deadline()
                if not scroll_id:
                    raise RuntimeError("Поисковый индекс не вернул курсор продолжения")
                result = client.scroll(scroll_id=scroll_id, scroll="1m")
        finally:
            if scroll_id:
                try:
                    client.clear_scroll(scroll_id=scroll_id)
                except NotFoundError:
                    pass

    def refresh(self):
        if _os().indices.exists(index=_fulltext_name()):
            _os().indices.refresh(index=_fulltext_name())


CHANNELS = {"vector": VectorChannel(), "fulltext": FulltextChannel()}
