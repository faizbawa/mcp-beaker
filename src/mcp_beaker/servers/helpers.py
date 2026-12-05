"""Shared helpers for Beaker MCP tool modules.

Holds the shared tool-annotation presets, the tasks-extension availability
probe, the dual-era ask-first confirmation guard, and the single error helper
used by every tool, so tool modules stop copy-pasting ``_error()`` stubs.
"""

from __future__ import annotations

import importlib.util
from typing import Any, NoReturn

from fastmcp.exceptions import ToolError
from mcp_types import ElicitRequest, ElicitRequestFormParams, InputRequiredResult, ToolAnnotations
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

# True when the optional `mcp-beaker[tasks]` extra is installed. Tools may
# only be marked task=True when this is True -- FastMCP refuses to start a
# server that has task-enabled tools without the tasks extension registered.
TASKS_AVAILABLE = importlib.util.find_spec("fastmcp_tasks") is not None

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


def tool_error(msg: str) -> NoReturn:
    """Raise the shared ToolError every tool uses to report failures.

    Tools previously returned ``"Error: ..."`` strings, so MCP clients saw a
    successful result instead of ``isError=true``. Centralizing on ToolError
    fixes that; the message must never contain a raw traceback.
    """
    raise ToolError(msg)


# --- Ask-first confirmation (MRTR, SEP-2322) --------------------------------

_CONFIRM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ok": {
            "type": "boolean",
            "description": "Proceed with this operation?",
        }
    },
    "required": ["ok"],
}


def _is_modern_protocol(ctx: Any) -> bool:
    """True when the negotiated protocol era uses Multi Round-Trip Requests
    (2026-07-28+) instead of server-initiated elicitation."""
    version = getattr(getattr(ctx, "request_context", None), "protocol_version", None)
    return version in MODERN_PROTOCOL_VERSIONS


def _wants_guard_pattern(ctx: Any) -> bool:
    """True when a confirmation must use the end-and-reenter guard pattern.

    Two cases: a 2026-07-28 (MRTR) client, and a background-task worker --
    imperative ``ctx.elicit()`` raises ``ToolError`` inside a Docket worker
    (see FastMCP's ``Context.elicit``), so a task-enabled tool must gather input by
    returning an ``InputRequiredResult`` even on a legacy-protocol client.
    The tasks extension's input loop captures that return, parks the task in
    ``input_required``, and re-runs the tool with the answer injected onto
    ``ctx.input_responses`` once the client answers via ``tasks/update``.
    """
    if bool(getattr(ctx, "is_background_task", False)):
        return True
    return _is_modern_protocol(ctx)


async def ask_confirmation(
    ctx: Any,
    message: str,
    *,
    key: str = "confirm",
    request_state: str | None = None,
    ignore_responses: bool = False,
) -> InputRequiredResult | bool:
    """Dual-era, dual-mode ask-first confirmation guard. Fails closed.

    Guard pattern (MRTR clients and background tasks): on the first round
    returns an ``InputRequiredResult`` that the calling tool MUST return to
    the client unchanged, optionally carrying ``request_state`` (opaque state
    the client echoes back on the retry, readable via ``ctx.request_state``);
    the client re-invokes the tool with the answer in ``ctx.input_responses``
    -- synchronously on modern clients, or via ``tasks/update`` re-entering
    the task on clients that support the tasks extension -- and this guard
    then validates the answer. Legacy synchronous clients get an imperative
    ``ctx.elicit()`` round-trip inline instead.

    Returns ``InputRequiredResult`` when the question must be sent, ``True``
    when the user answered affirmatively, ``False`` when the user declined,
    cancelled, or answered nothing for our channel (fail closed).

    ``ignore_responses`` (guard mode only) skips reading the channel's
    answers and issues a fresh question. A caller that already consumed the
    affirmative in this invocation must pass it for every later ask, so one
    answer cannot authorize several side effects -- each round needs its own
    confirmed affirmative. The answer is only trustworthy when the caller
    has validated the echoed ``request_state`` belongs to this question; the
    guard itself cannot check that (it is stateless), so a caller passing
    ``request_state`` must treat an answer without valid state as NOT
    granted and fail closed.
    """
    if _wants_guard_pattern(ctx):
        responses = None if ignore_responses else getattr(ctx, "input_responses", None)
        if not isinstance(responses, dict) or not responses:
            return InputRequiredResult(
                result_type="input_required",
                input_requests={
                    key: ElicitRequest(
                        params=ElicitRequestFormParams(
                            message=message,
                            requested_schema=_CONFIRM_SCHEMA,
                        ),
                    )
                },
                request_state=request_state,
            )
        answer = responses.get(key)
        return (
            answer is not None
            and getattr(answer, "action", None) == "accept"
            and bool((getattr(answer, "content", None) or {}).get("ok"))
        )

    # Legacy synchronous protocol: imperative elicitation round-trip.
    result = await ctx.elicit(message, response_type=bool)
    return getattr(result, "action", None) == "accept" and bool(getattr(result, "data", False))
