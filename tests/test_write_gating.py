"""Write-tool gating: --read-only / --enabled-tools must actually block tools.

The CLI writes BEAKER_READ_ONLY / BEAKER_ENABLED_TOOLS env vars; the
lifespan must load them into ServerSettings and every mutating tool must
refuse to run when blocked.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from unittest.mock import MagicMock

import pytest
from fastmcp.exceptions import ToolError

from mcp_beaker.config import ServerSettings
from mcp_beaker.servers import LifespanContext, beaker_lifespan, check_write_allowed, mcp
from mcp_beaker.servers.general import whoami
from mcp_beaker.servers.jobs import (
    cancel_job,
    clone_job,
    extend_watchdog,
    set_job_response,
    submit_job,
    watch_job,
)
from mcp_beaker.servers.systems import (
    loan_system,
    power_system,
    provision_system,
    release_system,
    reserve_system,
    return_loan,
)
from tests.conftest import SAMPLE_JOB_XML


def _make_ctx(mock_client, beaker_config, settings: ServerSettings) -> MagicMock:
    lifespan = LifespanContext(
        client=mock_client,
        config=beaker_config,
        settings=settings,
    )
    ctx = MagicMock()
    ctx.request_context.lifespan_context = lifespan
    return ctx


@pytest.fixture()
def read_only_ctx(mock_client, beaker_config):
    return _make_ctx(mock_client, beaker_config, ServerSettings(read_only=True))


@pytest.fixture()
def allowlist_ctx(mock_client, beaker_config):
    return _make_ctx(
        mock_client,
        beaker_config,
        ServerSettings(enabled_tools=["power_system"]),
    )


# Every tool that mutates Beaker state. Each entry is a zero-arg callable
# taking the ctx, with arguments sufficient to reach the write gate.
WRITE_TOOLS: list[Callable[[MagicMock], Awaitable[str]]] = [
    lambda ctx: reserve_system(ctx, fqdn="host1.example.com"),
    lambda ctx: release_system(ctx, fqdn="host1.example.com"),
    lambda ctx: power_system(ctx, fqdn="host1", action="off"),
    lambda ctx: loan_system(ctx, fqdn="host1", recipient="jdoe"),
    lambda ctx: return_loan(ctx, fqdn="host1"),
    lambda ctx: provision_system(ctx, fqdn="host1", distro_tree_id=100),
    lambda ctx: submit_job(ctx, job_xml=SAMPLE_JOB_XML, force=True),
    lambda ctx: clone_job(ctx, job_id="J:100"),
    lambda ctx: cancel_job(ctx, task_id="J:100"),
    lambda ctx: watch_job(ctx, job_id="100"),
    lambda ctx: extend_watchdog(ctx, task_id=1, seconds=60),
    lambda ctx: set_job_response(ctx, task_id="J:100", response="ack"),
]

WRITE_TOOL_IDS = [
    "reserve_system",
    "release_system",
    "power_system",
    "loan_system",
    "return_loan",
    "provision_system",
    "submit_job",
    "clone_job",
    "cancel_job",
    "watch_job",
    "extend_watchdog",
    "set_job_response",
]


class TestReadOnlyMode:
    @pytest.mark.parametrize("tool_call", WRITE_TOOLS, ids=WRITE_TOOL_IDS)
    async def test_write_tool_rejected(self, tool_call, read_only_ctx, mock_client):
        with pytest.raises(ToolError, match="read-only mode"):
            await tool_call(read_only_ctx)
        mock_client.systems_power.assert_not_awaited()
        mock_client.systems_reserve.assert_not_awaited()
        mock_client.jobs_upload.assert_not_awaited()
        mock_client.taskactions_stop.assert_not_awaited()

    async def test_read_tools_unaffected(self, read_only_ctx, mock_client):
        """Read tools must keep working in read-only mode."""
        result = await whoami(read_only_ctx)
        assert "testuser" in result
        mock_client.whoami.assert_awaited_once()

    async def test_error_is_tool_error_not_string(self, read_only_ctx):
        """The gate raises ToolError so clients see isError=true, not a string."""
        with pytest.raises(ToolError) as exc_info:
            await power_system(read_only_ctx, fqdn="host1", action="off")
        assert not str(exc_info.value).startswith("Error:")


class TestEnabledToolsFilter:
    async def test_tool_on_allowlist_allowed(self, allowlist_ctx, mock_client):
        result = await power_system(allowlist_ctx, fqdn="host1", action="reboot")
        assert "reboot" in result.lower()
        mock_client.systems_power.assert_awaited_once()

    async def test_tool_off_allowlist_rejected(self, allowlist_ctx, mock_client):
        with pytest.raises(ToolError, match="not in the enabled tools list"):
            await reserve_system(allowlist_ctx, fqdn="host1.example.com")
        mock_client.systems_reserve.assert_not_awaited()

    async def test_read_tools_bypass_allowlist(self, allowlist_ctx, mock_client):
        """The allowlist gates write tools; read tools stay available."""
        result = await whoami(allowlist_ctx)
        assert "testuser" in result


class TestServerSettingsFromEnv:
    def test_read_only_from_env(self, monkeypatch):
        monkeypatch.setenv("BEAKER_READ_ONLY", "true")
        settings = ServerSettings.from_env()
        assert settings.read_only is True
        assert settings.enabled_tools == []

    def test_enabled_tools_parsed(self, monkeypatch):
        monkeypatch.setenv("BEAKER_ENABLED_TOOLS", "power_system, whoami ,")
        settings = ServerSettings.from_env()
        assert settings.enabled_tools == ["power_system", "whoami"]
        assert settings.read_only is False

    def test_defaults_when_unset(self, monkeypatch):
        monkeypatch.delenv("BEAKER_READ_ONLY", raising=False)
        monkeypatch.delenv("BEAKER_ENABLED_TOOLS", raising=False)
        settings = ServerSettings.from_env()
        assert settings.read_only is False
        assert settings.enabled_tools == []

    async def test_blank_env_defaults_allow_writes(self, mock_client, beaker_config, monkeypatch):
        """Default settings (no env vars) must not block write tools."""
        monkeypatch.delenv("BEAKER_READ_ONLY", raising=False)
        monkeypatch.delenv("BEAKER_ENABLED_TOOLS", raising=False)
        ctx = _make_ctx(mock_client, beaker_config, ServerSettings.from_env())
        result = await reserve_system(ctx, fqdn="host1.example.com")
        assert "reserved" in result.lower()


class TestLifespanWiring:
    """Run the real beaker_lifespan (not a hand-built context).

    Covers what the per-tool tests miss: ServerSettings.from_env() wiring
    of BEAKER_READ_ONLY into the lifespan context (so check_write_allowed
    actually rejects a write tool) and the client.aclose() teardown.
    """

    async def test_read_only_env_reaches_settings_and_teardown_closes_client(
        self,
        monkeypatch,
    ):
        monkeypatch.setenv("BEAKER_URL", "https://beaker.test.example.com")
        monkeypatch.setenv("BEAKER_READ_ONLY", "true")
        monkeypatch.delenv("BEAKER_ENABLED_TOOLS", raising=False)

        async with beaker_lifespan(mcp) as lifespan_ctx:
            assert lifespan_ctx.settings.read_only is True
            assert lifespan_ctx.config.url == "https://beaker.test.example.com"

            ctx = MagicMock()
            ctx.request_context.lifespan_context = lifespan_ctx
            with pytest.raises(ToolError, match="read-only mode"):
                check_write_allowed(ctx, "power_system")

            # Touch the pooled HTTP client so the teardown has work to do.
            pooled = lifespan_ctx.client._get_http_client()
            assert not pooled.is_closed

        assert pooled.is_closed
        assert lifespan_ctx.client._http_client is None


class TestWorkerContextAccess:
    """Task-mode tools run without a wire request: ctx.request_context is
    None and lifespan state must come from the server-cached result."""

    def test_beaker_client_worker_path(self, mock_client, beaker_config):
        from mcp_beaker.servers import LifespanContext, beaker_client

        lifespan = LifespanContext(
            client=mock_client, config=beaker_config, settings=ServerSettings()
        )
        ctx = MagicMock()
        ctx.request_context = None
        ctx.lifespan_context = lifespan  # what Context.lifespan_context yields in a worker
        assert beaker_client(ctx) is mock_client

    def test_beaker_client_foreground_path_unchanged(self, mock_client, beaker_config):
        from mcp_beaker.servers import LifespanContext, beaker_client

        lifespan = LifespanContext(
            client=mock_client, config=beaker_config, settings=ServerSettings()
        )
        ctx = MagicMock()
        ctx.request_context.lifespan_context = lifespan
        assert beaker_client(ctx) is mock_client
