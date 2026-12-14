"""Bounded micro-batching of concurrent local embedding requests."""
from collections import deque
from concurrent.futures import Future, TimeoutError as FutureTimeout
from dataclasses import dataclass
import os
import threading
import time


@dataclass
class Request:
    texts: list
    settings: dict
    key: tuple
    deadline: float
    future: Future


class EmbeddingBatcher:
    batch_size = 16
    gather_seconds = 0.008

    def __init__(self):
        self.queue = deque()
        self.condition = threading.Condition()
        threading.Thread(target=self._run, name="local-embedding-batches", daemon=True).start()

    def submit(self, texts, settings, key, deadline):
        request = Request(texts, settings, key, deadline, Future())
        with self.condition:
            if len(self.queue) >= 64:
                raise TimeoutError("Занята очередь локальной модели")
            self.queue.append(request)
            self.condition.notify()
        try:
            return request.future.result(timeout=max(0, deadline - time.monotonic()))
        except FutureTimeout:
            request.future.cancel()
            raise TimeoutError("Истёк бюджет эмбеддинга") from None

    def _gather(self):
        with self.condition:
            self.condition.wait_for(lambda: self.queue)
            first = self.queue.popleft()
            batch = [first]
            count = len(first.texts)
            until = min(first.deadline, time.monotonic() + self.gather_seconds)
            while count < self.batch_size:
                if self.queue:
                    item = self.queue[0]
                    if item.key != first.key or count + len(item.texts) > self.batch_size:
                        break
                    batch.append(self.queue.popleft())
                    count += len(item.texts)
                else:
                    remaining = until - time.monotonic()
                    if remaining <= 0:
                        break
                    self.condition.wait(remaining)
            return batch

    def _run(self):
        from app import models
        while True:
            active = []
            for item in self._gather():
                if item.future.set_running_or_notify_cancel():
                    if item.deadline > time.monotonic():
                        active.append(item)
                    else:
                        item.future.set_exception(TimeoutError("Истёк бюджет эмбеддинга"))
            if not active:
                continue
            try:
                texts = [t for item in active for t in item.texts]
                vectors = models._local_vectors(texts, active[0].settings)
                if len(vectors) != len(texts):
                    raise ValueError("Неполный батч эмбеддингов")
            except Exception as exc:
                for item in active:
                    item.future.set_exception(exc)
                continue
            start = 0
            for item in active:
                end = start + len(item.texts)
                item.future.set_result(vectors[start:end])
                start = end


_lock = threading.Lock()
_batcher = None
_pid = None


def local_embeddings(texts, settings, key, timeout):
    global _batcher, _pid
    with _lock:
        if _pid != os.getpid() or _batcher is None:
            _batcher = EmbeddingBatcher()
            _pid = os.getpid()
        batcher = _batcher
    deadline = time.monotonic() + timeout
    result = []
    for start in range(0, len(texts), batcher.batch_size):
        result.extend(batcher.submit(texts[start:start + batcher.batch_size], settings, key, deadline))
    return result
