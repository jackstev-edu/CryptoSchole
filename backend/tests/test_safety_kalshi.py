"""Proof that nothing but GET can reach Kalshi production, and signing matches the documented format."""

from __future__ import annotations

import base64

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa

from cryptoschole.clients.kalshi_auth import KalshiSigner, signing_text
from cryptoschole.clients.kalshi_http import DEMO_BASE, PROD_BASE, KalshiHTTP, KalshiHTTPError, guard_request
from cryptoschole.safety import LiveTradingForbidden


def _pem(key) -> bytes:
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())


@pytest.fixture(scope="module")
def rsa_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "post", "delete"])
@pytest.mark.parametrize("host", ["external-api.kalshi.com", "api.elections.kalshi.com"])
def test_non_get_to_production_is_forbidden(method: str, host: str) -> None:
    with pytest.raises(LiveTradingForbidden):
        guard_request(method, f"https://{host}/trade-api/v2/portfolio/events/orders")


@pytest.mark.parametrize("host", ["external-api.demo.kalshi.co", "demo-api.kalshi.co"])
def test_demo_hosts_accept_orders(host: str) -> None:
    guard_request("POST", f"https://{host}/trade-api/v2/portfolio/events/orders", signed=True)
    guard_request("DELETE", f"https://{host}/trade-api/v2/portfolio/events/orders/abc", signed=True)


def test_other_hosts_schemes_and_signed_prod_requests_are_forbidden() -> None:
    for url in ("https://evil.example.com/trade-api/v2/markets",
                "https://external-api.kalshi.com.evil.io/trade-api/v2/markets",
                "https://demo.kalshi.co.attacker.net/x"):
        with pytest.raises(LiveTradingForbidden):
            guard_request("GET", url)
    with pytest.raises(LiveTradingForbidden):
        guard_request("GET", "http://external-api.demo.kalshi.co/trade-api/v2/markets")
    with pytest.raises(LiveTradingForbidden):
        guard_request("GET", f"{PROD_BASE}/portfolio/balance", signed=True)
    guard_request("GET", f"{PROD_BASE}/markets")


async def test_client_refuses_production_writes_without_touching_the_network(rsa_key) -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"markets": [], "cursor": ""})

    client = KalshiHTTP(PROD_BASE, transport=httpx.MockTransport(handler))
    for method in ("POST", "PUT", "DELETE"):
        with pytest.raises(LiveTradingForbidden):
            await client.request(method, "/portfolio/events/orders", json={"ticker": "X"})
    assert sent == []
    assert await client.list_markets(series_ticker="KXBTCD", status="open") == []
    assert [r.method for r in sent] == ["GET"]
    # The httpx hook is a second, independent guard.
    with pytest.raises(LiveTradingForbidden):
        await client._client.post(f"{PROD_BASE}/portfolio/events/orders", json={})
    await client.aclose()

    with pytest.raises(LiveTradingForbidden):
        KalshiHTTP(PROD_BASE, signer=KalshiSigner("id", _pem(rsa_key)))
    with pytest.raises(LiveTradingForbidden):
        KalshiHTTP("https://example.com/trade-api/v2")


async def test_demo_client_signs_with_documented_headers(rsa_key) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(201, json={"order_id": "abc", "fill_count": "0.00", "remaining_count": "1.00", "ts_ms": 1})

    client = KalshiHTTP(DEMO_BASE, signer=KalshiSigner("key-id-123", _pem(rsa_key)), transport=httpx.MockTransport(handler))
    await client.request("POST", "/portfolio/events/orders", json={"ticker": "T"}, auth=True)
    await client.request("GET", "/portfolio/orders", params={"limit": 5}, auth=True)
    await client.aclose()

    post, get = seen
    assert post.headers["KALSHI-ACCESS-KEY"] == "key-id-123"
    ts = post.headers["KALSHI-ACCESS-TIMESTAMP"]
    assert ts.isdigit() and len(ts) == 13  # milliseconds
    # Verify exactly as Kalshi does: RSA-PSS/SHA-256, MGF1-SHA256, salt = digest length,
    # over timestamp + METHOD + path (from /trade-api/v2, no query string).
    for request, method, path in ((post, "POST", "/trade-api/v2/portfolio/events/orders"),
                                  (get, "GET", "/trade-api/v2/portfolio/orders")):
        text = f"{request.headers['KALSHI-ACCESS-TIMESTAMP']}{method}{path}".encode()
        rsa_key.public_key().verify(
            base64.b64decode(request.headers["KALSHI-ACCESS-SIGNATURE"]), text,
            padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH), hashes.SHA256(),
        )
    assert "limit=5" in str(get.url)


def test_signing_text_matches_documented_example() -> None:
    # docs: sign timestamp + method + path, with the query string stripped.
    assert signing_text(1703123456789, "get", "/trade-api/v2/portfolio/orders?limit=5") == (
        "1703123456789GET/trade-api/v2/portfolio/orders"
    )


def test_ed25519_keys_sign_the_text_directly() -> None:
    key = ed25519.Ed25519PrivateKey.generate()
    signer = KalshiSigner("id", _pem(key))
    assert signer.key_type == "ed25519"
    headers = signer.headers("DELETE", "/trade-api/v2/portfolio/events/orders/abc?market_ticker=T", timestamp_ms=1700000000000)
    key.public_key().verify(base64.b64decode(headers["KALSHI-ACCESS-SIGNATURE"]),
                            b"1700000000000DELETE/trade-api/v2/portfolio/events/orders/abc")


def test_rsa_key_type_detected(rsa_key) -> None:
    assert KalshiSigner("id", _pem(rsa_key)).key_type == "rsa"


async def test_auth_without_key_fails_cleanly() -> None:
    client = KalshiHTTP(DEMO_BASE, transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    with pytest.raises(KalshiHTTPError):
        await client.request("POST", "/portfolio/events/orders", json={}, auth=True)
    await client.aclose()


async def test_429_backs_off_then_succeeds(monkeypatch) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(429, json={"error": {"code": "too_many_requests", "message": "too many requests"}})
        return httpx.Response(200, json={"series": {"ticker": "KXBTCD"}})

    import cryptoschole.clients.kalshi_http as mod

    monkeypatch.setattr(mod, "_backoff", lambda attempt, **_: 0.0)
    client = KalshiHTTP(PROD_BASE, transport=httpx.MockTransport(handler))
    assert (await client.get_series("KXBTCD"))["ticker"] == "KXBTCD"
    assert calls["n"] == 3
    await client.aclose()
