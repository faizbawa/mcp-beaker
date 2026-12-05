"""Tests for BeakerClient authentication strategies (SPNEGO, bkr CLI, password)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import httpx
import pytest

from mcp_beaker.client import BeakerClient
from mcp_beaker.config import BeakerConfig
from mcp_beaker.exceptions import BeakerAuthenticationError, BeakerXMLRPCError


def _make_client(**overrides) -> BeakerClient:
    defaults = {
        "url": "https://beaker.test.example.com",
        "auth_method": "kerberos",
        "kerberos_backend": "http",
        "ssl_verify": False,
    }
    defaults.update(overrides)
    return BeakerClient(BeakerConfig(**defaults))


# ---------------------------------------------------------------------------
# _use_bkr routing
# ---------------------------------------------------------------------------


class TestUseBkrRouting:
    def test_password_auth_never_uses_bkr(self):
        client = _make_client(auth_method="password", username="u", password="p")
        assert client._use_bkr is False

    @patch("mcp_beaker.client._HAS_GSSAPI", True)
    def test_http_backend_does_not_use_bkr(self):
        client = _make_client(kerberos_backend="http")
        assert client._use_bkr is False

    @patch("mcp_beaker.client._HAS_GSSAPI", False)
    def test_http_backend_raises_when_gssapi_missing(self):
        client = _make_client(kerberos_backend="http")
        with pytest.raises(BeakerAuthenticationError, match="gssapi"):
            _ = client._use_bkr

    @patch("mcp_beaker.client.bkr_cli.is_bkr_available", return_value=True)
    def test_bkr_backend_uses_bkr(self, _mock_avail):
        client = _make_client(kerberos_backend="bkr")
        assert client._use_bkr is True

    @patch("mcp_beaker.client.bkr_cli.is_bkr_available", return_value=False)
    def test_bkr_backend_raises_when_bkr_missing(self, _mock_avail):
        client = _make_client(kerberos_backend="bkr")
        with pytest.raises(BeakerAuthenticationError, match="bkr"):
            _ = client._use_bkr


# ---------------------------------------------------------------------------
# _ensure_spnego_auth
# ---------------------------------------------------------------------------


class TestSpnegoAuth:
    @patch("mcp_beaker.client._HAS_GSSAPI", False)
    def test_raises_when_gssapi_missing(self):
        client = _make_client()
        with pytest.raises(BeakerAuthenticationError, match="gssapi"):
            client._ensure_spnego_auth()

    @patch("mcp_beaker.client._HAS_GSSAPI", True)
    def test_skips_when_already_authenticated(self):
        client = _make_client()
        client._authenticated = True
        client._ensure_spnego_auth()

    @patch("mcp_beaker.client._HAS_GSSAPI", True)
    @patch("mcp_beaker.client.gssapi")
    @patch("mcp_beaker.client.httpx.get")
    def test_successful_spnego(self, mock_httpx_get, mock_gssapi):
        mock_ctx = MagicMock()
        mock_ctx.step.return_value = b"fake-token"
        mock_gssapi.SecurityContext.return_value = mock_ctx
        mock_gssapi.Name.return_value = MagicMock()
        mock_gssapi.NameType.hostbased_service = "hostbased"

        mock_response = MagicMock(spec=httpx.Response)
        mock_response.cookies = httpx.Cookies()
        mock_response.cookies.set("beaker_auth_token", "test-session-token")
        mock_response.status_code = 200
        mock_httpx_get.return_value = mock_response

        client = _make_client()
        client._ensure_spnego_auth()

        assert client._authenticated is True
        assert client._session_cookie == "test-session-token"
        assert any(
            "beaker_auth_token=test-session-token" in c
            for c in client._cookie_transport._cookies
        )

    @patch("mcp_beaker.client._HAS_GSSAPI", True)
    @patch("mcp_beaker.client.gssapi")
    @patch("mcp_beaker.client.httpx.get")
    def test_raises_when_no_cookie(self, mock_httpx_get, mock_gssapi):
        mock_ctx = MagicMock()
        mock_ctx.step.return_value = b"fake-token"
        mock_gssapi.SecurityContext.return_value = mock_ctx
        mock_gssapi.Name.return_value = MagicMock()
        mock_gssapi.NameType.hostbased_service = "hostbased"

        mock_response = MagicMock(spec=httpx.Response)
        mock_response.cookies = httpx.Cookies()
        mock_response.status_code = 200
        mock_response.text = "no cookie here"
        mock_httpx_get.return_value = mock_response

        client = _make_client()
        with pytest.raises(BeakerAuthenticationError, match="session cookie"):
            client._ensure_spnego_auth()


# ---------------------------------------------------------------------------
# Session cookie injection into REST calls
# ---------------------------------------------------------------------------


class TestSessionCookieInjection:
    async def test_rest_get_includes_cookie(self):
        client = _make_client()
        client._session_cookie = "my-cookie"

        seen: dict[str, str | None] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["cookie"] = request.headers.get("cookie")
            return httpx.Response(200, text="ok")

        client._http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            response = await client.rest_get("/test")
            assert response.status_code == 200
        finally:
            await client.aclose()

        assert seen["cookie"] == "beaker_auth_token=my-cookie"

    async def test_rest_get_no_cookie_when_not_set(self):
        client = _make_client(auth_method="password", username="u", password="p")

        seen: dict[str, str | None] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["cookie"] = request.headers.get("cookie")
            return httpx.Response(200, text="ok")

        client._http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            response = await client.rest_get("/test")
            assert response.status_code == 200
        finally:
            await client.aclose()

        assert seen["cookie"] is None

    async def test_session_cookie_sent_as_explicit_header(self):
        """The token travels in a Cookie request header (not httpx's
        deprecated per-request cookies=, and not the client cookie jar)."""
        client = _make_client()
        client._session_cookie = "my-cookie"

        seen: dict[str, str | None] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["cookie"] = request.headers.get("cookie")
            return httpx.Response(200, text="ok")

        client._http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            await client.rest_get("/test")
        finally:
            await client.aclose()

        assert seen["cookie"] == "beaker_auth_token=my-cookie"

    async def test_jar_cookies_are_not_replayed_after_session_cleared(self):
        """Set-Cookie accumulated by the shared client must NOT be replayed
        on later calls: after _clear_session (re-auth pending) or under the
        bkr backend (anonymous REST), requests must carry no cookie."""
        client = _make_client()
        client._session_cookie = "live-token"
        seen: dict[str, str | None] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["cookie"] = request.headers.get("cookie")
            if request.url.path == "/one":
                # Server tries to plant a (stale) session cookie.
                return httpx.Response(
                    200,
                    text="ok",
                    headers={"Set-Cookie": "beaker_auth_token=stale; Path=/"},
                )
            return httpx.Response(200, text="ok")

        client._http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            await client.rest_get("/one")
            # The jar really did accumulate the cookie; _request() must
            # clear it so it is never replayed.
            assert "beaker_auth_token" in client._http_client.cookies
            assert seen["cookie"] == "beaker_auth_token=live-token"

            # Simulate _clear_session(): token gone while re-auth pends.
            client._session_cookie = None
            await client.rest_get("/two")
        finally:
            await client.aclose()

        assert seen["cookie"] is None


# ---------------------------------------------------------------------------
# ensure_auth dispatches correctly
# ---------------------------------------------------------------------------


class TestEnsureAuth:
    async def test_ensure_auth_password(self):
        client = _make_client(auth_method="password", username="u", password="p")
        with patch.object(client, "_ensure_password_auth") as mock_pw:
            await client.ensure_auth()
            mock_pw.assert_called_once()

    async def test_ensure_auth_kerberos_http(self):
        client = _make_client(kerberos_backend="http")
        with patch.object(client, "_ensure_spnego_auth") as mock_spnego:
            await client.ensure_auth()
            mock_spnego.assert_called_once()

    async def test_ensure_auth_kerberos_bkr_is_noop(self):
        """When bkr backend is selected, ensure_auth does nothing (bkr handles auth)."""
        client = _make_client(kerberos_backend="bkr")
        await client.ensure_auth()


# ---------------------------------------------------------------------------
# call_xmlrpc_authenticated routing
# ---------------------------------------------------------------------------


class TestCallXmlrpcAuthenticated:
    async def test_routes_kerberos_http_to_spnego(self):
        client = _make_client(kerberos_backend="http")
        with (
            patch.object(client, "_ensure_spnego_auth") as mock_spnego,
            patch.object(client, "call_xmlrpc", return_value="ok") as mock_rpc,
        ):
            result = await client.call_xmlrpc_authenticated("auth.who_am_i")
            mock_spnego.assert_called_once()
            mock_rpc.assert_awaited_once_with("auth.who_am_i")
            assert result == "ok"

    async def test_kerberos_bkr_skips_spnego(self):
        client = _make_client(kerberos_backend="bkr")
        with (
            patch.object(client, "_ensure_spnego_auth") as mock_spnego,
            patch.object(client, "call_xmlrpc", return_value="ok") as mock_rpc,
        ):
            result = await client.call_xmlrpc_authenticated("auth.who_am_i")
            mock_spnego.assert_not_called()
            mock_rpc.assert_awaited_once_with("auth.who_am_i")
            assert result == "ok"

    async def test_routes_password_to_password_auth(self):
        client = _make_client(auth_method="password", username="u", password="p")
        with (
            patch.object(client, "_ensure_password_auth") as mock_pw,
            patch.object(client, "call_xmlrpc", return_value="ok") as mock_rpc,
        ):
            result = await client.call_xmlrpc_authenticated("auth.who_am_i")
            mock_pw.assert_called_once()
            mock_rpc.assert_awaited_once_with("auth.who_am_i")
            assert result == "ok"

    async def test_retries_spnego_on_expired_session(self):
        """Expired beaker_auth_token must re-SPNEGO once, not stay Anonymous."""
        client = _make_client(kerberos_backend="http")
        client._authenticated = True
        stale = BeakerXMLRPCError(
            1,
            "<class 'bkr.server.identity.IdentityFailure'>: "
            "403 Forbidden: Anonymous access denied",
        )
        fresh = {"username": "mbawa", "email_address": "mbawa@redhat.com"}

        def _spnego() -> None:
            client._authenticated = True

        with (
            patch.object(client, "_ensure_spnego_auth", side_effect=_spnego) as mock_spnego,
            patch.object(client, "call_xmlrpc", side_effect=[stale, fresh]) as mock_rpc,
        ):
            result = await client.call_xmlrpc_authenticated("auth.who_am_i")

        assert result == fresh
        assert mock_spnego.call_count == 2
        assert mock_rpc.await_count == 2
        assert client._authenticated is True

    async def test_does_not_retry_unrelated_xmlrpc_fault(self):
        client = _make_client(kerberos_backend="http")
        other = BeakerXMLRPCError(1, "jobs.upload: invalid XML")
        with (
            patch.object(client, "_ensure_spnego_auth") as mock_spnego,
            patch.object(client, "call_xmlrpc", side_effect=other) as mock_rpc,
        ):
            with pytest.raises(BeakerXMLRPCError, match="invalid XML"):
                await client.call_xmlrpc_authenticated("jobs.upload", "<job/>")
        mock_spnego.assert_called_once()
        mock_rpc.assert_awaited_once()

    async def test_raises_if_retry_still_anonymous(self):
        client = _make_client(kerberos_backend="http")
        stale = BeakerXMLRPCError(
            1,
            "<class 'bkr.server.identity.IdentityFailure'>: "
            "403 Forbidden: Anonymous access denied",
        )
        with (
            patch.object(client, "_ensure_spnego_auth"),
            patch.object(client, "call_xmlrpc", side_effect=[stale, stale]) as mock_rpc,
        ):
            with pytest.raises(BeakerXMLRPCError, match="Anonymous"):
                await client.call_xmlrpc_authenticated("auth.who_am_i")
        assert mock_rpc.await_count == 2
