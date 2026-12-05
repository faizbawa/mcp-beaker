"""Tests for the modern MCP feature set: tasks extension wiring, MRTR
ask-first confirmations, and the watch_job retry guard."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from mcp_types import ElicitResult, InputRequiredResult

from mcp_beaker.servers import mcp
from mcp_beaker.servers.helpers import TASKS_AVAILABLE, _wants_guard_pattern, ask_confirmation
from mcp_beaker.servers.jobs import _RETRY_KEY, watch_job

MODERN = "2026-07-28"
LEGACY = "2025-06-18"

FAILED_JOB = {
    "id": 100,
    "status": "Aborted",
    "result": "Fail",
    "whiteboard": "Test",
    "is_finished": True,
    "submitted_time": "2026-03-12",
    "owner": {"user_name": "testuser"},
    "recipesets": [],
}

SUCCESS_JOB = {
    "id": 200,
    "status": "Completed",
    "result": "Pass",
    "whiteboard": "Test",
    "is_finished": True,
    "submitted_time": "2026-03-12",
    "owner": {"user_name": "testuser"},
    "recipesets": [],
}

FIX_ANALYSIS = "Failure analysis: no candidate systems matched hostRequires"
FIXED_XML = "<job><fixed/></job>"


def modern_ctx(responses=None, request_state=None, base=None):
    ctx = base if base is not None else MagicMock()
    ctx.request_context.protocol_version = MODERN
    ctx.is_background_task = False
    ctx.input_responses = responses
    ctx.request_state = request_state
    return ctx


def legacy_ctx(elicit_result=None, base=None):
    ctx = base if base is not None else MagicMock()
    ctx.request_context.protocol_version = LEGACY
    ctx.is_background_task = False
    ctx.input_responses = None
    ctx.elicit = AsyncMock(return_value=elicit_result)
    return ctx


def accepted(**content):
    return ElicitResult(action="accept", content=content or {"ok": True})


def declined():
    return ElicitResult(action="decline")


def _auto_fix():
    return patch(
        "mcp_beaker.servers.jobs.attempt_auto_fix",
        new_callable=AsyncMock,
        return_value=(FIX_ANALYSIS, FIXED_XML),
    )


class TestServerWiring:
    async def test_server_lifespan_starts(self, monkeypatch):
        """The server must actually start. Catches wiring that only fails at
        lifespan validation -- e.g. task-enabled tools without the tasks
        extension registered (FastMCP refuses to start such a server)."""
        monkeypatch.setenv("BEAKER_URL", "https://beaker.test.example.com")
        async with mcp._lifespan_manager():
            pass

    async def test_watch_job_task_mode_matches_availability(self):
        """watch_job may only be task-enabled when the tasks extension can be
        registered (see TASKS_AVAILABLE in helpers) -- a task-enabled tool
        without the extension prevents the server from starting."""
        tool = await mcp._get_tool("watch_job")
        assert tool.task_config.supports_tasks() == TASKS_AVAILABLE

    async def test_reserve_system_task_mode_matches_availability(self):
        tool = await mcp._get_tool("reserve_system")
        assert tool.task_config.supports_tasks() == TASKS_AVAILABLE

    async def test_tasks_extension_registered_iff_available(self):
        ids = set(mcp._extensions)
        assert ("io.modelcontextprotocol/tasks" in ids) == TASKS_AVAILABLE


class TestGuardPatternSelection:
    def test_modern_protocol_uses_guard(self):
        assert _wants_guard_pattern(modern_ctx()) is True

    def test_legacy_protocol_uses_elicit(self):
        assert _wants_guard_pattern(legacy_ctx()) is False

    def test_background_task_forces_guard_even_on_legacy_protocol(self):
        """Imperative ctx.elicit() raises inside a Docket worker, so a
        task-enabled tool must use the guard pattern there regardless of the
        protocol era its submitting client negotiated."""
        ctx = legacy_ctx()
        ctx.is_background_task = True
        assert _wants_guard_pattern(ctx) is True

    def test_no_request_context_is_legacy(self):
        assert _wants_guard_pattern(MagicMock(spec=[])) is False


class TestAskConfirmation:
    async def test_modern_first_round_returns_question(self):
        guard = await ask_confirmation(modern_ctx(responses=None), "Resubmit J:100?")
        assert isinstance(guard, InputRequiredResult)
        assert guard.result_type == "input_required"
        request = guard.input_requests["confirm"]
        assert request.params.message == "Resubmit J:100?"
        assert request.params.requested_schema["properties"]["ok"]["type"] == "boolean"

    async def test_modern_request_state_carried(self):
        guard = await ask_confirmation(
            modern_ctx(responses=None), "Resubmit?", request_state='{"k": 1}'
        )
        assert isinstance(guard, InputRequiredResult)
        assert guard.request_state == '{"k": 1}'

    async def test_modern_accepted_proceeds(self):
        ctx = modern_ctx(responses={"confirm": accepted()})
        assert await ask_confirmation(ctx, "Resubmit?") is True

    async def test_modern_declined_fails_closed(self):
        ctx = modern_ctx(responses={"confirm": declined()})
        assert await ask_confirmation(ctx, "Resubmit?") is False

    async def test_modern_accepted_but_false_fails_closed(self):
        ctx = modern_ctx(responses={"confirm": accepted(ok=False)})
        assert await ask_confirmation(ctx, "Resubmit?") is False

    async def test_modern_empty_responses_reasks(self):
        """An unanswered guard channel re-asks rather than failing -- the
        client may simply have retried without responses."""
        guard = await ask_confirmation(modern_ctx(responses={}), "Resubmit?")
        assert isinstance(guard, InputRequiredResult)

    async def test_modern_partial_answer_missing_key_fails_closed(self):
        """The client answered the guard channel but not OUR question."""
        ctx = modern_ctx(responses={"unrelated": accepted()})
        assert await ask_confirmation(ctx, "Resubmit?") is False

    async def test_modern_ignore_responses_asks_fresh(self):
        """ignore_responses skips the channel's answer and issues a fresh
        question, so one affirmative cannot authorize several asks."""
        ctx = modern_ctx(responses={"confirm": accepted()})
        guard = await ask_confirmation(ctx, "Resubmit?", ignore_responses=True)
        assert isinstance(guard, InputRequiredResult)

    async def test_background_task_uses_guard_not_elicit(self):
        ctx = legacy_ctx()
        ctx.is_background_task = True
        ctx.input_responses = None
        guard = await ask_confirmation(ctx, "Resubmit?")
        assert isinstance(guard, InputRequiredResult)
        ctx.elicit.assert_not_awaited()

    async def test_legacy_accepted_proceeds(self):
        ok = SimpleNamespace(action="accept", data=True)
        assert await ask_confirmation(legacy_ctx(elicit_result=ok), "Resubmit?") is True

    async def test_legacy_declined_fails_closed(self):
        no = SimpleNamespace(action="decline", data=None)
        assert await ask_confirmation(legacy_ctx(elicit_result=no), "Resubmit?") is False


class TestWatchJobRetryConfirmation:
    """MRTR guard matrix for the auto-retry confirmation (synchronous path).

    First round: the tool returns an InputRequiredResult carrying the job id,
    the failure, and the watch state; nothing is resubmitted. The client then
    re-invokes the tool with the answer in ctx.input_responses and the echoed
    request_state: accepted -> resubmit and keep watching; declined -> end the
    watch with a clear report and no resubmission. Everything else -- an
    answer whose state did not validate, an answer to another question, an
    error raised by the confirmation machinery -- also ends the watch with
    the report and nothing resubmitted (fail closed), and each retry cycle
    needs its own affirmative.
    """

    async def test_unanswered_returns_question_without_resubmitting(self, ctx, mock_client):
        mock_client.rest_get_json = AsyncMock(return_value=FAILED_JOB)
        with _auto_fix():
            result = await watch_job(
                modern_ctx(base=ctx), job_id="100", poll_interval=0, auto_retry=True
            )

        assert isinstance(result, InputRequiredResult)
        request = result.input_requests[_RETRY_KEY]
        assert "J:100" in request.params.message
        assert FIX_ANALYSIS in request.params.message
        assert "Resubmit" in request.params.message
        assert request.params.requested_schema["properties"]["ok"]["type"] == "boolean"
        # The failed job was NOT resubmitted while the question is pending.
        mock_client.jobs_upload.assert_not_awaited()
        # The watch state travels for the resume leg.
        state = json.loads(result.request_state)
        assert state["current_id"] == "100"
        assert state["retries_used"] == 0
        assert state["corrected_xml"] == FIXED_XML
        assert any(FIX_ANALYSIS in part for part in state["report"])

    async def test_accepted_resumes_and_resubmits(self, ctx, mock_client):
        mock_client.rest_get_json = AsyncMock(side_effect=[FAILED_JOB, SUCCESS_JOB])
        with _auto_fix():
            guard = await watch_job(
                modern_ctx(base=ctx), job_id="100", poll_interval=0, auto_retry=True
            )
        assert isinstance(guard, InputRequiredResult)
        mock_client.jobs_upload.assert_not_awaited()

        # Client answers; the tool is re-invoked with responses + echoed state.
        resumed = modern_ctx(
            base=ctx,
            responses={_RETRY_KEY: accepted()},
            request_state=guard.request_state,
        )
        mock_client.rest_get_json = AsyncMock(return_value=SUCCESS_JOB)
        result = await watch_job(resumed, job_id="100", poll_interval=0, auto_retry=True)

        mock_client.jobs_upload.assert_awaited_once()
        assert mock_client.jobs_upload.await_args[0][0] == FIXED_XML
        assert isinstance(result, str)
        assert "J:200" in result
        assert "successfully" in result.lower()

    async def test_declined_ends_watch_without_resubmitting(self, ctx, mock_client):
        mock_client.rest_get_json = AsyncMock(return_value=FAILED_JOB)
        with _auto_fix():
            guard = await watch_job(
                modern_ctx(base=ctx), job_id="100", poll_interval=0, auto_retry=True
            )
        assert isinstance(guard, InputRequiredResult)

        resumed = modern_ctx(
            base=ctx,
            responses={_RETRY_KEY: declined()},
            request_state=guard.request_state,
        )
        result = await watch_job(resumed, job_id="100", poll_interval=0, auto_retry=True)

        mock_client.jobs_upload.assert_not_awaited()
        assert isinstance(result, str)
        assert "declined" in result.lower()
        assert "NOT submitted" in result
        # The failure analysis is still in the final report.
        assert FIX_ANALYSIS in result

    async def test_accepted_without_state_fails_closed(self, ctx, mock_client):
        """Regression (live incident, J:1200580179): an affirmative that
        arrives without the request_state it answers is what a FAILED
        confirmation round-trip looks like -- the SDK's requestState boundary
        has rejected the client's echo ("Invalid or expired requestState")
        and the retry re-sent the stale answer alone. Such an answer must
        end the watch with the report, never resubmit."""
        mock_client.rest_get_json = AsyncMock(side_effect=[FAILED_JOB, SUCCESS_JOB])
        with _auto_fix():
            resumed = modern_ctx(base=ctx, responses={_RETRY_KEY: accepted()}, request_state=None)
            result = await watch_job(resumed, job_id="100", poll_interval=0, auto_retry=True)

        mock_client.jobs_upload.assert_not_awaited()
        assert isinstance(result, str)
        assert "could not be validated" in result
        assert "NOT submitted" in result
        # The watch still ran and the analysis is in the final report.
        assert FIX_ANALYSIS in result

    async def test_confirmation_raising_ends_watch_without_resubmitting(self, ctx, mock_client):
        """Any exception from the confirmation machinery (guard or elicit)
        must end the watch with the report -- not propagate, not resubmit."""
        mock_client.rest_get_json = AsyncMock(return_value=FAILED_JOB)
        with (
            _auto_fix(),
            patch(
                "mcp_beaker.servers.jobs.ask_confirmation",
                new_callable=AsyncMock,
                side_effect=RuntimeError("guard channel exploded"),
            ),
        ):
            result = await watch_job(
                modern_ctx(base=ctx), job_id="100", poll_interval=0, auto_retry=True
            )

        mock_client.jobs_upload.assert_not_awaited()
        assert isinstance(result, str)
        assert "could not be completed" in result
        assert "NOT submitted" in result
        assert FIX_ANALYSIS in result

    async def test_legacy_elicit_error_ends_watch_without_resubmitting(self, ctx, mock_client):
        """The legacy inline elicitation round-trip raising (e.g. ToolError on
        a client without elicitation support) also fails closed."""
        mock_client.rest_get_json = AsyncMock(return_value=FAILED_JOB)
        client_ctx = legacy_ctx(base=ctx)
        client_ctx.elicit = AsyncMock(side_effect=RuntimeError("no back-channel"))
        with _auto_fix():
            result = await watch_job(client_ctx, job_id="100", poll_interval=0, auto_retry=True)

        mock_client.jobs_upload.assert_not_awaited()
        assert isinstance(result, str)
        assert "could not be completed" in result
        assert "NOT submitted" in result

    async def test_second_retry_cycle_asks_again(self, ctx, mock_client):
        """One affirmative authorizes exactly one resubmission: after a
        confirmed retry fails correctably again, the tool must return a NEW
        question (carrying fresh state) instead of re-reading the consumed
        answer and resubmitting a second time unasked."""
        failed_again = {**FAILED_JOB, "id": 200}
        mock_client.rest_get_json = AsyncMock(side_effect=[FAILED_JOB, failed_again])
        with _auto_fix():
            guard = await watch_job(
                modern_ctx(base=ctx), job_id="100", poll_interval=0, auto_retry=True
            )
        assert isinstance(guard, InputRequiredResult)

        resumed = modern_ctx(
            base=ctx,
            responses={_RETRY_KEY: accepted()},
            request_state=guard.request_state,
        )
        mock_client.jobs_upload = AsyncMock(return_value="J:200")
        with _auto_fix():
            result = await watch_job(resumed, job_id="100", poll_interval=0, auto_retry=True)

        # First retry was confirmed and submitted...
        mock_client.jobs_upload.assert_awaited_once()
        # ...and the second correction ended in a fresh question, not a
        # second unconfirmed submission.
        assert isinstance(result, InputRequiredResult)
        state = json.loads(result.request_state)
        assert state["current_id"] == "200"
        assert state["retries_used"] == 1

    async def test_legacy_client_accept_resubmits_inline(self, ctx, mock_client):
        """Legacy synchronous client: one imperative elicit round-trip, no
        InputRequiredResult leg."""
        mock_client.rest_get_json = AsyncMock(side_effect=[FAILED_JOB, SUCCESS_JOB])
        client_ctx = legacy_ctx(base=ctx, elicit_result=SimpleNamespace(action="accept", data=True))
        with _auto_fix():
            result = await watch_job(client_ctx, job_id="100", poll_interval=0, auto_retry=True)

        mock_client.jobs_upload.assert_awaited_once()
        assert isinstance(result, str)
        assert "successfully" in result.lower()

    async def test_legacy_client_decline_ends_watch(self, ctx, mock_client):
        mock_client.rest_get_json = AsyncMock(return_value=FAILED_JOB)
        client_ctx = legacy_ctx(
            base=ctx, elicit_result=SimpleNamespace(action="decline", data=None)
        )
        with _auto_fix():
            result = await watch_job(client_ctx, job_id="100", poll_interval=0, auto_retry=True)

        mock_client.jobs_upload.assert_not_awaited()
        assert isinstance(result, str)
        assert "declined" in result.lower()


class TestAutoRetryOptIn:
    """Resubmission requires an explicit auto_retry=True argument. The
    default must end the watch with the suggested fix and NOTHING
    submitted -- even when a client would auto-accept a confirmation
    prompt (verified live against an auto-accepting client)."""

    async def test_default_ends_watch_without_resubmitting(self, ctx, mock_client):
        mock_client.rest_get_json = AsyncMock(return_value=FAILED_JOB)
        with _auto_fix():
            result = await watch_job(ctx, job_id="100", poll_interval=0)

        assert "auto_retry=True" in result
        assert "Nothing was submitted" in result
        mock_client.jobs_upload.assert_not_awaited()
