"""Beaker MCP server instance and tool registration."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import BaseModel, ConfigDict

from mcp_beaker.client import BeakerClient
from mcp_beaker.config import BeakerConfig, ServerSettings

__all__ = ["mcp"]

logger = logging.getLogger("mcp-beaker")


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
    yield LifespanContext(client=client, config=config, settings=settings)

    logger.info("Beaker MCP server shutting down.")


def beaker_client(ctx) -> BeakerClient:  # noqa: ANN001
    """Retrieve the BeakerClient from the lifespan context.

    This is the DI helper every tool calls. Uses the standard FastMCP v3
    access pattern: ``ctx.request_context.lifespan_context``.
    """
    return ctx.request_context.lifespan_context.client


def beaker_settings(ctx: object) -> ServerSettings:
    """Retrieve the ServerSettings from the lifespan context."""
    settings: ServerSettings = ctx.request_context.lifespan_context.settings  # type: ignore[attr-defined]
    return settings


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


mcp = FastMCP("Beaker MCP", lifespan=beaker_lifespan)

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
