"""Independently check accessible representations of already authorized documents."""

from concurrent.futures import ALL_COMPLETED, FIRST_COMPLETED, ThreadPoolExecutor, wait
from threading import BoundedSemaphore
from time import monotonic, sleep

from app.errors import AppError


# A stalled mount must not occupy the workers used for other representations.
_pools = {kind: (ThreadPoolExecutor(max_workers=12, thread_name_prefix="file-" + kind),
                 BoundedSemaphore(256)) for kind in ("source", "md", "archive")}
_probe_budget = 0.35


def _readable(kind, document):
    from app import documents

    try:
        if kind == "source":
            return documents.source_exists(document)
        if kind == "archive":
            path = documents.result_path(document, archive=True)
        else:
            path = documents.result_path(document, asset="index.html")
        if path.is_file():
            with path.open("rb"):
                return True
    except (AppError, OSError, ValueError, RuntimeError):
        pass
    return False


def _submit(kind, document):
    pool, slots = _pools[kind]
    if not slots.acquire(blocking=False):
        return None
    try:
        future = pool.submit(_readable, kind, document)
    except RuntimeError:
        slots.release()
        return None
    future.add_done_callback(lambda _: slots.release())
    return future


def probe(documents, kinds):
    """Return readable (document ID, kind) pairs within a single time budget."""
    deadline = monotonic() + _probe_budget
    ids = tuple(documents)
    positions = {kind: 0 for kind in kinds if ids}
    checks = {}
    readable = set()
    while positions or checks:
        submitted = False
        for kind in tuple(positions):
            # Schedule a small batch per representation before visiting the next
            # mount. Keep the cursor on the first item rejected by a full queue.
            start = positions[kind]
            for i in range(start, min(start + 32, len(ids))):
                if monotonic() >= deadline:
                    break
                doc_id = ids[i]
                task = _submit(kind, documents[doc_id])
                if task is None:
                    break
                checks[task] = (doc_id, kind)
                positions[kind] = i + 1
                submitted = True
            if positions[kind] == len(ids):
                del positions[kind]

        remaining = max(0, deadline - monotonic())
        # Slots may also be released by other requests, including when this
        # request has no in-flight future on that mount.
        pause = min(remaining, 0.01) if positions else remaining
        if positions and submitted:
            pause = 0
        if checks:
            done, _ = wait(checks, timeout=pause, return_when=FIRST_COMPLETED if positions else ALL_COMPLETED)
            for task in done:
                pair = checks.pop(task)
                if task.result():
                    readable.add(pair)
        elif positions:
            sleep(pause)
        if monotonic() >= deadline:
            break
    for task in checks:
        task.cancel()
    return readable
