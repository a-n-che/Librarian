import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.serve import public_config


@pytest.mark.parametrize("trusted,peer,expected_host,expected_scheme", [
    ("", "127.0.0.1", "127.0.0.1", "http"),
    ("172.30.0.5", "192.0.2.88", "192.0.2.88", "http"),
    ("172.30.0.5", "172.30.0.5", "198.51.100.77", "https"),
    ("10.9.0.3, 2001:db8::/64", "2001:db8::5", "198.51.100.77", "https"),
])
def test_only_configured_proxy_can_replace_audit_client_and_scheme(monkeypatch, trusted, peer, expected_host, expected_scheme):
    monkeypatch.setenv("LIBRARIAN_TRUSTED_PROXIES", trusted)
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "*")
    endpoint = FastAPI()

    @endpoint.get("/")
    def identity(request: Request):
        return {"client": request.client.host, "scheme": request.url.scheme}

    config = public_config(endpoint)
    config.load()
    browser = TestClient(config.loaded_app, base_url="http://internal", client=(peer, 50001))
    response = browser.get("/", headers={"X-Forwarded-For": "203.0.113.66, 198.51.100.77",
                                         "X-Forwarded-Proto": "https"})
    assert response.json() == {"client": expected_host, "scheme": expected_scheme}


def test_trusted_proxies_requires_addresses_or_networks(monkeypatch):
    monkeypatch.setenv("LIBRARIAN_TRUSTED_PROXIES", "127.0.0.1,*")
    with pytest.raises(ValueError, match="LIBRARIAN_TRUSTED_PROXIES"):
        public_config(FastAPI())
