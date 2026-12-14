"""Exercise version 1 on a fresh, disposable stack. Run on the entry-volume host.

    python scripts/smoke.py --url http://127.0.0.1:8000 --entry /path/to/entry --env-file .env

Creates the first administrator and a temporary private knowledge base. The
administrator and audit trail persist in this test stack's database.
"""

import argparse
import http.client
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time
from http.cookies import SimpleCookie
from urllib.parse import urlsplit


class Client:
    def __init__(self, url, *, key=None):
        self.url = urlsplit(url)
        if self.url.scheme not in {"https", "http"} or self.url.path not in {"", "/"}:
            raise ValueError("Expected an HTTP(S) origin without a path")
        self.key = key
        self.cookies = SimpleCookie()
        self.csrf = None

    def request(self, method, path, data=None, *, expect=(200,), headers=None, csrf=True):
        if not path.startswith("/") or path.startswith("//"):
            raise ValueError("Expected a same-origin path")
        opts = {"Accept": "application/json"}
        if self.cookies:
            opts["Cookie"] = "; ".join(f"{k}={v.coded_value}" for k, v in self.cookies.items())
        if csrf and self.csrf and method != "GET":
            opts["X-CSRF-Token"] = self.csrf
        if self.key:
            opts["Authorization"] = f"Bearer {self.key}"
        body = None
        if data is not None:
            opts["Content-Type"] = "application/json"
            body = json.dumps(data).encode("utf-8")
        conn_cls = http.client.HTTPSConnection if self.url.scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(self.url.hostname, self.url.port, timeout=180)
        try:
            conn.request(method, path, body, {**opts, **(headers or {})})
            res = conn.getresponse()
            for name, value in res.getheaders():
                if name.lower() == "set-cookie":
                    self.cookies.load(value)
            content = res.read()
            if res.status not in expect:
                raise RuntimeError(f"{method} {path} returned {res.status}, expected {expect}")
            return content, res.headers
        finally:
            conn.close()

    def json(self, method, path, data=None, **opts):
        content, _ = self.request(method, path, data, **opts)
        return json.loads(content)


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def get_setup_token(env_file):
    token = os.environ.get("LIBRARIAN_SETUP_TOKEN")
    if token:
        return token
    if env_file:
        for line in env_file.read_text(encoding="utf-8-sig").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() == "LIBRARIAN_SETUP_TOKEN":
                return value.strip().strip("'").strip('"')
    raise ValueError("Set LIBRARIAN_SETUP_TOKEN or pass the test stack's --env-file")


def wait_for_index(client, kb, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = client.json("GET", f"/api/admin/kbs/{kb}/documents")
        documents = state["documents"]
        if any(doc["status"] in {"ERROR", "SKIPPED"} for doc in documents):
            codes = [error.get("error_code", "") for error in state.get("errors", [])]
            raise RuntimeError(f"Test document failed to index. Pipeline error codes: {codes}")
        if len(documents) == 1 and documents[0]["status"] == "INDEXED":
            return documents[0]["id"]
        time.sleep(1)
    raise TimeoutError(f"The test document did not reach INDEXED in {timeout}s")


def mcp_check(client, kb, document, question):
    headers = {"Accept": "application/json, text/event-stream"}

    def rpc(method, params, seq=None):
        body = {"jsonrpc": "2.0", "method": method, "params": params}
        if seq is not None:
            body["id"] = seq
        content, result_headers = client.request(
            "POST", "/mcp", body, headers=headers, expect=(200,) if seq is not None else (200, 202, 204)
        )
        if result_headers.get("Mcp-Session-Id"):
            headers["Mcp-Session-Id"] = result_headers["Mcp-Session-Id"]
        if seq is None:
            return
        if "text/event-stream" in result_headers.get("Content-Type", ""):
            messages = [json.loads(l[5:].strip()) for l in content.splitlines() if l.startswith(b"data:")]
            reply = next(msg for msg in messages if msg.get("id") == seq)
        else:
            reply = json.loads(content)
        check(reply.get("id") == seq and "result" in reply, f"MCP {method} failed")
        return reply["result"]

    hello = rpc("initialize", {
        "protocolVersion": "2025-11-25", "capabilities": {},
        "clientInfo": {"name": "librarian-smoke", "version": "1"},
    }, 1)
    headers["MCP-Protocol-Version"] = hello["protocolVersion"]
    rpc("notifications/initialized", {})
    names = {t["name"] for t in rpc("tools/list", {}, 2)["tools"]}
    check(names == {"librarian_list_kbs", "librarian_search", "librarian_get_document"}, "MCP tool registry")
    listing = rpc("tools/call", {"name": "librarian_list_kbs", "arguments": {}}, 3)
    check(not listing.get("isError") and kb in json.dumps(listing), "MCP could not find the test KB")
    answer = rpc("tools/call", {"name": "librarian_search",
                                "arguments": {"question": question, "kb_ids": [kb]}}, 4)
    check(not answer.get("isError") and any(
        f["document_id"] == document for block in answer["structuredContent"]["blocks"] for f in block["findings"]
    ), "MCP search missed the document found via REST")
    view = rpc("tools/call", {"name": "librarian_get_document",
                              "arguments": {"document_id": document, "format": "md"}}, 5)
    check(not view.get("isError") and question in view["structuredContent"]["markdown"], "MCP Markdown missing")


def run(args):
    admin, anonymous = Client(args.url), Client(args.url)
    check(isinstance(anonymous.json("GET", "/api/openapi.json")["paths"], dict), "OpenAPI missing")
    check(anonymous.json("GET", "/api/me")["anonymous"], "Anonymous principal unavailable")
    anonymous.request("GET", "/api/admin/users", expect=(401, 403))
    password = secrets.token_urlsafe(24)
    account = {"username": "smoke_admin", "password": password, "full_name": "Smoke Test",
               "token": get_setup_token(args.env_file)}
    first = admin.json("POST", "/api/auth/setup", account)
    admin.csrf = first["csrf_token"]
    check(first.get("role") == "ADMIN" and admin.csrf, "First admin session missing")
    check(admin.json("GET", "/api/me")["username"] == account["username"], "Session cookie not accepted")
    anonymous.request("POST", "/api/auth/setup", account, expect=(404, 409))
    admin.request("POST", "/api/me/key", csrf=False, expect=(403,))
    admin.json("POST", "/api/me/key")
    key = admin.json("POST", "/api/me/key/reveal", {"password": password})["value"]
    check(Client(args.url, key=key).json("GET", "/api/me")["role"] == "ADMIN", "Bearer key rejected")
    print("OK setup, session, CSRF, key")
    with tempfile.TemporaryDirectory(prefix="librarian-smoke-", dir=args.entry) as folder:
        # The read-only entry volume is consumed by an unprivileged container UID.
        Path(folder).chmod(0o755)
        source = Path(folder) / "smoke.md"
        marker = "Кварцевый маяк"
        text = f"# Атлас экспедиции\n\n{marker} указывает путь экспедиции к научной станции.\n"
        source.write_bytes(text.encode("utf-8"))
        source.chmod(0o644)
        kb = admin.json("POST", "/api/admin/kbs", {
            "name": Path(folder).name, "description": "Атлас экспедиции, проверка поиска",
            "source_kind": "SUBFOLDER", "source_path": Path(folder).name, "is_public": False,
        })["id"]
        try:
            document = wait_for_index(admin, kb, args.timeout)
            check(kb not in {r["id"] for r in anonymous.json("GET", "/api/kbs")}, "Private KB visible")
            question = {"question": marker, "kb_mode": "EXPLICIT", "kb_ids": [kb], "stream": False}
            anonymous.request("POST", "/api/search", question, expect=(403,))
            anonymous.request("GET", f"/api/documents/{document}/source", expect=(403, 404))
            original, _ = admin.request("GET", f"/api/documents/{document}/source")
            check(original == source.read_bytes(), "Downloaded original differs")
            html, headers = admin.request("GET", f"/api/documents/md/{document}/")
            check(marker in html.decode() and "default-src 'none'" in headers.get("Content-Security-Policy", ""),
                  "Rendered document or CSP missing")
            print("OK conversion, indexing, ACL, source and Markdown view")
            result = admin.json("POST", "/api/search", question)
            found = [f for b in result["blocks"] for f in b["findings"]]
            check(any(f["document_id"] == document and f["kb_id"] == kb for f in found), "Private search missed fixture")
            stream = admin.json("POST", "/api/search", {**question, "stream": True})
            raw, event_headers = admin.request("GET", stream["stream_url"], headers={"Accept": "text/event-stream"})
            events = [line[6:].strip() for line in raw.decode().splitlines() if line.startswith("event:")]
            check(events and events[0] == "search.accepted" and events[-1] == "search.done"
                  and "search.block" in events and "text/event-stream" in event_headers.get("Content-Type", ""),
                  "Incomplete search event stream")
            check(admin.json("GET", "/api/search/sessions")["total"] >= 1, "Search history missing")
            print("OK REST search, SSE and history")
            mcp_check(Client(args.url, key=key), kb, document, marker)
            admin.json("PATCH", f"/api/admin/kbs/{kb}", {"is_public": True})
            public = anonymous.json("POST", "/api/search", question)
            check(any(f["document_id"] == document for b in public["blocks"] for f in b["findings"]),
                  "Published KB is not searchable anonymously")
            state = admin.json("GET", "/api/system/state")
            check(state["components"] and "queue" in state, "Monitoring missing")
            print("OK MCP, anonymous publication and monitoring")
        finally:
            admin.request("DELETE", f"/api/admin/kbs/{kb}", expect=(200, 202, 204))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--entry", type=Path, required=True, help="Host directory bind-mounted as /entry")
    parser.add_argument("--env-file", type=Path, help="Optional Compose .env containing LIBRARIAN_SETUP_TOKEN")
    parser.add_argument("--timeout", type=int, default=600, help="Seconds allowed for initial indexing")
    try:
        run(parser.parse_args())
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        sys.exit(f"Smoke failed: {exc}")
