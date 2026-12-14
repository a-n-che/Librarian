"""Shared queue protocol. Importable on the converter without database credentials."""

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from functools import lru_cache
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


DAILY = ("CLEANUP_HISTORY", "CLEANUP_AUDIT", "CLEANUP_JOBS", "CLEANUP_ERRORS", "CLEANUP_METRICS")
ROUTES = {
    "SCAN_KB": ("convert", 5),
    "CONVERT_FILE": ("convert", 5),
    "REPROCESS_FILE": ("convert", 6),
    "INDEX_KB": ("index", 4),
    "REINDEX_KB": ("index", 4),
    "CLEANUP_INDEX_ORPHANS": ("index", 7),
    **{name: ("cleanup", 9) for name in DAILY},
}
REPORTS = "librarian:job-reports"
REPLAY_SECONDS = 86400
STREAM_ID = re.compile(r"^[0-9]{1,20}-[0-9]{1,20}$")
STAGES = {"SCAN_KB": "scan", "CONVERT_FILE": "convert", "REPROCESS_FILE": "convert",
          "INDEX_KB": "index", "REINDEX_KB": "index"}


def redis_url():
    return os.environ.get("LIBRARIAN_VALKEY_URL", "redis://valkey:6379/0")


@lru_cache(maxsize=1)
def broker():
    from redis import Redis
    return Redis.from_url(redis_url(), decode_responses=True, socket_connect_timeout=3,
                          socket_timeout=20, health_check_interval=20)


def wire(value):
    def encode(item):
        if isinstance(item, UUID):
            return str(item)
        if isinstance(item, datetime):
            return item.isoformat()
        raise TypeError(f"Unsupported protocol value: {type(item).__name__}")
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=encode)


def retry_seconds(retries):
    return 30 * 2 ** retries


def route(job):
    if job["type"] == "CLEANUP_INDEX_ORPHANS" and job["payload"].get("_results_pending"):
        return "convert"
    return ROUTES[job["type"]][0]


def fingerprint(job):
    # PostgreSQL JSONB and Python do not preserve the same key order.
    canonical = json.dumps(job["payload"], ensure_ascii=False, sort_keys=True,
                           separators=(",", ":")).encode()
    return hashlib.sha256(canonical).hexdigest()


class Delivery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    type: str
    kb_id: UUID | None
    document_id: UUID | None
    retries: int = Field(ge=0, le=10)
    payload: dict
    idempotency_key: str = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def contract(self):
        if self.type not in ROUTES:
            raise ValueError("Unknown job type")
        if "kb_id" in self.payload or "document_id" in self.payload:
            raise ValueError("Entity identifiers belong in the envelope")
        if self.type in STAGES:
            if not self.kb_id or not isinstance(self.payload.get("settings_snapshot"), dict):
                raise ValueError("Pipeline work requires a KB and settings snapshot")
        if self.type in ("CONVERT_FILE", "REPROCESS_FILE") and not self.document_id:
            raise ValueError("File work requires a document")
        if self.type in DAILY and (self.payload or self.kb_id or self.document_id):
            raise ValueError("Daily cleanup carries no user data")
        return self


def event_for(job, partial):
    ts = datetime.now(timezone.utc).isoformat()
    return {**partial, "job_id": str(job["id"]), "kb_id": str(job["kb_id"]),
            "job_type": job["type"], "ts": ts}


def events_key(kb_id):
    return f"librarian:kb-events:{UUID(str(kb_id))}"


def read_events(kb_id, last_id="0-0", block_ms=1000):
    if last_id != "$" and not STREAM_ID.fullmatch(str(last_id)):
        raise ValueError("Invalid SSE cursor")
    wait = max(0, min(int(block_ms), 15000))
    rows = broker().xread({events_key(kb_id): last_id}, count=128, block=wait or None)
    return [(cursor, json.loads(fields["event"])) for _, entries in rows for cursor, fields in entries]
