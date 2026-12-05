"""Shared helpers for Beaker MCP tool modules.

Holds the shared tool-annotation presets and the single error helper used
by every tool, so tool modules stop copy-pasting ``_error()`` stubs.
"""

from __future__ import annotations

from typing import NoReturn

from fastmcp.exceptions import ToolError
from mcp_types import ToolAnnotations

# Shared tool annotation presets. The MCP spec defaults destructiveHint=true
# when absent, so every tool must set all four hints explicitly -- reuse one
# of these instead of spelling ToolAnnotations(...) out per tool.
READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)
MUTATING = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=False,
)
DESTRUCTIVE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=True,
    idempotent_hint=False,
    open_world_hint=False,
)
OPEN_WORLD = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=True,
)
IDEMPOTENT = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)


def tool_error(msg: str) -> NoReturn:
    """Raise the shared ToolError every tool uses to report failures.

    Tools previously returned ``"Error: ..."`` strings, so MCP clients saw a
    successful result instead of ``isError=true``. Centralizing on ToolError
    fixes that; the message must never contain a raw traceback.
    """
    raise ToolError(msg)
