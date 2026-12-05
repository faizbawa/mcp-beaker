"""Beaker MCP server instance and tool registration."""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.middleware.response_limiting import ResponseLimitingMiddleware
from pydantic import BaseModel, ConfigDict

from mcp_beaker.client import BeakerClient
from mcp_beaker.config import BeakerConfig, ServerSettings
from mcp_beaker.instructions import USAGE_INSTRUCTIONS

__all__ = ["mcp"]

logger = logging.getLogger("mcp-beaker")


def _int_env(name: str, default: int, minimum: int) -> int:
    """Read an int from the environment, falling back to the default on
    parse errors or values below the minimum (a zero/negative response cap
    would crash middleware construction at import time)."""
    try:
        value = int(os.environ.get(name, str(default)))
    except ValueError:
        return default
    return value if value >= minimum else default


# 2026-07-28 protocol: clients may cache the tool list for this many seconds.
# Inert for clients that do not negotiate caching.
CACHE_TTL = _int_env("BEAKER_CACHE_TTL", 300, minimum=0)

# Hard cap on tool responses whose output is unbounded, protecting the
# client's context (e.g. full job-results XML). Responses over the cap are
# truncated with an explicit marker.
#
# Scoped, not global: ResponseLimitingMiddleware nulls a limited tool's
# advertised outputSchema (a truncated response cannot honor a declared
# schema), so fixed-shape tools (whoami, get_job_status, get_system_details,
# ...) stay unlimited. The tools listed here all return formatted strings
# whose size scales with the query, and carry no outputSchema to lose.
MAX_RESPONSE_BYTES = _int_env("BEAKER_MAX_RESPONSE_BYTES", 200_000, minimum=1024)

UNBOUNDED_OUTPUT_TOOLS = [
    "search_tasks",        # up to 500 formatted task lines
    "list_systems",        # up to 200 formatted system lines
    "search_systems",      # advancedsearch results, limit-parameterized
    "list_distro_trees",   # one formatted block per distro tree
    "list_jobs",           # full per-job details when fetch_details=true
    "get_job_results_xml", # raw Beaker results XML — unbounded
    "get_job_logs",        # one line per log file across all recipes/tasks
    "get_system_history",  # unbounded activity history entries
]


class LifespanContext(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    client: BeakerClient
    config: BeakerConfig
    settings: ServerSettings


@asynccontextmanager
async def beaker_lifespan(server: FastMCP) -> AsyncIterator[LifespanContext]:
    """Create the BeakerClient and app context at startup."""
    config = BeakerConfig.from_env()
    settings = ServerSettings.from_env()

    logger.info("Connecting to Beaker at %s (auth=%s)", config.url, config.auth_method)
    if settings.read_only:
        logger.info("Read-only mode enabled — write tools will be blocked.")
    if settings.enabled_tools:
        logger.info("Enabled tools filter: %s", settings.enabled_tools)

    client = BeakerClient(config)
    try:
        yield LifespanContext(client=client, config=config, settings=settings)
    finally:
        # Close the shared httpx connection pool so shutdown is clean.
        await client.aclose()
        logger.info("Beaker MCP server shutting down.")


def beaker_client(ctx) -> BeakerClient:  # noqa: ANN001
    """Retrieve the BeakerClient from the lifespan context.

    This is the DI helper every tool calls. Works in BOTH execution modes:
    foreground requests (``ctx.request_context.lifespan_context.client``)
    and background task workers, where ``ctx.request_context`` is None (no
    wire request exists) and the server-cached lifespan result is read via
    the ``ctx.lifespan_context`` property instead.
    """
    rc = getattr(ctx, 'request_context', None)
    if rc is not None:
        return rc.lifespan_context.client
    return ctx.lifespan_context.client


def beaker_settings(ctx: object) -> ServerSettings:
    """Retrieve the ServerSettings from the lifespan context (both modes)."""
    rc = getattr(ctx, 'request_context', None)
    if rc is not None:
        return rc.lifespan_context.settings  # type: ignore[attr-defined]
    return ctx.lifespan_context.settings  # type: ignore[attr-defined]


def check_write_allowed(ctx: object, tool_name: str) -> None:
    """Raise ToolError if a write tool is blocked by server settings.

    Blocks the tool when the server runs in read-only mode
    (``--read-only`` / ``BEAKER_READ_ONLY``) or when an enabled-tools
    allowlist (``--enabled-tools`` / ``BEAKER_ENABLED_TOOLS``) is set and
    the tool is not on it. Every mutating tool must call this first.
    """
    settings = beaker_settings(ctx)
    if settings.read_only:
        raise ToolError(f"'{tool_name}' is blocked — server is running in read-only mode.")
    if settings.enabled_tools and tool_name not in settings.enabled_tools:
        raise ToolError(f"'{tool_name}' is not in the enabled tools list.")


mcp = FastMCP(
    "Beaker MCP",
    lifespan=beaker_lifespan,
    instructions=USAGE_INSTRUCTIONS,
    cache_ttl=CACHE_TTL,
    cache_scope="private",
)
mcp.add_middleware(
    ResponseLimitingMiddleware(max_size=MAX_RESPONSE_BYTES, tools=UNBOUNDED_OUTPUT_TOOLS)
)

# Tasks extension (io.modelcontextprotocol/tasks): when the optional
# `mcp-beaker[tasks]` extra is installed, tools marked task=True (watch_job,
# reserve_system) can run as background tasks for clients that support the
# extension. Without the extra, those tools simply run synchronously as before.
# Registration is conditional because FastMCP refuses to START a server that
# has task-enabled tools without the extension (validated in the lifespan).
try:
    from fastmcp_tasks import TasksExtension

    mcp.add_extension(TasksExtension())
except ImportError:
    pass

# Import tool modules to register them with the MCP server.
# This must happen after mcp is created so the @mcp.tool() decorators can reference it.
from mcp_beaker.servers import (  # noqa: E402, F401
    distros,
    general,
    jobs,
    prompts,
    resources,
    systems,
    tasks,
)
