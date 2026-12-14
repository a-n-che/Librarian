from threading import Event

from app import documents_availability as availability


def test_full_queue_refills_before_deadline(monkeypatch):
    release = Event()
    full = Event()
    submit = availability._submit

    def observe_queue(kind, document):
        task = submit(kind, document)
        if task is None:
            full.set()
            release.set()
        return task

    monkeypatch.setattr(availability, "_submit", observe_queue)
    monkeypatch.setattr(availability, "_readable", lambda kind, doc: release.wait(5))
    monkeypatch.setattr(availability, "_probe_budget", 3)
    documents = {i: {"id": i} for i in range(600)}
    try:
        readable = availability.probe(documents, ("source", "md"))
    finally:
        release.set()
    assert full.is_set()
    assert readable == {(i, kind) for i in documents for kind in ("source", "md")}


def test_other_representation_finishes_while_source_is_stalled(monkeypatch):
    release = Event()

    def readable(kind, doc):
        return kind == "md" or release.wait(5)

    monkeypatch.setattr(availability, "_readable", readable)
    monkeypatch.setattr(availability, "_probe_budget", 0.25)
    documents = {i: {"id": i} for i in range(20)}
    try:
        result = availability.probe(documents, ("source", "md"))
    finally:
        release.set()
    assert result == {(i, "md") for i in documents}
