"""General Beaker tools (2 read): whoami, lab controllers."""

from __future__ import annotations

import logging

from fastmcp import Context

from mcp_beaker.exceptions import BeakerError
from mcp_beaker.servers import beaker_client, mcp
from mcp_beaker.servers.helpers import READ_ONLY, tool_error
from mcp_beaker.utils.formatting import format_lab_controllers, format_whoami

logger = logging.getLogger("mcp-beaker")


@mcp.tool(
    tags={"beaker", "read", "general"},
    title="Who Am I",
    annotations=READ_ONLY,
)
async def whoami(ctx: Context) -> str:
    """Show the currently authenticated Beaker user.

    Verifies that credentials are working and returns the username
    and email associated with the current session.
    """
    client = beaker_client(ctx)
    try:
        info = await client.whoami()
        return format_whoami(info)
    except BeakerError as exc:
        tool_error(str(exc))
    except Exception as exc:
        logger.error("Failed to call whoami: %s", exc)
        tool_error(f"Failed to get user info: {exc}")


@mcp.tool(
    tags={"beaker", "read", "general"},
    title="List Lab Controllers",
    annotations=READ_ONLY,
)
async def list_lab_controllers(ctx: Context) -> str:
    """List all lab controllers attached to the Beaker server.

    Lab controllers manage system provisioning in specific labs.
    Useful for troubleshooting distro availability issues.
    """
    client = beaker_client(ctx)
    try:
        controllers = await client.lab_controllers()
        return format_lab_controllers(controllers)
    except BeakerError as exc:
        tool_error(str(exc))
    except Exception as exc:
        logger.error("Failed to fetch lab controllers: %s", exc)
        tool_error(f"Failed to fetch lab controllers: {exc}")
