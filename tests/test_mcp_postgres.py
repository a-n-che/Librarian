"""Use an actual service-account key, PostgreSQL ACLs, and a read-only document."""
import os
import socket
import subprocess
import threading
import time
from contextlib import contextmanager
from uuid import uuid4
from zipfile import ZipFile

import pytest
import uvicorn
from sqlalchemy import text

from app import documents, mcp
from app.documents_render import build_root
from test_identity_postgres import bootstrap, environment


def test_mcp_key_one_shot_search_and_document_access(environment, monkeypatch, tmp_path):
    browser, database = environment
    browser.app.include_router(mcp.router)
    browser.app.include_router(documents.router)
    csrf = bootstrap(browser)
    service = {"username": "agent", "full_name": "Агент библиотеки", "role": "USER", "is_service": True}
    user = browser.post("/api/admin/users", headers=csrf, json=service).json()["id"]
    key_id = browser.post(f"/api/admin/users/{user}/keys", headers=csrf).json()["id"]
    bearer = {"Authorization": "Bearer " + browser.get(f"/api/admin/users/{user}/key").json()["value"]}
    kb, doc_id = uuid4(), uuid4()
    entry = tmp_path / "entry"
    results = tmp_path / "results"
    folder = entry / "Регламенты"
    folder.mkdir(parents=True)
    (folder / "порядок.md").write_text("Регламент", encoding="utf-8")
    root = results / str(kb) / "порядок.md.md"
    build_root("# Регламент", root)
    with ZipFile(root.with_name(root.name + ".zip"), "w") as archive:
        archive.writestr("document.md", "# Регламент")
    monkeypatch.setenv("LIBRARIAN_ENTRY_POINT", str(entry))
    monkeypatch.setenv("LIBRARIAN_RESULTS_DIR", str(results))
    with database() as conn:
        conn.execute(text("""INSERT INTO knowledge_bases (id,name,description,source_kind,source_path,
            status,is_public,indexing_settings,created_at,updated_at) VALUES
            (:kb,'Регламенты','Внутренние документы','SUBFOLDER','Регламенты','READY',false,'{}',now(),now())"""),
                     {"kb": kb})
        conn.execute(text("""INSERT INTO documents (id,kb_id,source_path,file_name,format,checksum,size_bytes,
            status,archive_name,created_at,updated_at) VALUES (:id,:kb,'порядок.md','порядок.md','MD','hash',
            10,'INDEXED','порядок.md.md.zip',now(),now())"""), {"id": doc_id, "kb": kb})
        conn.execute(text("INSERT INTO settings (key,value,updated_at) VALUES ('models.llm.mode','\"off\"',now())"))

    def call(name, params=None):
        return browser.post("/mcp", headers=bearer, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                            "params": {"name": name, "arguments": params or {}}})

    assert not call("librarian_list_kbs").json()["result"]["structuredContent"]["items"]
    # With no visible KBs, the actual search pipeline returns a one-block result
    # without model/index services; no history/session is created for this channel.
    search = call("librarian_search", {"question": "Каков срок?"}).json()["result"]
    assert search["structuredContent"]["blocks"][0]["status"] == "not_found"
    assert browser.get(f"/api/documents/{doc_id}/source", headers=bearer).status_code == 403
    argument = {"document_id": str(doc_id), "format": "md"}
    assert call("librarian_get_document", argument).json()["result"]["isError"]
    with database() as conn:
        conn.execute(text("INSERT INTO kb_permissions(id,kb_id,user_id,granted_at) VALUES (:id,:kb,:u,now())"),
                     {"id": uuid4(), "kb": kb, "u": user})
        assert conn.execute(text("SELECT count(*) FROM search_sessions")).scalar_one() == 0
        assert conn.execute(text("SELECT value FROM metrics_counters WHERE name='mcp_calls'")).scalar_one() == 3
    assert call("librarian_list_kbs").json()["result"]["structuredContent"]["items"][0]["id"] == str(kb)
    assert call("librarian_get_document", argument).json()["result"]["structuredContent"]["markdown"] == "# Регламент"
    source_url = call("librarian_get_document", {**argument, "format": "source"}).json()["result"]["structuredContent"]["url"]
    assert browser.get(source_url, headers=bearer).text == "Регламент"
    assert browser.delete(f"/api/admin/keys/{key_id}", headers=csrf).status_code == 200
    assert call("librarian_list_kbs").status_code == 401


@contextmanager
def _live_http(app):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False,
                                                ws="none", proxy_headers=False, lifespan="off"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 8
            while thread.is_alive() and not server.started and time.monotonic() < deadline:
                time.sleep(0.02)
            assert server.started
            yield port
        finally:
            server.should_exit = True
            thread.join(8)


def test_official_mcp_client_over_http(environment):
    sdk = os.getenv("LIBRARIAN_MCP_SDK_PYTHON")
    if not sdk:
        pytest.skip("Set LIBRARIAN_MCP_SDK_PYTHON to a dedicated environment with the official mcp 1.x SDK")
    browser, _ = environment
    browser.app.include_router(mcp.router)
    csrf = bootstrap(browser)
    browser.post("/api/me/key", headers=csrf).raise_for_status()
    key = browser.post("/api/me/key/reveal", headers=csrf, json={"password": "strong-pass"}).json()["value"]
    # Use a dedicated process for the SDK because it requires its own Pydantic version.
    program = """
import asyncio, os
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
async def main():
    async with httpx.AsyncClient(headers={"Authorization": "Bearer " + os.environ["LIBRARIAN_SDK_TEST_KEY"]},
                                 trust_env=False) as http:
        async with streamable_http_client(os.environ["LIBRARIAN_SDK_TEST_URL"], http_client=http) as streams:
            async with ClientSession(streams[0], streams[1]) as session:
                hello = await session.initialize()
                assert hello.serverInfo.name == "librarian"
                assert len((await session.list_tools()).tools) == 3
                result = await session.call_tool("librarian_list_kbs", {})
                assert not result.isError and result.structuredContent == {"items": []}
asyncio.run(main())
"""
    with _live_http(browser.app) as port:
        env = dict(os.environ, LIBRARIAN_SDK_TEST_KEY=key, LIBRARIAN_SDK_TEST_URL=f"http://127.0.0.1:{port}/mcp")
        subprocess.run([sdk, "-B", "-c", program], check=True, env=env, timeout=30)


def test_canonical_link_through_tls_reverse_proxy(environment, monkeypatch, tmp_path):
    import ipaddress
    import ssl
    from datetime import UTC, datetime, timedelta
    from http.client import HTTPConnection
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import httpx
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    browser, _ = environment
    browser.app.include_router(mcp.router)
    browser.app.include_router(documents.router)
    csrf = bootstrap(browser)
    browser.post("/api/me/key", headers=csrf).raise_for_status()
    bearer = browser.post("/api/me/key/reveal", headers=csrf, json={"password": "strong-pass"}).json()["value"]
    monkeypatch.setattr(documents, "authorized_document", lambda *args: {})
    monkeypatch.setattr(documents, "source_exists", lambda doc: True)
    id_ = str(uuid4())
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    cert = (x509.CertificateBuilder().issuer_name(name).subject_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(minutes=10)).add_extension(
                x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
            .sign(key, hashes.SHA256()))
    cert_file, key_file = tmp_path / "proxy.crt", tmp_path / "proxy.key"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    with _live_http(browser.app) as upstream_port:
        class Proxy(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                connection = HTTPConnection("127.0.0.1", upstream_port, timeout=4)
                try:
                    connection.request("POST", self.path, body, {**dict(self.headers),
                                       "Host": "librarian-app:8000", "X-Forwarded-Proto": "https"})
                    response = connection.getresponse()
                    data = response.read()
                    self.send_response(response.status)
                    self.send_header("Content-Type", response.getheader("Content-Type"))
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                finally:
                    connection.close()

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Proxy) as proxy:
            origin = f"https://127.0.0.1:{proxy.server_port}"
            monkeypatch.setenv("LIBRARIAN_PUBLIC_URL", origin)
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(cert_file, key_file)
            proxy.socket = tls.wrap_socket(proxy.socket, server_side=True)
            serving = threading.Thread(target=proxy.serve_forever, daemon=True)
            serving.start()
            try:
                with httpx.Client(verify=ssl.create_default_context(cafile=str(cert_file)), trust_env=False) as client:
                    response = client.post(origin + "/mcp", headers={"Authorization": "Bearer " + bearer,
                                           "Origin": origin, "X-Forwarded-Host": "incorrect.invalid"},
                                           json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                 "params": {"name": "librarian_get_document",
                                                            "arguments": {"document_id": id_, "format": "source"}}})
                    response.raise_for_status()
                    assert response.json()["result"]["structuredContent"]["url"] == origin + f"/api/documents/{id_}/source"
            finally:
                proxy.shutdown()
                serving.join(4)
