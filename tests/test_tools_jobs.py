"""Tests for job tools (5 read + 5 write)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastmcp.exceptions import ToolError

from mcp_beaker.config import BeakerConfig
from mcp_beaker.exceptions import BeakerError, BeakerNotFoundError
from mcp_beaker.servers.jobs import (
    cancel_job,
    clone_job,
    extend_watchdog,
    get_job_logs,
    get_job_results_xml,
    get_job_status,
    list_jobs,
    set_job_response,
    submit_job,
    watch_job,
)

# ---------------------------------------------------------------------------
# list_jobs
# ---------------------------------------------------------------------------


class TestListJobs:
    async def test_success_with_details(self, ctx, mock_client):
        result = await list_jobs(ctx, owner="testuser")
        assert "testuser" in result
        mock_client.jobs_filter.assert_awaited_once()
        mock_client.rest_get_json.assert_awaited()

    async def test_success_without_details(self, ctx, mock_client):
        result = await list_jobs(ctx, owner="testuser", fetch_details=False)
        assert "J:100" in result
        mock_client.rest_get_json.assert_not_awaited()

    async def test_no_jobs(self, ctx, mock_client):
        mock_client.jobs_filter = AsyncMock(return_value=[])
        result = await list_jobs(ctx, owner="nobody")
        assert "No jobs found" in result

    async def test_no_owner(self, ctx, mock_client):
        no_owner_cfg = BeakerConfig(
            url="https://beaker.test.example.com",
            auth_method="password",
            username="testuser",
            password="testpass",
            owner="",
            ssl_verify=False,
        )
        mock_client.config = no_owner_cfg
        with pytest.raises(ToolError, match="Could not determine username"):
            await list_jobs(ctx)

    async def test_filter_params(self, ctx, mock_client):
        await list_jobs(
            ctx,
            owner="testuser",
            limit=10,
            finished="true",
            min_id=100,
            max_id=200,
            whiteboard="smoke",
        )
        call_args = mock_client.jobs_filter.call_args[0][0]
        assert call_args["owner"] == "testuser"
        assert call_args["limit"] == 10
        assert call_args["is_finished"] is True
        assert call_args["minid"] == 100
        assert call_args["maxid"] == 200
        assert call_args["whiteboard"] == "smoke"

    async def test_finished_false(self, ctx, mock_client):
        await list_jobs(ctx, owner="testuser", finished="false")
        call_args = mock_client.jobs_filter.call_args[0][0]
        assert call_args["is_finished"] is False

    async def test_fallback_to_job_ids_on_rest_failure(self, ctx, mock_client):
        """If all REST detail fetches fail, should fall back to job ID list."""
        mock_client.rest_get_json = AsyncMock(side_effect=RuntimeError("boom"))
        result = await list_jobs(ctx, owner="testuser")
        assert "J:100" in result

    async def test_jobs_filter_error(self, ctx, mock_client):
        mock_client.jobs_filter = AsyncMock(side_effect=BeakerError("fail"))
        with pytest.raises(ToolError):
            await list_jobs(ctx, owner="testuser")


# ---------------------------------------------------------------------------
# get_job_status
# ---------------------------------------------------------------------------


class TestGetJobStatus:
    async def test_success(self, ctx, mock_client):
        result = await get_job_status(ctx, job_id="J:100")
        assert "J:100" in result

    async def test_numeric_id(self, ctx, mock_client):
        result = await get_job_status(ctx, job_id="100")
        assert "100" in result

    async def test_invalid_id(self, ctx):
        with pytest.raises(ToolError, match="Invalid job ID"):
            await get_job_status(ctx, job_id="abc")

    async def test_empty_id(self, ctx):
        with pytest.raises(ToolError, match="required"):
            await get_job_status(ctx, job_id="")

    async def test_not_found(self, ctx, mock_client):
        mock_client.rest_get_json = AsyncMock(side_effect=BeakerNotFoundError("nope"))
        with pytest.raises(ToolError, match="not found"):
            await get_job_status(ctx, job_id="J:999")

    async def test_generic_error(self, ctx, mock_client):
        mock_client.rest_get_json = AsyncMock(side_effect=RuntimeError("crash"))
        with pytest.raises(ToolError):
            await get_job_status(ctx, job_id="J:100")


# ---------------------------------------------------------------------------
# get_job_results_xml
# ---------------------------------------------------------------------------


class TestGetJobResultsXml:
    async def test_success(self, ctx, mock_client):
        result = await get_job_results_xml(ctx, task_id="J:100")
        assert "cloned" in result
        mock_client.taskactions_to_xml.assert_awaited_with("J:100", clone=False)

    async def test_clone(self, ctx, mock_client):
        await get_job_results_xml(ctx, task_id="J:100", clone=True)
        mock_client.taskactions_to_xml.assert_awaited_with("J:100", clone=True)

    async def test_with_prefix(self, ctx, mock_client):
        await get_job_results_xml(ctx, task_id="RS:4321")
        mock_client.taskactions_to_xml.assert_awaited_with("RS:4321", clone=False)

    async def test_numeric_defaults_to_t_prefix(self, ctx, mock_client):
        await get_job_results_xml(ctx, task_id="99999")
        mock_client.taskactions_to_xml.assert_awaited_with("T:99999", clone=False)

    async def test_invalid_id(self, ctx):
        with pytest.raises(ToolError, match="Invalid task ID"):
            await get_job_results_xml(ctx, task_id="bogus")

    async def test_error(self, ctx, mock_client):
        mock_client.taskactions_to_xml = AsyncMock(side_effect=BeakerError("fail"))
        with pytest.raises(ToolError):
            await get_job_results_xml(ctx, task_id="J:1")


# ---------------------------------------------------------------------------
# get_job_logs
# ---------------------------------------------------------------------------


class TestGetJobLogs:
    async def test_success(self, ctx, mock_client):
        result = await get_job_logs(ctx, task_id="J:100")
        assert "console.log" in result
        mock_client.taskactions_files.assert_awaited_with("J:100")

    async def test_empty_logs(self, ctx, mock_client):
        mock_client.taskactions_files = AsyncMock(return_value=[])
        result = await get_job_logs(ctx, task_id="J:100")
        assert "No log files" in result

    async def test_invalid_id(self, ctx):
        with pytest.raises(ToolError, match="Invalid task ID"):
            await get_job_logs(ctx, task_id="xyz")

    async def test_error(self, ctx, mock_client):
        mock_client.taskactions_files = AsyncMock(side_effect=RuntimeError("boom"))
        with pytest.raises(ToolError):
            await get_job_logs(ctx, task_id="J:1")


# ---------------------------------------------------------------------------
# submit_job
# ---------------------------------------------------------------------------


class TestSubmitJob:
    async def test_empty_xml(self, ctx):
        with pytest.raises(ToolError, match="job_xml is required"):
            await submit_job(ctx, job_xml="")

    async def test_whitespace_xml(self, ctx):
        with pytest.raises(ToolError, match="job_xml is required"):
            await submit_job(ctx, job_xml="   ")

    async def test_structural_errors(self, ctx):
        with pytest.raises(ToolError, match="structural errors"):
            await submit_job(ctx, job_xml="<job></job>")

    async def test_xmlrpc_submit(self, ctx, mock_client):
        """password auth → _use_bkr=False → XML-RPC path (default fixture config)."""
        from tests.conftest import SAMPLE_JOB_XML
        result = await submit_job(ctx, job_xml=SAMPLE_JOB_XML, force=True)
        assert "submitted" in result.lower() or "J:" in result

    @patch("mcp_beaker.utils.bkr_cli.bkr_job_submit", new_callable=AsyncMock)
    @patch("mcp_beaker.utils.bkr_cli.is_bkr_available", return_value=True)
    async def test_bkr_submit(self, _mock_avail, mock_submit, ctx, mock_client):
        mock_client.config = BeakerConfig(
            url="https://beaker.test.example.com",
            auth_method="kerberos",
            kerberos_backend="bkr",
            ssl_verify=False,
        )
        mock_submit.return_value = "J:300"
        from tests.conftest import SAMPLE_JOB_XML
        result = await submit_job(ctx, job_xml=SAMPLE_JOB_XML, force=True)
        assert "J:300" in result
        mock_submit.assert_awaited_once()

    async def test_missing_fields_no_force(self, ctx, mock_client):
        xml = """\
<job>
  <whiteboard>Minimal</whiteboard>
  <recipeSet>
    <recipe>
      <distroRequires>
        <distro_family op="=" value="RedHatEnterpriseLinux10"/>
        <distro_arch op="=" value="x86_64"/>
      </distroRequires>
      <hostRequires/>
      <task name="/distribution/reservesys" role="STANDALONE"/>
    </recipe>
  </recipeSet>
</job>"""
        result = await submit_job(ctx, job_xml=xml)
        has_autofill = "auto-filled" in result.lower()
        has_missing = "need your input" in result.lower()
        assert has_autofill or has_missing or "Error" in result


# ---------------------------------------------------------------------------
# clone_job
# ---------------------------------------------------------------------------


class TestCloneJob:
    async def test_success(self, ctx, mock_client):
        """password auth → _use_bkr=False → XML-RPC path."""
        result = await clone_job(ctx, job_id="J:100")
        mock_client.taskactions_to_xml.assert_awaited_with("J:100", clone=True)
        assert "submitted" in result.lower() or "J:" in result

    async def test_invalid_id(self, ctx):
        with pytest.raises(ToolError, match="Invalid job ID"):
            await clone_job(ctx, job_id="abc")

    async def test_xml_fetch_error(self, ctx, mock_client):
        mock_client.taskactions_to_xml = AsyncMock(side_effect=BeakerError("gone"))
        with pytest.raises(ToolError):
            await clone_job(ctx, job_id="J:100")


# ---------------------------------------------------------------------------
# cancel_job
# ---------------------------------------------------------------------------


class TestCancelJob:
    async def test_success(self, ctx, mock_client):
        result = await cancel_job(ctx, task_id="J:100")
        assert "cancelled" in result.lower()
        mock_client.taskactions_stop.assert_awaited_with("J:100", "Cancelled via MCP")

    async def test_custom_reason(self, ctx, mock_client):
        result = await cancel_job(ctx, task_id="RS:4321", reason="No longer needed")
        assert "No longer needed" in result
        mock_client.taskactions_stop.assert_awaited_with("RS:4321", "No longer needed")

    async def test_invalid_id(self, ctx):
        with pytest.raises(ToolError, match="Invalid task ID"):
            await cancel_job(ctx, task_id="bogus")

    async def test_error(self, ctx, mock_client):
        mock_client.taskactions_stop = AsyncMock(side_effect=BeakerError("denied"))
        with pytest.raises(ToolError):
            await cancel_job(ctx, task_id="J:1")


# ---------------------------------------------------------------------------
# extend_watchdog
# ---------------------------------------------------------------------------


class TestExtendWatchdog:
    async def test_success(self, ctx, mock_client):
        result = await extend_watchdog(ctx, task_id=99999, seconds=3600)
        assert "extended" in result.lower()
        assert "99999" in result
        assert "1.0 hours" in result
        mock_client.recipes_tasks_extend.assert_awaited_with(99999, 3600)

    async def test_zero_seconds(self, ctx):
        with pytest.raises(ToolError, match="positive"):
            await extend_watchdog(ctx, task_id=1, seconds=0)

    async def test_negative_seconds(self, ctx):
        with pytest.raises(ToolError, match="positive"):
            await extend_watchdog(ctx, task_id=1, seconds=-10)

    async def test_error(self, ctx, mock_client):
        mock_client.recipes_tasks_extend = AsyncMock(side_effect=BeakerError("nope"))
        with pytest.raises(ToolError):
            await extend_watchdog(ctx, task_id=1, seconds=100)

    async def test_no_task_or_job(self, ctx):
        with pytest.raises(ToolError, match="task_id"):
            await extend_watchdog(ctx, seconds=3600)

    async def test_via_job_id(self, ctx, mock_client):
        mock_client.rest_get_json = AsyncMock(return_value={
            "id": "12345", "status": "Running", "result": "New",
            "is_finished": False,
            "recipesets": [{"id": "1", "status": "Running", "result": "New", "recipes": [
                {"id": "1", "status": "Running", "result": "New", "tasks": [
                    {"id": "88888", "name": "/distribution/reservesys",
                     "status": "Running", "result": "New"},
                ], "logs": []},
            ]}],
        })
        result = await extend_watchdog(ctx, seconds=7200, job_id="J:12345")
        assert "extended" in result.lower()
        assert "88888" in result
        mock_client.recipes_tasks_extend.assert_awaited_with(88888, 7200)

    async def test_via_job_id_no_running_task(self, ctx, mock_client):
        mock_client.rest_get_json = AsyncMock(return_value={
            "id": "12345", "status": "Completed", "result": "Pass",
            "is_finished": True,
            "recipesets": [{"id": "1", "status": "Completed", "result": "Pass", "recipes": [
                {"id": "1", "status": "Completed", "result": "Pass", "tasks": [
                    {"id": "88888", "name": "/distribution/check-install",
                     "status": "Completed", "result": "Pass"},
                ], "logs": []},
            ]}],
        })
        with pytest.raises(ToolError, match="No running"):
            await extend_watchdog(ctx, seconds=3600, job_id="J:12345")


# ---------------------------------------------------------------------------
# set_job_response
# ---------------------------------------------------------------------------


class TestSetJobResponse:
    async def test_ack(self, ctx, mock_client):
        result = await set_job_response(ctx, task_id="RS:4321", response="ack")
        assert "ack" in result
        mock_client.jobs_set_response.assert_awaited_with("RS:4321", "ack")

    async def test_nak(self, ctx, mock_client):
        result = await set_job_response(ctx, task_id="J:100", response="nak")
        assert "nak" in result

    async def test_invalid_response(self, ctx):
        with pytest.raises(ToolError, match="Invalid response"):
            await set_job_response(ctx, task_id="J:100", response="maybe")

    async def test_invalid_id(self, ctx):
        with pytest.raises(ToolError, match="Invalid task ID"):
            await set_job_response(ctx, task_id="xyz", response="ack")

    async def test_error(self, ctx, mock_client):
        mock_client.jobs_set_response = AsyncMock(side_effect=BeakerError("denied"))
        with pytest.raises(ToolError):
            await set_job_response(ctx, task_id="J:1", response="ack")


# ---------------------------------------------------------------------------
# watch_job
# ---------------------------------------------------------------------------


class TestWatchJob:
    async def test_completed_pass(self, ctx, mock_client):
        """Already-finished successful job should return diagnosis without retry."""
        mock_client.rest_get_json = AsyncMock(return_value={
            "id": 100, "status": "Completed", "result": "Pass",
            "whiteboard": "Test", "is_finished": True, "submitted_time": "2026-03-12",
            "owner": {"user_name": "testuser"}, "recipesets": [],
        })
        result = await watch_job(ctx, job_id="100", poll_interval=0)
        assert "J:100" in result
        assert "successfully" in result.lower() or "no failure" in result.lower()

    async def test_not_found(self, ctx, mock_client):
        mock_client.rest_get_json = AsyncMock(side_effect=BeakerNotFoundError("gone"))
        result = await watch_job(ctx, job_id="999", poll_interval=0)
        assert "not found" in result.lower()

    async def test_invalid_id(self, ctx):
        with pytest.raises(ToolError, match="Invalid job ID"):
            await watch_job(ctx, job_id="xyz")

    async def test_failed_job_no_auto_fix(self, ctx, mock_client):
        """Failed job with no corrected XML should stop."""
        mock_client.rest_get_json = AsyncMock(return_value={
            "id": 100, "status": "Aborted", "result": "Fail",
            "whiteboard": "Test", "is_finished": True, "submitted_time": "2026-03-12",
            "owner": {"user_name": "testuser"}, "recipesets": [],
        })
        with patch(
            "mcp_beaker.servers.jobs.attempt_auto_fix",
            new_callable=AsyncMock,
            return_value=("Analysis text here", None),
        ):
            result = await watch_job(ctx, job_id="100", poll_interval=0)
        assert "Analysis text here" in result
        assert "No automatic correction" in result

    async def test_max_polls_give_up(self, ctx, mock_client):
        """A job that never finishes must give up at max_polls with a report."""
        mock_client.rest_get_json = AsyncMock(return_value={
            "id": 100, "status": "Running", "result": "New",
            "whiteboard": "Test", "is_finished": False, "submitted_time": "2026-03-12",
            "owner": {"user_name": "testuser"}, "recipesets": [],
        })
        result = await watch_job(ctx, job_id="100", poll_interval=0, max_polls=3)
        assert "did not finish within 3 polls" in result
        assert "watch_job again" in result
        # Exactly max_polls status fetches, then the loop stops.
        assert mock_client.rest_get_json.await_count == 3

    async def test_progress_reported_across_polls(self, ctx, mock_client):
        """A bound Progress dependency must receive set_total/increment per poll."""
        mock_client.rest_get_json = AsyncMock(return_value={
            "id": 100, "status": "Running", "result": "New",
            "whiteboard": "Test", "is_finished": False, "submitted_time": "2026-03-12",
            "owner": {"user_name": "testuser"}, "recipesets": [],
        })
        progress = MagicMock()
        progress._impl = object()  # non-None => "bound", as FastMCP injects
        progress.set_total = AsyncMock()
        progress.set_message = AsyncMock()
        progress.increment = AsyncMock()

        result = await watch_job(
            ctx, job_id="100", poll_interval=0, max_polls=2, progress=progress,
        )

        assert "did not finish within 2 polls" in result
        progress.set_total.assert_awaited_once_with(2)
        assert progress.increment.await_count == 2
        assert progress.set_message.await_count == 2
        messages = [c.args[0] for c in progress.set_message.await_args_list]
        assert all("poll 1/2" in m or "poll 2/2" in m for m in messages)

    # -- held reservation (/distribution/reservesys) --------------------------

    def _held_reservation_job(self, recipe_status: str) -> dict:
        """Job JSON for a reservesys job parked in the hold."""
        return {
            "id": 100, "status": "Running", "result": "Pass",
            "whiteboard": "Reservation", "is_finished": False,
            "submitted_time": "2026-03-12",
            "owner": {"user_name": "testuser"},
            "recipesets": [
                {
                    "id": 200, "status": recipe_status, "result": "Pass",
                    "recipes": [
                        {
                            "id": 300, "status": recipe_status, "result": "Pass",
                            "system": {"fqdn": "host-01.example.com"},
                            "tasks": [
                                {
                                    "id": 301, "name": "/distribution/install",
                                    "status": "Completed", "result": "Pass",
                                },
                                {
                                    "id": 302, "name": "/distribution/reservesys",
                                    "status": "Running", "result": "Pass",
                                },
                            ],
                        }
                    ],
                }
            ],
        }

    RESULTS_XML_WITH_TIME = (
        "<job><recipe><task name='/distribution/install' "
        "status='Completed' result='Pass'/>"
        "<task name='/distribution/reservesys' status='Running' "
        "result='Pass' duration='Time Remaining 356395s'/></recipe></job>"
    )

    async def test_held_reservation_waiting(self, ctx, mock_client):
        """Recipe Waiting + reservesys Running/Pass: first-poll success report."""
        mock_client.rest_get_json = AsyncMock(
            return_value=self._held_reservation_job("Waiting")
        )
        mock_client.rest_get_text = AsyncMock(return_value=self.RESULTS_XML_WITH_TIME)

        result = await watch_job(ctx, job_id="100", poll_interval=0, max_polls=10)

        assert "did not finish" not in result
        assert "host-01.example.com" in result
        assert "is reserved and held for you" in result
        assert "R:300" in result
        assert "Time Remaining 356395s" in result
        assert "return2beaker.sh" in result
        assert "extend_watchdog" in result
        # Detection returns on the FIRST poll -- no budget burned.
        assert mock_client.rest_get_json.await_count == 1

    async def test_held_reservation_running(self, ctx, mock_client):
        """Recipe Running (the other display variant) reports the same way."""
        mock_client.rest_get_json = AsyncMock(
            return_value=self._held_reservation_job("Running")
        )
        mock_client.rest_get_text = AsyncMock(return_value=self.RESULTS_XML_WITH_TIME)

        result = await watch_job(ctx, job_id="100", poll_interval=0, max_polls=10)

        assert "did not finish" not in result
        assert "host-01.example.com" in result
        assert "is reserved and held for you" in result
        assert mock_client.rest_get_json.await_count == 1

    async def test_held_reservation_no_time_available(self, ctx, mock_client):
        """Hold is still reported as success when the XML fetch fails."""
        mock_client.rest_get_json = AsyncMock(
            return_value=self._held_reservation_job("Waiting")
        )
        mock_client.rest_get_text = AsyncMock(side_effect=RuntimeError("boom"))

        result = await watch_job(ctx, job_id="100", poll_interval=0, max_polls=10)

        assert "is reserved and held for you" in result
        assert "Time Remaining" not in result
        assert mock_client.rest_get_json.await_count == 1

    async def test_held_reservation_progress_message(self, ctx, mock_client):
        """The poll progress message says 'reserved, holding' on detection."""
        mock_client.rest_get_json = AsyncMock(
            return_value=self._held_reservation_job("Waiting")
        )
        mock_client.rest_get_text = AsyncMock(return_value=self.RESULTS_XML_WITH_TIME)
        progress = MagicMock()
        progress._impl = object()
        progress.set_total = AsyncMock()
        progress.set_message = AsyncMock()
        progress.increment = AsyncMock()

        result = await watch_job(
            ctx, job_id="100", poll_interval=0, max_polls=5, progress=progress,
        )

        assert "is reserved and held for you" in result
        progress.set_message.assert_awaited_once()
        message = progress.set_message.await_args.args[0]
        assert "reserved, holding" in message
        assert "host-01.example.com" in message

    async def test_failed_reservation_install_aborted(self, ctx, mock_client):
        """Install Aborted is NOT a held reservation: failure path unchanged."""
        job = self._held_reservation_job("Running")
        job["status"] = "Aborted"
        job["result"] = "Fail"
        job["is_finished"] = True
        job["recipesets"][0]["status"] = "Aborted"
        job["recipesets"][0]["result"] = "Fail"
        recipe = job["recipesets"][0]["recipes"][0]
        recipe["status"] = "Aborted"
        recipe["result"] = "Fail"
        recipe["tasks"][0]["status"] = "Aborted"
        recipe["tasks"][0]["result"] = "Fail"
        mock_client.rest_get_json = AsyncMock(return_value=job)

        with patch(
            "mcp_beaker.servers.jobs.attempt_auto_fix",
            new_callable=AsyncMock,
            return_value=("Analysis text here", None),
        ):
            result = await watch_job(ctx, job_id="100", poll_interval=0)

        assert "Analysis text here" in result
        assert "No automatic correction" in result
        assert "is reserved and held for you" not in result

    async def test_install_aborted_while_job_running_is_not_a_hold(self, ctx, mock_client):
        """Unfinished job, install Aborted: detector must not report a hold."""
        job = self._held_reservation_job("Running")
        job["recipesets"][0]["recipes"][0]["tasks"][0]["status"] = "Aborted"
        job["recipesets"][0]["recipes"][0]["tasks"][0]["result"] = "Fail"
        mock_client.rest_get_json = AsyncMock(return_value=job)

        result = await watch_job(ctx, job_id="100", poll_interval=0, max_polls=2)

        assert "is reserved and held for you" not in result
        assert "did not finish within 2 polls" in result

    async def test_running_job_without_reservesys_polls_as_before(self, ctx, mock_client):
        """No reservesys task: the hold detector must not short-circuit polling."""
        job = self._held_reservation_job("Running")
        job["recipesets"][0]["recipes"][0]["tasks"] = [
            {"id": 301, "name": "/distribution/install",
             "status": "Running", "result": "Pass"},
        ]
        mock_client.rest_get_json = AsyncMock(return_value=job)

        result = await watch_job(ctx, job_id="100", poll_interval=0, max_polls=3)

        assert "did not finish within 3 polls" in result
        assert mock_client.rest_get_json.await_count == 3

    async def test_reservesys_not_pass_is_not_a_hold(self, ctx, mock_client):
        """reservesys present but result not Pass: keep polling (not success)."""
        job = self._held_reservation_job("Running")
        job["recipesets"][0]["recipes"][0]["tasks"][1]["result"] = "New"
        mock_client.rest_get_json = AsyncMock(return_value=job)

        result = await watch_job(ctx, job_id="100", poll_interval=0, max_polls=2)

        assert "is reserved and held for you" not in result
        assert "did not finish within 2 polls" in result
