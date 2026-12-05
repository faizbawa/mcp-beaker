"""Beaker API client wrapping XML-RPC and REST endpoints.

Handles cookie-based session management and three auth strategies:
  1. Password via XML-RPC ``auth.login_password()``
  2. Kerberos via native GSSAPI/SPNEGO (``kerberos_backend="http"``, default)
  3. Kerberos via ``bkr`` CLI subprocesses (``kerberos_backend="bkr"``)
"""

from __future__ import annotations

import asyncio
import base64
import http.client
import logging
import math
import ssl
import threading
import xmlrpc.client
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote, urlparse

import httpx

from mcp_beaker.config import BeakerConfig
from mcp_beaker.exceptions import (
    BeakerAuthenticationError,
    BeakerConfigError,
    BeakerConnectionError,
    BeakerNotFoundError,
    BeakerXMLRPCError,
)
from mcp_beaker.utils import bkr_cli

try:
    import gssapi

    _HAS_GSSAPI = True
except ImportError:
    gssapi = None  # type: ignore[assignment]
    _HAS_GSSAPI = False

logger = logging.getLogger("mcp-beaker")

# Rate-limit handling for REST calls: honor Retry-After on HTTP 429,
# capped so a hostile/broken server cannot stall the event loop, and
# give up (raising the mapped error) after this many retries.
_RATE_LIMIT_MAX_RETRIES = 2
_RATE_LIMIT_MAX_WAIT_SECONDS = 30.0
_RATE_LIMIT_DEFAULT_WAIT_SECONDS = 1.0


def _retry_after_seconds(value: str | None) -> float:
    """Parse a ``Retry-After`` header into a wait in seconds.

    Accepts both delta-seconds and HTTP-date forms. The wait is capped at
    ``_RATE_LIMIT_MAX_WAIT_SECONDS``; a missing or unparseable header —
    or a non-finite (``nan``/``inf``) or non-positive value, which would
    otherwise make ``asyncio.sleep`` return immediately — falls back to
    a short default instead of failing open (no wait).
    """
    wait: float | None = None
    if value:
        stripped = value.strip()
        try:
            wait = float(stripped)
        except ValueError:
            try:
                when = parsedate_to_datetime(stripped)
                # parsedate_to_datetime returns a NAIVE datetime for the
                # tz-less date formats (RFC 850 / asctime); coerce it to
                # UTC so the subtraction below cannot raise TypeError.
                if when.tzinfo is None:
                    when = when.replace(tzinfo=UTC)
                wait = (when - datetime.now(tz=UTC)).total_seconds()
            except (TypeError, ValueError):
                wait = None
    if wait is None or not math.isfinite(wait) or wait <= 0:
        return _RATE_LIMIT_DEFAULT_WAIT_SECONDS
    return min(wait, _RATE_LIMIT_MAX_WAIT_SECONDS)


def _is_login_redirect(url: httpx.URL) -> bool:
    """True when a followed redirect landed on the Beaker login page.

    Compares the URL path (``/login``) rather than substring-matching the
    whole URL, so a Beaker host whose name merely contains "login"
    (e.g. ``loginnode01.example.com``) is not mistaken for a redirect.
    """
    path = urlparse(str(url)).path
    return path == "/login" or path.startswith("/login/")


def _is_anonymous_xmlrpc_fault(exc: BeakerXMLRPCError) -> bool:
    """True when Beaker rejected the call because the session is anonymous."""
    text = exc.fault_string.lower()
    return "identityfailure" in text or "anonymous access denied" in text


# ---------------------------------------------------------------------------
# XML-RPC cookie transport
# ---------------------------------------------------------------------------


class CookieTransport(xmlrpc.client.SafeTransport):
    """XML-RPC transport that persists cookies across calls.

    Beaker uses HTTP cookies to track authenticated sessions, so cookies
    returned by ``auth.login_password()`` must be forwarded on subsequent
    calls.
    """

    def __init__(self, ssl_context: ssl.SSLContext | None = None) -> None:
        super().__init__(context=ssl_context)
        self._cookies: list[str] = []

    def send_headers(self, connection: Any, headers: Any) -> None:
        if self._cookies:
            connection.putheader("Cookie", "; ".join(self._cookies))
        super().send_headers(connection, headers)

    def parse_response(self, response: Any) -> Any:
        for header in response.msg.get_all("Set-Cookie") or []:
            cookie = header.split(";", 1)[0]
            if cookie and cookie not in self._cookies:
                self._cookies.append(cookie)
        return super().parse_response(response)


# ---------------------------------------------------------------------------
# Beaker client
# ---------------------------------------------------------------------------


class BeakerClient:
    """High-level client for the Beaker XML-RPC and REST APIs.

    Instantiated once per server lifespan and shared across tool calls
    via dependency injection.
    """

    def __init__(self, config: BeakerConfig) -> None:
        if not config.url:
            raise BeakerConfigError(
                "No Beaker URL configured. Set the BEAKER_URL environment "
                "variable or pass --beaker-url."
            )
        self.config = config
        self._ssl_context = config.make_ssl_context()
        self._proxy: xmlrpc.client.ServerProxy | None = None
        self._cookie_transport: CookieTransport | None = None
        self._authenticated = False
        self._session_cookie: str | None = None
        self._http_client: httpx.AsyncClient | None = None
        # http.client-based XML-RPC transports are NOT thread-safe: concurrent
        # tool calls (each dispatched via asyncio.to_thread) interleaving on
        # one shared proxy corrupt the connection state (observed live as
        # "Idle" / "Request-sent" errors under parallel calls). This lock
        # serializes XML-RPC transactions and proxy replacement. It is only
        # ever held inside worker threads -- never across an await.
        self._xmlrpc_lock = threading.Lock()

    # -- XML-RPC ------------------------------------------------------------

    def _new_proxy(self) -> xmlrpc.client.ServerProxy:
        """Create a fresh XML-RPC proxy (new TCP connection)."""
        with self._xmlrpc_lock:
            self._cookie_transport = CookieTransport(ssl_context=self._ssl_context)
            proxy = xmlrpc.client.ServerProxy(
                self.config.rpc_url, transport=self._cookie_transport,
            )
            self._proxy = proxy
            return proxy

    def _get_proxy(self) -> xmlrpc.client.ServerProxy:
        if self._proxy is None:
            return self._new_proxy()
        return self._proxy

    def _ensure_password_auth(self) -> None:
        """Authenticate with username/password if not already done."""
        if self._authenticated:
            return
        proxy = self._get_proxy()
        if not self.config.username or not self.config.password:
            raise BeakerAuthenticationError(
                "Password auth requires BEAKER_USERNAME and BEAKER_PASSWORD environment variables."
            )
        try:
            proxy.auth.login_password(self.config.username, self.config.password)
        except xmlrpc.client.Fault as exc:
            raise BeakerAuthenticationError(f"Beaker login failed: {exc.faultString}") from exc
        except Exception as exc:
            raise BeakerConnectionError(
                f"Could not connect to Beaker at {self.config.url}: {exc}"
            ) from exc
        self._authenticated = True

    def _ensure_spnego_auth(self) -> None:
        """Authenticate via HTTP Negotiate/SPNEGO, storing the session cookie.

        Requires the ``gssapi`` package and a valid Kerberos ticket (``kinit``).
        The Beaker server returns a ``beaker_auth_token`` cookie on ``GET /login``
        with a valid Negotiate header; that cookie is injected into the XML-RPC
        transport so subsequent calls are authenticated.
        """
        if self._authenticated:
            return
        if not _HAS_GSSAPI:
            raise BeakerAuthenticationError(
                "Kerberos auth via SPNEGO requires the 'gssapi' package. "
                "Install it with: pip install gssapi  "
                "(or: pip install mcp-beaker[kerberos])"
            )

        host = urlparse(self.config.url).hostname
        service_name = gssapi.Name(
            f"HTTP@{host}",
            name_type=gssapi.NameType.hostbased_service,
        )
        try:
            ctx = gssapi.SecurityContext(name=service_name, usage="initiate")
            token = base64.b64encode(ctx.step()).decode("ascii")
        except gssapi.raw.misc.GSSError as exc:
            exc_str = str(exc).lower()
            if "expired" in exc_str or "no credentials" in exc_str:
                raise BeakerAuthenticationError(
                    "Kerberos ticket expired or missing. "
                    "Run: kinit -c FILE:/tmp/krb5cc_beaker your-user@YOUR.REALM"
                ) from exc
            raise BeakerAuthenticationError(
                f"Kerberos/GSSAPI error during SPNEGO negotiation: {exc}"
            ) from exc

        # NOTE: the httpx.get below is synchronous. This method is always
        # dispatched via asyncio.to_thread (see ensure_auth), so it never
        # blocks the event loop.
        verify = self._get_verify()
        response = httpx.get(
            f"{self.config.url}/login",
            headers={"Authorization": f"Negotiate {token}"},
            follow_redirects=True,
            verify=verify,
        )
        cookie = response.cookies.get("beaker_auth_token")
        if not cookie:
            raise BeakerAuthenticationError(
                "SPNEGO negotiation completed but Beaker did not return a session cookie. "
                f"HTTP {response.status_code}: {response.text[:200]}"
            )

        self._get_proxy()
        self._cookie_transport._cookies.append(f"beaker_auth_token={cookie}")
        self._session_cookie = cookie
        self._authenticated = True
        logger.info("SPNEGO authentication successful for %s", host)

    async def ensure_auth(self) -> None:
        """Establish a Beaker session with the configured auth method.

        Single dispatch point for password (XML-RPC ``login_password``) and
        Kerberos/SPNEGO (``kerberos_backend="http"``); the ``bkr`` CLI
        backend needs no session. The auth routines are synchronous (XML-RPC
        login / SPNEGO HTTP exchange), so they run in a worker thread —
        calling them directly on the event loop would block every other
        tool call for the duration of the login round-trip. Used both for
        initial authentication and for re-authentication after a connection
        reset or an expired session cookie.
        """
        if self.config.auth_method == "password":
            await asyncio.to_thread(self._ensure_password_auth)
        elif (
            self.config.auth_method == "kerberos"
            and self.config.kerberos_backend == "http"
        ):
            await asyncio.to_thread(self._ensure_spnego_auth)

    async def _retry_with_fresh_proxy(self, _call: Any) -> Any:
        """Re-run an XML-RPC call on a fresh proxy after a connection failure.

        Drops the authenticated state (a reset invalidates the session), so
        the call re-authenticates first when a session existed. A failure on
        the retry is terminal — it is mapped to the typed errors instead of
        looping.
        """
        self._new_proxy()
        if self._authenticated:
            self._authenticated = False
            await self.ensure_auth()
        try:
            return await asyncio.to_thread(_call, self._proxy)
        except xmlrpc.client.Fault as exc:
            raise BeakerXMLRPCError(exc.faultCode, exc.faultString) from exc
        except Exception as exc:
            raise BeakerConnectionError(
                f"Could not connect to Beaker at {self.config.url}: {exc}"
            ) from exc

    async def call_xmlrpc(self, method: str, *args: Any) -> Any:
        """Call a Beaker XML-RPC method, handling auth and threading.

        Automatically retries once with a fresh proxy if the connection
        is stale (keep-alive timeout on the server side).
        """
        proxy = self._get_proxy()

        def _call(p: xmlrpc.client.ServerProxy) -> Any:
            # Serialized: the shared proxy's http.client connection cannot
            # carry two transactions at once (see _xmlrpc_lock note above).
            with self._xmlrpc_lock:
                obj: Any = p
                for part in method.split("."):
                    obj = getattr(obj, part)
                return obj(*args)

        try:
            return await asyncio.to_thread(_call, proxy)
        except xmlrpc.client.Fault as exc:
            raise BeakerXMLRPCError(exc.faultCode, exc.faultString) from exc
        except (ConnectionError, OSError, http.client.HTTPException) as exc:
            logger.debug("XML-RPC connection failed (%s), retrying with fresh proxy", exc)
            return await self._retry_with_fresh_proxy(_call)
        except Exception as exc:
            err_msg = str(exc)
            if err_msg in ("Idle", "Request-sent", "") or "RemoteDisconnected" in err_msg:
                logger.debug("Stale XML-RPC connection (%s), retrying with fresh proxy", exc)
                return await self._retry_with_fresh_proxy(_call)
            raise BeakerConnectionError(
                f"Could not connect to Beaker at {self.config.url}: {exc}"
            ) from exc

    def _clear_session(self) -> None:
        """Drop cached Beaker cookies so the next auth attempt is forced."""
        self._authenticated = False
        self._session_cookie = None
        if self._cookie_transport is not None:
            self._cookie_transport._cookies.clear()

    async def call_xmlrpc_authenticated(self, method: str, *args: Any) -> Any:
        """Call an XML-RPC method that requires authentication.

        Password auth uses XML-RPC ``login_password``.  Kerberos with
        ``kerberos_backend="http"`` uses native SPNEGO; callers using the
        ``bkr`` CLI path bypass this method entirely.

        Beaker's ``beaker_auth_token`` cookie expires (typically 6 hours).
        If a cached session is rejected as Anonymous, re-authenticate once
        and retry. A second Anonymous fault is raised as-is.
        """
        await self.ensure_auth()
        try:
            return await self.call_xmlrpc(method, *args)
        except BeakerXMLRPCError as exc:
            if not _is_anonymous_xmlrpc_fault(exc):
                raise
            logger.info(
                "Beaker XML-RPC session expired (%s); re-authenticating",
                exc.fault_string,
            )
            self._clear_session()
            await self.ensure_auth()
            return await self.call_xmlrpc(method, *args)

    # -- REST / HTTP --------------------------------------------------------

    def _get_verify(self) -> bool | ssl.SSLContext:
        """Build the SSL verification parameter for httpx.

        Re-uses the same SSL context that the XML-RPC transport uses.
        Falls back to ``ssl_verify`` bool when no custom context exists.
        """
        if self._ssl_context is not None:
            return self._ssl_context
        return self.config.ssl_verify

    def _get_http_client(self) -> httpx.AsyncClient:
        """Return the shared async HTTP client, creating it lazily.

        A single client is reused across every REST call so TCP/TLS
        connections are pooled instead of being re-established (and
        re-handshaked) per call. The Beaker session token is NOT stored
        on the client (neither per-request ``cookies=``, deprecated in
        httpx 0.28, nor the client cookie jar, which would replay stale
        tokens after ``_clear_session``); it travels as an explicit
        ``Cookie`` header assembled per request in ``_request()``.
        """
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = httpx.AsyncClient(
                verify=self._get_verify(), follow_redirects=True,
            )
        return self._http_client

    async def aclose(self) -> None:
        """Close the shared HTTP client. Called from the server lifespan teardown."""
        if self._http_client is not None and not self._http_client.is_closed:
            await self._http_client.aclose()
        self._http_client = None

    def _auth_headers(self, headers: dict[str, str] | None) -> dict[str, str]:
        """Merge caller headers with the session-cookie header.

        The ``beaker_auth_token`` is sent as an explicit ``Cookie`` header
        (only when a session cookie exists — anonymous REST calls, e.g.
        under the ``bkr`` backend, send none) instead of httpx's
        per-request ``cookies=`` (deprecated) or the shared client's
        cookie jar, which would keep replaying a stale token after
        ``_clear_session`` rotated it away.
        """
        merged = dict(headers) if headers else {}
        if self._session_cookie:
            merged.setdefault(
                "Cookie", f"beaker_auth_token={self._session_cookie}"
            )
        return merged

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        params: dict[str, str] | list[tuple[str, str]] | None = None,
        timeout: float = 30.0,
        ensure_auth: bool = False,
    ) -> httpx.Response:
        """Make an HTTP request to the Beaker REST API on the shared client.

        Single consolidation point for GET/POST/PATCH: assembles the
        session-cookie header, detects login redirects, maps 404/401/403
        to typed errors, and honors ``Retry-After`` on HTTP 429 (wait
        capped at 30s, up to 2 retries before raising the mapped error).
        """
        if ensure_auth:
            await self.ensure_auth()
        url = f"{self.config.url}{path}"
        client = self._get_http_client()
        request_headers = self._auth_headers(headers)

        for attempt in range(_RATE_LIMIT_MAX_RETRIES + 1):
            try:
                # Never rely on the shared client's cookie jar: it silently
                # accumulates Set-Cookie from earlier responses and replays
                # them (e.g. a stale beaker_auth_token after _clear_session,
                # while XML-RPC re-auth is pending, or under the bkr backend
                # where REST calls must stay anonymous). The jar is cleared
                # before every attempt so only the explicit Cookie header
                # above ever reaches the wire.
                client.cookies.clear()
                response = await client.request(
                    method,
                    url,
                    json=json_body,
                    headers=request_headers,
                    params=params,
                    timeout=timeout,
                )
                if response.status_code == 429 and attempt < _RATE_LIMIT_MAX_RETRIES:
                    wait = _retry_after_seconds(response.headers.get("Retry-After"))
                    logger.info(
                        "Beaker rate-limited %s %s (HTTP 429, attempt %d/%d); "
                        "retrying in %.1fs",
                        method,
                        path,
                        attempt + 1,
                        _RATE_LIMIT_MAX_RETRIES + 1,
                        wait,
                    )
                    await asyncio.sleep(wait)
                    continue
                # Match the redirect target's PATH, not a substring of the
                # whole URL — a host named loginnode01.example.com must not
                # be mistaken for the Beaker login page.
                if response.url and _is_login_redirect(response.url):
                    raise BeakerAuthenticationError(
                        f"Beaker redirected to login for {path}. "
                        "This endpoint requires authentication."
                    )
                try:
                    response.raise_for_status()
                except httpx.HTTPStatusError as exc:
                    status = exc.response.status_code
                    if status == 404:
                        raise BeakerNotFoundError(f"Not found: {path}") from exc
                    if status in (401, 403):
                        raise BeakerAuthenticationError(
                            f"Authentication failed for {path} (HTTP {status})"
                        ) from exc
                    if status == 429:
                        raise BeakerConnectionError(
                            f"Beaker rate-limited {path} (HTTP 429) after "
                            f"{_RATE_LIMIT_MAX_RETRIES} retries."
                        ) from exc
                    raise
                return response
            except httpx.ConnectError as exc:
                raise BeakerConnectionError(
                    f"Could not connect to Beaker at {self.config.url}: {exc}"
                ) from exc
        raise AssertionError("unreachable: rate-limit loop always returns or raises")

    async def rest_get(
        self,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, str] | list[tuple[str, str]] | None = None,
        timeout: float = 30.0,
    ) -> httpx.Response:
        """Make a GET request to the Beaker REST API."""
        return await self._request(
            "GET", path, headers=headers, params=params, timeout=timeout,
        )

    async def rest_get_json(
        self,
        path: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """GET a JSON response from the Beaker REST API."""
        headers = kwargs.pop("headers", {})
        headers["Accept"] = "application/json"
        response = await self.rest_get(path, headers=headers, **kwargs)
        return response.json()

    async def rest_get_text(
        self,
        path: str,
        **kwargs: Any,
    ) -> str:
        """GET a text response from the Beaker REST API."""
        response = await self.rest_get(path, **kwargs)
        return response.text

    async def rest_post_json(
        self,
        path: str,
        json_body: dict[str, Any] | None = None,
        *,
        timeout: float = 30.0,
    ) -> httpx.Response:
        """Make an authenticated POST request to the Beaker REST API."""
        return await self._request(
            "POST",
            path,
            json_body=json_body,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            timeout=timeout,
            ensure_auth=True,
        )

    async def rest_patch_json(
        self,
        path: str,
        json_body: dict[str, Any] | None = None,
        *,
        timeout: float = 30.0,
    ) -> httpx.Response:
        """Make an authenticated PATCH request to the Beaker REST API."""
        return await self._request(
            "PATCH",
            path,
            json_body=json_body,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            timeout=timeout,
            ensure_auth=True,
        )

    @property
    def _use_bkr(self) -> bool:
        """Whether to route authenticated calls through ``bkr`` CLI subprocesses.

        Controlled by ``config.kerberos_backend``:
          - ``"http"`` → native SPNEGO (requires ``gssapi``)
          - ``"bkr"``  → ``bkr`` CLI subprocesses (requires ``bkr`` on PATH)
        """
        if self.config.auth_method != "kerberos":
            return False
        if self.config.kerberos_backend == "bkr":
            if not bkr_cli.is_bkr_available():
                raise BeakerAuthenticationError(
                    "Kerberos backend 'bkr' selected but the 'bkr' CLI is not "
                    "on PATH. Install it with: yum install beaker-client"
                )
            return True
        if not _HAS_GSSAPI:
            raise BeakerAuthenticationError(
                "Kerberos backend 'http' selected but the 'gssapi' package is "
                "not installed. Install it with: pip install mcp-beaker[kerberos]"
            )
        return False

    # -- Convenience wrappers -----------------------------------------------
    # Authenticated operations are routed through ``bkr`` CLI when using
    # Kerberos, matching how the beaker-ai project handles auth.  Password
    # auth goes through XML-RPC with cookie-based sessions.

    async def whoami(self) -> dict[str, Any]:
        if self._use_bkr:
            return await bkr_cli.bkr_whoami()
        return await self.call_xmlrpc_authenticated("auth.who_am_i")

    async def lab_controllers(self) -> list[str]:
        return await self.call_xmlrpc("lab_controllers")

    async def jobs_filter(self, filters: dict[str, Any]) -> list[str]:
        return await self.call_xmlrpc("jobs.filter", filters)

    async def jobs_upload(self, job_xml: str) -> str:
        if self._use_bkr:
            return await bkr_cli.bkr_job_submit(job_xml)
        return await self.call_xmlrpc_authenticated("jobs.upload", job_xml)

    async def jobs_set_response(self, taskid: str, response: str) -> Any:
        if self._use_bkr:
            await bkr_cli.bkr_job_set_response(taskid, response)
            return None
        return await self.call_xmlrpc_authenticated(
            "jobs.set_response", taskid, response,
        )

    async def taskactions_to_xml(
        self,
        taskid: str,
        clone: bool = False,
        include_logs: bool = True,
    ) -> str:
        return await self.call_xmlrpc(
            "taskactions.to_xml", taskid, clone, True, include_logs,
        )

    async def taskactions_files(self, taskid: str) -> list[dict[str, Any]]:
        return await self.call_xmlrpc("taskactions.files", taskid)

    async def taskactions_stop(self, taskid: str, msg: str) -> Any:
        if self._use_bkr:
            await bkr_cli.bkr_job_cancel(taskid, msg)
            return None
        return await self.call_xmlrpc_authenticated(
            "taskactions.stop", taskid, "cancel", msg,
        )

    async def systems_reserve(self, fqdn: str) -> Any:
        if self._use_bkr:
            await bkr_cli.bkr_system_reserve(fqdn)
            return None
        return await self.call_xmlrpc_authenticated("systems.reserve", fqdn)

    async def systems_release(self, fqdn: str) -> Any:
        if self._use_bkr:
            await bkr_cli.bkr_system_release(fqdn)
            return None
        return await self.call_xmlrpc_authenticated("systems.release", fqdn)

    async def systems_power(
        self, action: str, fqdn: str, force: bool = False,
    ) -> Any:
        if self._use_bkr:
            await bkr_cli.bkr_system_power(fqdn, action, force=force)
            return None
        return await self.call_xmlrpc_authenticated(
            "systems.power", action, fqdn, False, force,
        )

    async def systems_provision(
        self,
        fqdn: str,
        distro_tree_id: int,
        ks_meta: str = "",
        kernel_options: str = "",
        kernel_options_post: str = "",
        kickstart: str = "",
        reboot: bool = True,
    ) -> Any:
        if self._use_bkr:
            await bkr_cli.bkr_system_provision(
                fqdn,
                distro_tree_id,
                ks_meta=ks_meta,
                kernel_options=kernel_options,
                kernel_options_post=kernel_options_post,
                kickstart=kickstart,
                reboot=reboot,
            )
            return None
        return await self.call_xmlrpc_authenticated(
            "systems.provision",
            fqdn,
            distro_tree_id,
            ks_meta,
            kernel_options,
            kernel_options_post,
            kickstart,
            reboot,
        )

    async def systems_loan_grant(
        self,
        fqdn: str,
        recipient: str | None = None,
        comment: str = "",
    ) -> None:
        """Grant a loan for a system.

        Uses ``bkr loan-grant`` when the bkr backend is active, otherwise
        calls ``POST /systems/<fqdn>/loans/`` on the Beaker REST API.
        """
        if self._use_bkr:
            await bkr_cli.bkr_loan_grant(fqdn, recipient=recipient, comment=comment)
            return
        body: dict[str, Any] = {}
        if recipient:
            body["recipient"] = {"user_name": recipient}
        if comment:
            body["comment"] = comment
        # NOTE: this POST is the one non-idempotent REST call that goes
        # through the 429 retry loop in _request() — if the server applies
        # the loan and then returns 429, the retry could double-grant it.
        await self.rest_post_json(f"/systems/{quote(fqdn, safe='')}/loans/", body or None)

    async def systems_loan_return(self, fqdn: str) -> None:
        """Return the current loan on a system.

        Uses ``bkr loan-return`` when the bkr backend is active, otherwise
        calls ``PATCH /systems/<fqdn>/loans/+current`` on the Beaker REST API.
        """
        if self._use_bkr:
            await bkr_cli.bkr_loan_return(fqdn)
            return
        await self.rest_patch_json(
            f"/systems/{quote(fqdn, safe='')}/loans/+current",
            {"finish": "now"},
        )

    async def systems_status(self, fqdn: str) -> dict[str, Any]:
        """Get system status including current loan and reservation.

        Calls ``GET /systems/<fqdn>/status`` on the Beaker REST API.
        """
        return await self.rest_get_json(f"/systems/{quote(fqdn, safe='')}/status")

    async def systems_history(
        self, fqdn: str, since: str | None = None,
    ) -> list[dict[str, Any]]:
        args: list[Any] = [fqdn]
        if since is not None:
            # Beaker's systems.history requires an xmlrpc DateTime, not a bare
            # string (a raw string raises "'since' must be an XML-RPC datetime").
            args.append(xmlrpc.client.DateTime(since))
        return await self.call_xmlrpc("systems.history", *args)

    async def systems_get_osmajor_arches(
        self, fqdn: str, tags: list[str] | None = None,
    ) -> dict[str, list[str]]:
        args: list[Any] = [fqdn]
        if tags is not None:
            args.append(tags)
        return await self.call_xmlrpc_authenticated("systems.get_osmajor_arches", *args)

    async def distrotrees_filter(
        self, filters: dict[str, Any],
    ) -> list[dict[str, Any]]:
        return await self.call_xmlrpc("distrotrees.filter", filters)

    async def distros_get_osmajors(
        self, tags: list[str] | None = None,
    ) -> list[str]:
        if tags is not None:
            return await self.call_xmlrpc("distros.get_osmajors", tags)
        return await self.call_xmlrpc("distros.get_osmajors")

    async def tasks_filter(
        self, filters: dict[str, Any],
    ) -> list[dict[str, Any]]:
        return await self.call_xmlrpc("tasks.filter", filters)

    async def recipes_tasks_extend(self, task_id: int, kill_time: int) -> Any:
        if self._use_bkr:
            await bkr_cli.bkr_watchdog_extend(f"T:{task_id}", kill_time)
            return None
        return await self.call_xmlrpc_authenticated(
            "recipes.tasks.extend", task_id, kill_time,
        )
