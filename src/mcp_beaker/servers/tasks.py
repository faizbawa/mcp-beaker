"""Task-related Beaker tools (1 read)."""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastmcp import Context
from pydantic import Field

from mcp_beaker.exceptions import BeakerError
from mcp_beaker.servers import beaker_client, mcp
from mcp_beaker.servers.helpers import READ_ONLY, tool_error
from mcp_beaker.utils.formatting import format_tasks

logger = logging.getLogger("mcp-beaker")

# Hard cap on results returned by search_tasks so a broad filter cannot pull
# the entire Beaker task library into one tool response.
MAX_TASK_RESULTS = 500


@mcp.tool(
    tags={"beaker", "read", "tasks"},
    title="Search Tasks",
    annotations=READ_ONLY,
)
async def search_tasks(
    ctx: Context,
    osmajor: Annotated[
        str,
        Field(description="OS family, e.g. 'RedHatEnterpriseLinux10'. Limits to compatible tasks."),
    ] = "",
    distro_name: Annotated[str, Field(description="Distro name. Limits to compatible tasks.")] = "",
    packages: Annotated[
        str,
        Field(description="Comma-separated package names. Find tasks with matching Run-For."),
    ] = "",
    types: Annotated[
        str,
        Field(description="Comma-separated task types to include."),
    ] = "",
    limit: Annotated[
        int,
        Field(description="Maximum number of tasks to return (1-500). Default: 50."),
    ] = 50,
) -> str:
    """Search the Beaker task library for available test tasks.

    Find tasks compatible with a given OS, distro, or package list.
    Returns task names and their excluded architectures.
    """
    client = beaker_client(ctx)
    filters: dict[str, Any] = {}
    if osmajor:
        filters["osmajor"] = osmajor
    if distro_name:
        filters["distro_name"] = distro_name
    if packages:
        filters["packages"] = [p.strip() for p in packages.split(",") if p.strip()]
    if types:
        filters["types"] = [t.strip() for t in types.split(",") if t.strip()]

    if not filters:
        tool_error("At least one filter is required (osmajor, distro_name, packages, or types).")

    # NOTE: Beaker's tasks.filter XML-RPC method has no server-side limit
    # parameter (an unknown 'limit' filter key is silently ignored), so the
    # limit is applied client-side after fetching. Verified live: without
    # this, a broad osmajor query returns the entire task library.
    clamped = min(max(limit, 1), MAX_TASK_RESULTS)

    try:
        tasks_raw = await client.tasks_filter(filters)
        if len(tasks_raw) > clamped:
            logger.info(
                "search_tasks: %d matches, returning first %d (narrow the filters for more)",
                len(tasks_raw),
                clamped,
            )
            tasks_raw = tasks_raw[:clamped]
        return format_tasks(tasks_raw)
    except BeakerError as exc:
        tool_error(str(exc))
    except Exception as exc:
        logger.error("Failed to search tasks: %s", exc)
        tool_error(f"Failed to search tasks: {exc}")
