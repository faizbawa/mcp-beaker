"""Tests for the consolidated REST layer in BeakerClient.

Covers the shared (pooled) httpx.AsyncClient, the 429/Retry-After retry
behavior, teardown via aclose(), and the consolidated error mapping.
All HTTP interactions are mocked at the httpx transport layer.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from mcp_beaker.client import BeakerClient, _retry_after_seconds
from mcp_beaker.config import BeakerConfig
from mcp_beaker.exceptions import (
    BeakerAuthenticationError,
    BeakerConnectionError,
    BeakerNotFoundError,
)


def _make_client(**overrides) -> BeakerClient:
    defaults = {
        "url": "https://beaker.test.example.com",
        "auth_method": "password",
        "username": "u",
        "password": "p",
        "ssl_verify": False,
    }
    defaults.update(overrides)
    return BeakerClient(BeakerConfig(**defaults))


def _install_transport(client: BeakerClient, handler) -> None:
    # follow_redirects=True matches the real shared client's configuration.
    client._http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        follow_redirects=True,
    )


# ---------------------------------------------------------------------------
# Retry-After parsing
# ---------------------------------------------------------------------------


class TestRetryAfterParsing:
    def test_delta_seconds(self):
        assert _retry_after_seconds("5") == 5.0

    def test_capped_at_maximum(self):
        assert _retry_after_seconds("120") == 30.0
        assert _retry_after_seconds("9999") == 30.0

    def test_missing_header_falls_back_to_default(self):
        assert _retry_after_seconds(None) == 1.0
        assert _retry_after_seconds("") == 1.0

    def test_garbage_header_falls_back_to_default(self):
        assert _retry_after_seconds("soon") == 1.0

    def test_non_positive_values_clamped_to_default(self):
        """Zero/negative waits must not fail open (asyncio.sleep returns
        immediately), so they fall back to the default wait."""
        assert _retry_after_seconds("0") == 1.0
        assert _retry_after_seconds("-5") == 1.0

    def test_non_finite_values_clamped_to_default(self):
        """float("nan")/float("inf") parse but would poison asyncio.sleep."""
        assert _retry_after_seconds("nan") == 1.0
        assert _retry_after_seconds("inf") == 1.0
        assert _retry_after_seconds("-inf") == 1.0

    def test_http_date_in_future(self):
        when = datetime.now(tz=UTC) + timedelta(hours=1)
        assert _retry_after_seconds(when.strftime("%a, %d %b %Y %H:%M:%S GMT")) == 30.0

    def test_http_date_in_past_falls_back_to_default(self):
        when = datetime.now(tz=UTC) - timedelta(hours=1)
        assert _retry_after_seconds(when.strftime("%a, %d %b %Y %H:%M:%S GMT")) == 1.0

    def test_tz_less_http_date_does_not_raise(self):
        """asctime HTTP-dates parse to a NAIVE datetime; subtracting an
        aware now() used to raise TypeError instead of mapping to a wait.
        """
        # Fixed past date: must fall back to the default, not raise.
        assert _retry_after_seconds("Sun Nov  6 08:49:37 1994") == 1.0
        # Future tz-less date: must be treated as UTC and capped, not raise.
        when = datetime.now(tz=UTC) + timedelta(hours=1)
        naive = when.strftime("%a %b %d %H:%M:%S %Y")
        assert _retry_after_seconds(naive) == 30.0


# ---------------------------------------------------------------------------
# Shared (pooled) HTTP client
# ---------------------------------------------------------------------------


class TestSharedHttpClient:
    async def test_client_reused_across_calls(self):
        client = _make_client()
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request.url.path)
            return httpx.Response(200, text="ok")

        _install_transport(client, handler)
        first = await client.rest_get("/one")
        pooled = client._http_client
        second = await client.rest_get("/two")
        assert first.status_code == 200
        assert second.status_code == 200
        assert calls == ["/one", "/two"]
        # One pooled client, not one per call.
        assert client._http_client is pooled
        assert client._get_http_client() is pooled
        await client.aclose()

    async def test_aclose_closes_the_pool(self):
        client = _make_client()

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="ok")

        _install_transport(client, handler)
        pooled = client._http_client
        await client.rest_get("/one")
        await client.aclose()
        assert pooled is not None
        assert pooled.is_closed
        assert client._http_client is None

    async def test_client_recreated_after_close(self):
        client = _make_client()

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="ok")

        _install_transport(client, handler)
        old = client._http_client
        await client.aclose()
        fresh = client._get_http_client()
        assert fresh is not old
        assert not fresh.is_closed
        await client.aclose()


# ---------------------------------------------------------------------------
# 429 / Retry-After handling
# ---------------------------------------------------------------------------


class TestRateLimitRetry:
    async def test_429_then_success(self):
        client = _make_client()
        attempts = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return httpx.Response(
                    429,
                    text="slow down",
                    headers={"Retry-After": "0"},
                )
            return httpx.Response(200, text="ok")

        _install_transport(client, handler)
        response = await client.rest_get("/systems")
        assert response.status_code == 200
        assert response.text == "ok"
        assert attempts == 2
        await client.aclose()

    async def test_persistent_429_raises_after_max_retries(self):
        client = _make_client()
        attempts = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            return httpx.Response(
                429,
                text="slow down",
                headers={"Retry-After": "0"},
            )

        _install_transport(client, handler)
        with pytest.raises(BeakerConnectionError, match="rate-limited"):
            await client.rest_get("/systems")
        # Initial attempt + 2 retries.
        assert attempts == 3
        await client.aclose()

    async def test_429_without_retry_after_header_still_retries(self):
        client = _make_client()
        attempts = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return httpx.Response(429, text="slow down")
            return httpx.Response(200, text="ok")

        _install_transport(client, handler)
        response = await client.rest_get("/systems")
        assert response.status_code == 200
        assert attempts == 2
        await client.aclose()


# ---------------------------------------------------------------------------
# Consolidated error mapping
# ---------------------------------------------------------------------------


class TestErrorMapping:
    async def test_404_maps_to_not_found(self):
        client = _make_client()

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, text="nope")

        _install_transport(client, handler)
        with pytest.raises(BeakerNotFoundError, match="/missing"):
            await client.rest_get("/missing")
        await client.aclose()

    async def test_401_maps_to_authentication_error(self):
        client = _make_client()

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, text="denied")

        _install_transport(client, handler)
        with pytest.raises(BeakerAuthenticationError, match="HTTP 401"):
            await client.rest_get("/systems")
        await client.aclose()

    async def test_redirect_to_login_page_raises_authentication_error(self):
        client = _make_client()

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/login":
                return httpx.Response(200, text="sign in")
            return httpx.Response(
                302,
                headers={
                    "Location": "https://beaker.test.example.com/login?next=%2Fsystems",
                },
            )

        _install_transport(client, handler)
        with pytest.raises(BeakerAuthenticationError, match="redirected to login"):
            await client.rest_get("/systems")
        await client.aclose()

    async def test_loginish_hostname_is_not_a_login_redirect(self):
        """A Beaker host named loginnode01 must not trip the redirect
        detector — the check matches the URL path, not the whole URL."""
        client = _make_client(url="https://loginnode01.example.com")

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="ok")

        _install_transport(client, handler)
        response = await client.rest_get("/systems")
        assert response.status_code == 200
        assert response.text == "ok"
        await client.aclose()

    async def test_post_json_ensures_auth_and_sends_body(self):
        client = _make_client()
        client._authenticated = True  # skip the XML-RPC login round-trip
        seen: dict[str, str] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["method"] = request.method
            seen["body"] = request.content.decode()
            return httpx.Response(201, json={"id": 1})

        _install_transport(client, handler)
        response = await client.rest_post_json("/systems/host/loans/", {"comment": "hi"})
        assert response.status_code == 201
        assert seen["method"] == "POST"
        assert '"comment"' in seen["body"]
        await client.aclose()
