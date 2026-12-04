import httpx
import pytest
from fastapi.testclient import TestClient

import main

client = TestClient(main.app)


@pytest.fixture(autouse=True)
def reset():
    main._hits.clear()
    yield


def fake_resolver(mapping):
    def f(host, port):
        return mapping.get(host, ["93.184.216.34"])
    return f


@pytest.mark.parametrize("d", [
    "127.0.0.1", "localhost", "169.254.169.254", "10.1.2.3", "172.16.0.5",
    "192.168.1.1", "[::1]", "0.0.0.0", "foo.localhost", "[::ffff:127.0.0.1]",
    "100.64.0.1", "[fd00::1]", "[fe80::1]", "224.0.0.1", "http://127.0.0.1:8080",
    "example.com:22", "ftp://example.com",
])
def test_ssrf_blocked_literals(d):
    r = client.get("/scrape", params={"domain": d})
    assert r.status_code == 400, (d, r.text)


def test_domain_resolving_to_private_mock(monkeypatch):
    monkeypatch.setattr(main, "resolve_host", fake_resolver({"evil.example": ["10.0.0.5"]}))
    r = client.get("/scrape", params={"domain": "evil.example"})
    assert r.status_code == 400


def test_domain_mixed_public_private_mock(monkeypatch):
    monkeypatch.setattr(main, "resolve_host", fake_resolver({"evil.example": ["93.184.216.34", "169.254.169.254"]}))
    assert client.get("/scrape", params={"domain": "evil.example"}).status_code == 400


def test_redirect_to_internal_blocked_mock(monkeypatch):
    monkeypatch.setattr(main, "resolve_host", fake_resolver({"internal.test": ["127.0.0.1"]}))
    def handler(req):
        return httpx.Response(302, headers={"location": "http://internal.test/products.json"})
    monkeypatch.setattr(main, "make_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False))
    r = client.get("/scrape", params={"domain": "shop.example"})
    assert r.status_code == 400


def test_redirect_to_metadata_ip_blocked_mock(monkeypatch):
    monkeypatch.setattr(main, "resolve_host", fake_resolver({}))
    def handler(req):
        return httpx.Response(301, headers={"location": "http://169.254.169.254/latest/meta-data"})
    monkeypatch.setattr(main, "make_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False))
    assert client.get("/scrape", params={"domain": "shop.example"}).status_code == 400


def test_too_many_redirects_mock(monkeypatch):
    monkeypatch.setattr(main, "resolve_host", fake_resolver({}))
    handler = lambda req: httpx.Response(302, headers={"location": "https://shop.example/a"})
    monkeypatch.setattr(main, "make_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False))
    r = client.get("/scrape", params={"domain": "shop.example"})
    assert r.status_code == 400 and "redirect" in r.json()["detail"].lower()


SAMPLE = {"products": [{"id": 1, "title": "Shoe", "handle": "shoe", "vendor": "V", "product_type": "T",
          "variants": [{"id": 9, "title": "S", "sku": "A", "price": "10.00", "compare_at_price": None, "available": True},
                       {"id": 10, "title": "M", "sku": "B", "price": "10.00", "compare_at_price": "12.00", "available": False}]}]}


def mock_ok(monkeypatch, payload=SAMPLE, status=200, content=None):
    monkeypatch.setattr(main, "resolve_host", fake_resolver({}))
    def handler(req):
        if content is not None:
            return httpx.Response(status, content=content)
        return httpx.Response(status, json=payload)
    monkeypatch.setattr(main, "make_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False))


def test_scrape_ok_mock(monkeypatch):
    mock_ok(monkeypatch)
    r = client.get("/scrape", params={"domain": "https://Shop.example/", "limit": 5})
    assert r.status_code == 200
    j = r.json()
    assert j["store"] == "https://shop.example" and j["product_count"] == 1 and j["out_of_stock_variants"] == 1


def test_non_200_mock(monkeypatch):
    mock_ok(monkeypatch, status=404)
    assert client.get("/scrape", params={"domain": "shop.example"}).status_code == 502


def test_invalid_json_mock(monkeypatch):
    mock_ok(monkeypatch, content=b"<html>")
    assert client.get("/scrape", params={"domain": "shop.example"}).status_code == 502


def test_oversize_mock(monkeypatch):
    monkeypatch.setattr(main, "MAX_RESPONSE_BYTES", 100)
    mock_ok(monkeypatch, content=b"x" * 1000)
    assert client.get("/scrape", params={"domain": "shop.example"}).status_code == 502


def test_limit_bounds():
    assert client.get("/scrape", params={"domain": "a.com", "limit": 251}).status_code == 422
    assert client.get("/scrape", params={"domain": "a.com", "limit": 0}).status_code == 422


def test_rate_limit(monkeypatch):
    mock_ok(monkeypatch)
    monkeypatch.setattr(main, "RATE_LIMIT_REQUESTS", 3)
    codes = [client.get("/scrape", params={"domain": "shop.example"}).status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]
    # different key not affected
    r = client.get("/scrape", params={"domain": "shop.example"}, headers={"x-api-key": "other"})
    assert r.status_code == 200


def test_health():
    assert client.get("/health").json()["status"] == "ok"


def test_is_public_ip():
    assert main.is_public_ip("93.184.216.34")
    for ip in ["127.0.0.1", "10.0.0.1", "169.254.1.1", "::1", "fc00::1", "::ffff:10.0.0.1", "240.0.0.1", "not-ip"]:
        assert not main.is_public_ip(ip)


def test_real_allbirds_payload_through_mock():
    """REAL payload (allbirds.com/products.json?limit=3 saved 2026-12-03 via curl, trimmed to 1 product/3 variants) served through a MOCK transport."""
    import json, pathlib
    payload = json.loads(pathlib.Path(__file__).with_name("fixtures").joinpath("allbirds_real_sample.json").read_text())
    from _pytest.monkeypatch import MonkeyPatch
    mp = MonkeyPatch()
    try:
        mock_ok(mp, payload=payload)
        r = client.get("/scrape", params={"domain": "allbirds.com", "limit": 3})
        assert r.status_code == 200 and r.json()["product_count"] == len(payload["products"]) >= 1
    finally:
        mp.undo()


@pytest.mark.live
def test_live_real_store():
    """REAL network test; fails on boxes whose DNS returns fake-IP (198.18.x) because the SSRF guard blocks it by design."""
    with TestClient(main.app) as c:
        r = c.get("/scrape", params={"domain": "allbirds.com", "limit": 3})
    assert r.status_code == 200, r.text

def test_proxy_secret_missing_header_forbidden(monkeypatch):
    monkeypatch.setenv("RAPIDAPI_PROXY_SECRET", "test-secret")
    mock_ok(monkeypatch)
    r = client.get("/scrape", params={"domain": "shop.example"})
    assert r.status_code == 403


def test_proxy_secret_wrong_header_forbidden(monkeypatch):
    monkeypatch.setenv("RAPIDAPI_PROXY_SECRET", "test-secret")
    mock_ok(monkeypatch)
    r = client.get("/scrape", params={"domain": "shop.example"}, headers={"X-RapidAPI-Proxy-Secret": "wrong"})
    assert r.status_code == 403


def test_proxy_secret_correct_header_ok(monkeypatch):
    monkeypatch.setenv("RAPIDAPI_PROXY_SECRET", "test-secret")
    mock_ok(monkeypatch)
    r = client.get("/scrape", params={"domain": "shop.example"}, headers={"X-RapidAPI-Proxy-Secret": "test-secret"})
    assert r.status_code == 200


def test_health_open_when_proxy_secret_set(monkeypatch):
    monkeypatch.setenv("RAPIDAPI_PROXY_SECRET", "test-secret")
    assert client.get("/health").status_code == 200

