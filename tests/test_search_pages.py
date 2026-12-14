"""Search engine requests stay bounded while logical results span several pages."""

import math
import os
from uuid import UUID, uuid4

import pytest
from qdrant_client import QdrantClient, models as qm

from app import indexing, indexing_channels as channels
from app.config import defaults


@pytest.mark.parametrize("live", [False, True], ids=["embedded", "server"])
@pytest.mark.parametrize("tied", [False, True], ids=["distinct-scores", "large-tie-groups"])
def test_qdrant_reads_past_two_pages_with_access_and_candidate_filters(monkeypatch, live, tied):
    settings = defaults()
    if live:
        endpoint = os.getenv("LIBRARIAN_TEST_QDRANT_URL")
        if not endpoint:
            pytest.skip("set LIBRARIAN_TEST_QDRANT_URL for the live Qdrant test")
        store = QdrantClient(url=endpoint)
    else:
        store = QdrantClient(location=":memory:")
    monkeypatch.setenv("LIBRARIAN_INDEX_PREFIX", "p" + uuid4().hex[:8])
    monkeypatch.setattr(channels, "_qd", lambda: store)
    name = channels._vector_name(settings, 2)
    store.create_collection(name, vectors_config=qm.VectorParams(size=2, distance=qm.Distance.COSINE))
    try:
        base, other = str(uuid4()), str(uuid4())
        page_size = channels.SEARCH_PAGE_SIZE
        count = (4 if tied else 2) * page_size + 33
        points, allowed = [], []
        for i in range(count + 2):
            angle = .1 + i / (2 * count)
            if tied:
                # Two disjoint groups both cross page boundaries, including a page split across the groups.
                angle = .1 if i < 2 * page_size + 13 else .7
            chunk = str(UUID(int=i + 1))
            points.append(qm.PointStruct(
                id=chunk, vector=[math.cos(angle), math.sin(angle)],
                payload={"kb_id": other if i == 0 else base, "record_type": "SUMMARY" if i == 1 else "TEXT"}))
            if i >= 2:
                allowed.append(chunk)
        store.upsert(name, points=points)
        positions = []
        native_search = store.search

        def traced_search(*args, **kwargs):
            exclusions = kwargs["query_filter"].must_not or []
            excluded = {str(chunk) for condition in exclusions for chunk in condition.has_id}
            positions.append((kwargs.get("offset", 0), excluded, kwargs["limit"]))
            return native_search(*args, **kwargs)

        monkeypatch.setattr(store, "search", traced_search)
        # The denied KB, a summary and the first otherwise eligible point score highest.
        candidates = [p.id for p in points if p.id != allowed[0]]
        hits = indexing.search("vector", kb_ids=[base], text="", vector=[1., 0.], settings=settings,
                               top_k=count + 20, chunk_ids=candidates, record_types=["TEXT"])
        result = [hit["chunk_id"] for hit in hits]
        if tied:
            assert set(result) == set(allowed[1:]) and len(result) == len(allowed) - 1
        else:
            assert result == allowed[1:]
        assert [hit["score"] for hit in hits] == sorted((hit["score"] for hit in hits), reverse=True)
        assert [offset + len(excluded) for offset, excluded, _ in positions] == list(range(0, len(result), page_size))
        assert all(0 < size <= page_size for _, _, size in positions)
        # A large nonempty collection still has zero answers for a vector far
        # from its entire neighbourhood. No weak page tails should be fetched.
        positions.clear()
        assert indexing.search("vector", kb_ids=[base], text="длывеоруыколерывлкер", vector=[-1., 0.],
                               settings=settings, top_k=count + 20, record_types=["TEXT"]) == []
        assert len(positions) == 1
    finally:
        try:
            if live:
                from qdrant_client.http.exceptions import UnexpectedResponse
                try:
                    store.delete_collection(name)
                except UnexpectedResponse:
                    if os.name != "nt" or store.collection_exists(name):
                        raise
        finally:
            store.close()


class ScrollClient:
    def __init__(self, ids, base, failure):
        self.ids, self.base, self.failure = ids, base, failure
        self.position = 0
        self.cursor = None
        self.cleared = []

    def search(self, *, index, body, scroll):
        assert body["query"]["bool"]["filter"] == [
            {"terms": {"kb_id": [self.base]}}, {"terms": {"record_type": ["TEXT"]}},
            {"ids": {"values": self.ids}}]
        assert body["sort"] == [{"_score": "desc"}, {"chunk_id": "asc"}]
        assert body["size"] == channels.SEARCH_PAGE_SIZE
        return self._page()

    def _page(self):
        ids = self.ids[self.position:self.position + channels.SEARCH_PAGE_SIZE]
        self.position += len(ids)
        self.cursor = f"cursor-{self.position}"
        return {"_scroll_id": self.cursor, "hits": {"hits": [{"_id": i, "_score": 2.5} for i in ids]}}

    def scroll(self, *, scroll_id, scroll):
        assert scroll_id == self.cursor
        page = self._page()
        if self.failure:
            page.update(self.failure)
        return page

    def clear_scroll(self, *, scroll_id):
        self.cleared.append(scroll_id)


@pytest.mark.parametrize("failure", [None, {"_shards": {"failed": 1}}, {"timed_out": True}])
def test_opensearch_uses_current_cursor_and_rejects_partial_pages(monkeypatch, failure):
    base = str(uuid4())
    ids = [str(UUID(int=i + 1)) for i in range(2 * channels.SEARCH_PAGE_SIZE + 19)]
    client = ScrollClient(ids, base, failure)
    monkeypatch.setattr(channels, "_os", lambda: client)
    def search():
        return indexing.search("fulltext", kb_ids=[base], text="регламент", settings=defaults(),
                               top_k=len(ids) - 2, chunk_ids=ids, record_types=["TEXT"])
    if failure:
        with pytest.raises(RuntimeError, match="неполную страницу"):
            search()
    else:
        assert [item["chunk_id"] for item in search()] == ids[:-2]
    assert client.cleared == [client.cursor]


def test_live_opensearch_reads_beyond_index_window(monkeypatch):
    endpoint = os.getenv("LIBRARIAN_TEST_OPENSEARCH_URL")
    if not endpoint:
        pytest.skip("set LIBRARIAN_TEST_OPENSEARCH_URL for the live OpenSearch test")
    monkeypatch.setenv("LIBRARIAN_OPENSEARCH_URL", endpoint)
    monkeypatch.setenv("LIBRARIAN_INDEX_PREFIX", "p" + uuid4().hex)
    client = channels._os()
    chan = channels.CHANNELS["fulltext"]
    name = channels._fulltext_name()
    settings = defaults()
    base, foreign, doc = str(uuid4()), str(uuid4()), str(uuid4())
    count = 2 * channels.SEARCH_PAGE_SIZE + 19
    ids = [str(UUID(int=i + 1)) for i in range(count)]
    try:
        chan.prepare()
        client.indices.put_settings(index=name, body={"index.max_result_window": channels.SEARCH_PAGE_SIZE})
        rows = [{"chunk_id": chunk, "record_type": "TEXT", "kb_id": foreign if n == 0 else base,
                 "document_id": doc, "text": "порядок отчётности"} for n, chunk in enumerate(ids)]
        # Index in reverse order so that ties require the declared chunk_id sort.
        chan.put(list(reversed(rows)), settings)
        chan.refresh()
        hits = indexing.search("fulltext", kb_ids=[base], text="отчётность", settings=settings,
                               top_k=count + 20, chunk_ids=[ids[0], *ids[2:]])
        assert [item["chunk_id"] for item in hits] == ids[2:]
    finally:
        client.indices.delete(index=name, ignore=[404])
