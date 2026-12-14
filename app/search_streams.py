"""Bounded process-local replay buffer for each search event stream (C-2)."""

import json
from copy import deepcopy
from dataclasses import dataclass, field
from secrets import compare_digest, token_urlsafe
from threading import Condition, Lock, Thread
from time import monotonic

from app.errors import AppError
from app.search_timeouts import REPLAY_SECONDS

@dataclass
class Stream:
    owner: str | None
    visible: set[str]
    # Browser-only proof of creation scoped to this URL and request.
    secret: str = field(default_factory=lambda: token_urlsafe(32))
    expires: float = field(default_factory=lambda: monotonic() + REPLAY_SECONDS)
    events: list = field(default_factory=list)
    ready: Condition = field(default_factory=Condition)
    closed: bool = False

    def send(self, event, payload):
        with self.ready:
            if self.closed:
                return
            self.events.append((event, deepcopy(payload)))
            self.closed = event in {"search.done", "search.failed"}
            if self.closed:
                # An early completion releases the unused part of a long model budget.
                with _changes:
                    self.expires = monotonic() + REPLAY_SECONDS
                    _changes.notify()
            self.ready.notify_all()

    def receive(self, after):
        with self.ready:
            self.ready.wait_for(lambda: after < len(self.events) or self.closed, timeout=15)
            return list(self.events[after:]), self.closed


_streams = {}
_lock = Lock()
_sweeper_running = False
_changes = Condition(_lock)


def _expire_streams():
    global _sweeper_running
    with _changes:
        while _streams:
            now = monotonic()
            for key in [key for key, stream in _streams.items() if stream.expires <= now]:
                del _streams[key]
            if _streams:
                _changes.wait(timeout=max(0, min(stream.expires for stream in _streams.values()) - now))
        _sweeper_running = False


def register(id_, owner, visible, deadline):
    global _sweeper_running
    with _changes:
        if len(_streams) >= 128:
            raise AppError(429, "too_many_searches", "Слишком много поисковых запросов. Повторите позже.")
        stream = Stream(owner=owner, visible=set(visible), expires=deadline + REPLAY_SECONDS)
        _streams[id_] = stream
        if not _sweeper_running:
            _sweeper_running = True
            Thread(target=_expire_streams, name="search-replay-expiry", daemon=True).start()
        _changes.notify()
    return stream


def forget(id_, stream):
    with _changes:
        if _streams.get(id_) is stream:
            del _streams[id_]
            _changes.notify()


def lookup(id_, actor, anonymous_secret):
    with _lock:
        stream = _streams.get(id_)
    if stream is None or stream.expires < monotonic():
        raise AppError(404, "not_found", "Поисковый запрос не найден.")
    if (stream.owner != actor.user_id or
            (stream.owner is None and not compare_digest(stream.secret, anonymous_secret or ""))):
        raise AppError(403, "forbidden", "Нет доступа к потоку.")
    return stream


def frame(number, name, payload):
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"id: {number}\nevent: {name}\ndata: {data}\n\n"
