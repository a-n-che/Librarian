"""Periodic component checks. Request handlers only read the latest snapshot."""

import copy
import json
import logging
import os
import shutil
import stat
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import urlopen

from fastapi import APIRouter, Request
from redis import Redis
from sqlalchemy import text

from app import __version__, db, metrics
from app.config import settings

router = APIRouter()
log = logging.getLogger(__name__)
NAMES = ("app", "db", "queue", "workers_convert", "workers_index", "qdrant", "opensearch", "embedding", "llm", "entry")
ENGINE_CHANNELS = {"qdrant": "vector", "opensearch": "fulltext"}


def _now():
    return datetime.now(timezone.utc).isoformat()


def component(name, state="unknown", **fields):
    return dict(name=name, state=state, latency_ms=None, version=None, details=None) | fields


def engine_status(name):
    base = os.getenv(f"LIBRARIAN_{name.upper()}_URL") or {
        "qdrant": "http://qdrant:6333", "opensearch": "http://opensearch:9200"}[name]
    with urlopen(base.rstrip("/") + "/", timeout=1) as result:
        data = json.loads(result.read(64 * 1024))
    version = data["version"]
    if name == "opensearch":
        version = version["number"]
        with urlopen(base.rstrip("/") + "/_cluster/health", timeout=1) as response:
            if json.loads(response.read(64 * 1024)).get("status") not in ("green", "yellow"):
                raise OSError("Cluster is unavailable")
    return {"version": str(version)}


def classify(components, has_admin, cfg):
    states = {item["name"]: item["state"] for item in components}
    if states["db"] != "ok":
        return "unavailable"
    required = ["embedding"]
    for engine, channel in ENGINE_CHANNELS.items():
        if cfg[f"channels.{channel}.enabled"]:
            required.append(engine)
    if not has_admin or any(states[key] != "ok" for key in required):
        return "setup_required"
    optional = ["queue", "workers_convert", "workers_index", "entry"]
    if cfg["models.llm.mode"] != "off":
        optional.append("llm")
    return "limited" if any(states[key] != "ok" for key in optional) else "ready"


def _db_snapshot():
    started = time.monotonic()
    with db.tx() as conn:
        conn.execute(text("SET LOCAL statement_timeout = '1s'"))
        counts = conn.execute(text("""
            SELECT EXISTS(SELECT 1 FROM users WHERE role='ADMIN' AND is_active) AS has_admin,
              (SELECT count(*) FROM jobs WHERE status='QUEUED') AS depth,
              (SELECT count(*) FROM jobs WHERE status='RUNNING') AS active,
              (SELECT count(*) FROM pipeline_errors WHERE last_seen_at >= current_date) AS errors,
              COALESCE((SELECT value FROM metrics_counters WHERE day=current_date AND name='search_total'),0) AS searches
        """)).mappings().one()
        cfg = settings(conn)
        return dict(counts, latency_ms=round(1000 * (time.monotonic() - started))), cfg


def _check(name, cfg):
    started = time.monotonic()
    fields = {}
    if name == "app":
        fields["version"] = __version__
    if name in ("llm", "embedding"):
        from app.models import health
        status = health(name, cfg)
        if cfg[f"models.{name}.mode"] == "api":
            # Poll a cheap model-list endpoint separately from user inference.
            # A connection failure must be detected even when no one is searching.
            import httpx
            url = cfg.get(f"models.{name}.url")
            if not url:
                return component(name, "down", details="Не задан адрес модели")
            try:
                key = cfg.get(f"models.{name}.api_key")
                response = httpx.get(url.rstrip("/") + "/models", timeout=1,
                                     headers={"Authorization": f"Bearer {key}"} if key else {})
                response.raise_for_status()
                entries = response.json().get("data", [])
                if not entries:
                    return component(name, "degraded", details="На сервере нет моделей")
            except (httpx.HTTPError, ValueError, AttributeError):
                return component(name, "down", details="Сервер моделей не отвечает")
        return status
    if name in ("qdrant", "opensearch"):
        fields = engine_status(name)
    elif name in ("queue", "workers_convert", "workers_index"):
        with Redis.from_url(os.environ.get("LIBRARIAN_VALKEY_URL", "redis://valkey:6379/0"),
                            socket_timeout=1, socket_connect_timeout=1) as broker:
            if name == "queue":
                broker.ping()
            else:
                prefix = name.split("_")[1]
                live = 0
                for key in broker.scan_iter(match=f"heartbeat:{prefix}:*", count=128):
                    value = broker.get(key)
                    if value and abs(time.time() - json.loads(value)["ts"]) < 30:
                        live += 1
                if not live:
                    return component(name, "degraded", details="Нет сигнала от воркера")
                fields["details"] = f"Воркеров: {live}"
    elif name == "entry":
        with os.scandir(os.getenv("LIBRARIAN_ENTRY_POINT", "/entry")) as directory:
            next(directory, None)
    return component(name, "ok", latency_ms=round(1000 * (time.monotonic() - started)), **fields)


def _archive_bytes(directory):
    def report_error(error):
        raise error

    size = 0
    for folder, children, files in os.walk(directory, followlinks=False, onerror=report_error):
        root = Path(folder)
        parts = root.relative_to(directory).parts
        if not parts:
            children[:] = [name for name in children if name not in (".librarian-staging", ".librarian-locks")]
        # Current and retained revisions each have a physical document.zip. The
        # public .md.zip paths are aliases; avoid double counting their contents.
        revision = len(parts) == 4 and parts[1] == ".librarian-data"
        if revision:
            children.clear()
        for name in files:
            if not (name.lower().endswith(".md.zip") or revision and name == "document.zip"):
                continue
            try:
                info = (root / name).lstat()
            except FileNotFoundError:
                continue  # A concurrent cleanup removed this archive.
            if stat.S_ISREG(info.st_mode):
                size += info.st_size
    return size


def _disk_snapshot(previous):
    directory = Path(os.getenv("LIBRARIAN_RESULTS_DIR", "/results"))
    try:
        usage = shutil.disk_usage(directory)
        if not usage.total:
            raise OSError("Volume capacity unavailable")
        size = _archive_bytes(directory)
    except OSError:
        return {**previous, "stale": True}
    try:
        threshold = int(os.getenv("LIBRARIAN_RESULTS_WARN_PERCENT", "90"))
    except ValueError:
        threshold = 90
    if not 1 <= threshold <= 100:
        threshold = 90
    # free is the capacity available to this process, excluding reserved blocks.
    percent = (usage.total - usage.free) * 100 // usage.total
    warning = percent >= threshold
    if warning and not previous.get("warning"):
        log.warning("Results volume at %d%% capacity (warning threshold %d%%)", percent, threshold)
    elif not warning and previous.get("warning"):
        log.info("Results volume recovered to %d%% capacity (warning threshold %d%%)", percent, threshold)
    return {"results_bytes": size, "volume_total_bytes": usage.total, "volume_free_bytes": usage.free,
            "usage_percent": percent, "warning_percent": threshold, "warning": warning,
            "checked_at": _now(), "stale": False}


class Monitor:
    def __init__(self):
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.wake = threading.Event()
        self.thread = None
        self.state = dict(server_state="setup_required", checked_at=_now(), components=[component(n) for n in NAMES],
                          queue={"depth": 0, "active": 0}, disk={"results_bytes": 0},
                          metrics_today={"searches": 0, "errors_today": 0})

    def snapshot(self):
        with self.lock:
            return copy.deepcopy(self.state)

    def start(self):
        self.stopped.clear()
        self.thread = threading.Thread(target=self._run, name="component-monitor", daemon=True)
        self.thread.start()

    def stop(self):
        self.stopped.set()
        self.wake.set()
        if self.thread:
            self.thread.join(timeout=3)

    def _run(self):
        from app.config import defaults
        cfg, has_admin = defaults(), False
        pool = ThreadPoolExecutor(max_workers=len(NAMES)+2, thread_name_prefix="monitor-probe")
        pending, disk, next_disk = {}, None, 0
        try:
            while not self.stopped.is_set():
                self.wake.clear()
                snap = self.snapshot()
                for name in NAMES:
                    if name not in pending:
                        pending[name] = pool.submit(_db_snapshot) if name == "db" else pool.submit(_check, name, cfg)
                wait(pending.values(), timeout=1.2)
                readings = []
                for name, task in list(pending.items()):
                    if not task.done():
                        readings.append(component(name, "degraded", details="Таймаут проверки"))
                        continue
                    del pending[name]
                    try:
                        if name == "db":
                            counters, cfg = task.result()
                            has_admin = counters["has_admin"]
                            snap["queue"] = {k: counters[k] for k in ("depth", "active")}
                            snap["metrics_today"] = dict(searches=counters["searches"], errors_today=counters["errors"])
                            readings.append(component(name, "ok", latency_ms=counters.get("latency_ms")))
                        else:
                            readings.append(task.result())
                    except Exception:
                        readings.append(component(name, "down", details="Компонент не отвечает"))
                if disk and disk.done():
                    snap["disk"] = disk.result()
                    disk = None
                if disk is None and time.monotonic() >= next_disk:
                    disk = pool.submit(_disk_snapshot, snap["disk"])
                    next_disk = time.monotonic() + 60
                for reading in readings:
                    channel = ENGINE_CHANNELS.get(reading["name"])
                    if channel:
                        reading["enabled"] = cfg[f"channels.{channel}.enabled"]
                snap.update(server_state=classify(readings, has_admin, cfg), checked_at=_now(), components=readings)
                with self.lock:
                    self.state = snap
                metrics.flush()
                self.wake.wait(30)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)


monitor = Monitor()


@router.get("/api/system/state")
def system_state(request: Request):
    from app.identity import admin
    admin(request)
    return monitor.snapshot()
