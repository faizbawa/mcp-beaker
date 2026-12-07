"""Job-related Beaker tools (5 read + 5 write)."""

from __future__ import annotations

import asyncio
import json
import logging
import xml.etree.ElementTree as ET
from typing import Annotated, Any

from fastmcp import Context
from fastmcp.dependencies import Progress
from fastmcp.exceptions import ToolError
from mcp_types import InputRequiredResult
from pydantic import Field

from mcp_beaker.exceptions import BeakerError, BeakerNotFoundError
from mcp_beaker.models.job import JobInfo, LogFileEntry
from mcp_beaker.servers import beaker_client, check_write_allowed, mcp
from mcp_beaker.servers.helpers import (
    DESTRUCTIVE,
    MUTATING,
    READ_ONLY,
    TASKS_AVAILABLE,
    ask_confirmation,
    tool_error,
)
from mcp_beaker.utils.diagnosis import attempt_auto_fix, diagnose_job
from mcp_beaker.utils.formatting import (
    FAILURE_RESULTS,
    FAILURE_STATUSES,
    POSITIVE_SETTLED_STATUSES,
    RUNNING_STATUSES,
    format_job_details,
    format_job_ids,
    format_job_logs,
    format_submit_success,
)
from mcp_beaker.utils.parsing import extract_job_id_from_message, parse_job_id, parse_task_id
from mcp_beaker.utils.xml_validation import validate_and_autofill_job_xml

logger = logging.getLogger("mcp-beaker")


# ---------------------------------------------------------------------------
# Read tools
# ---------------------------------------------------------------------------


@mcp.tool(
    tags={"beaker", "read", "jobs"},
    title="List Jobs",
    annotations=READ_ONLY,
)
async def list_jobs(
    ctx: Context,
    owner: Annotated[
        str,
        Field(description="Filter by job owner username. Defaults to BEAKER_OWNER env var."),
    ] = "",
    limit: Annotated[int, Field(description="Max jobs to return. Default: 50.")] = 50,
    finished: Annotated[
        str,
        Field(description="'true' for finished only, 'false' for unfinished, empty for all."),
    ] = "",
    min_id: Annotated[int, Field(description="Minimum job ID. 0 to ignore.")] = 0,
    max_id: Annotated[int, Field(description="Maximum job ID. 0 to ignore.")] = 0,
    whiteboard: Annotated[str, Field(description="Substring match on job whiteboard.")] = "",
    fetch_details: Annotated[
        bool, Field(description="Fetch full details for each job. Default: true.")
    ] = True,
) -> str:
    """List Beaker jobs filtered by owner and other criteria.

    Uses XML-RPC jobs.filter() to find matching job IDs, then
    optionally fetches full details for each via the REST API.
    """
    client = beaker_client(ctx)
    resolved_owner = owner or client.config.owner
    if not resolved_owner:
        tool_error("Could not determine username. Set BEAKER_OWNER or pass owner parameter.")

    filters: dict[str, Any] = {"owner": resolved_owner}
    if limit > 0:
        filters["limit"] = limit
    if finished.lower() == "true":
        filters["is_finished"] = True
    elif finished.lower() == "false":
        filters["is_finished"] = False
    if min_id > 0:
        filters["minid"] = min_id
    if max_id > 0:
        filters["maxid"] = max_id
    if whiteboard:
        filters["whiteboard"] = whiteboard

    try:
        job_ids = await client.jobs_filter(filters)
    except BeakerError as exc:
        tool_error(str(exc))
    except Exception as exc:
        logger.error("Failed to fetch jobs via XML-RPC: %s", exc)
        tool_error(f"Failed to fetch jobs: {exc}")

    if not job_ids:
        return f"No jobs found for owner '{resolved_owner}'."
    if not fetch_details:
        return format_job_ids(job_ids, resolved_owner)

    numeric_ids: list[int] = []
    for jid in job_ids:
        nid, err = parse_job_id(str(jid))
        if not err:
            numeric_ids.append(int(nid))

    async def _fetch(nid: int) -> JobInfo | None:
        try:
            data = await client.rest_get_json(f"/jobs/{nid}")
            return JobInfo.model_validate(data)
        except Exception as exc:
            logger.debug("Failed to fetch job %d details via REST: %s", nid, exc)
            return None

    jobs: list[JobInfo] = []
    for nid in numeric_ids:
        job = await _fetch(nid)
        if job is not None:
            jobs.append(job)

    if not jobs and job_ids:
        return format_job_ids(job_ids, resolved_owner)
    return format_job_details(jobs, resolved_owner)


@mcp.tool(
    tags={"beaker", "read", "jobs"},
    title="Get Job Status",
    annotations=READ_ONLY,
)
async def get_job_status(
    ctx: Context,
    job_id: Annotated[str, Field(description="Beaker job ID. Accepts 'J:12345' or '12345'.")],
) -> str:
    """Check the status of a Beaker job and diagnose any failures.

    Fetches detailed job information including recipe sets, recipes,
    and tasks, then highlights any problems found with failure analysis.
    """
    numeric_id, err = parse_job_id(job_id)
    if err:
        tool_error(err)
    client = beaker_client(ctx)
    try:
        data = await client.rest_get_json(f"/jobs/{numeric_id}")
        return diagnose_job(data)
    except BeakerNotFoundError:
        tool_error(f"Job J:{numeric_id} not found.")
    except BeakerError as exc:
        tool_error(str(exc))
    except Exception as exc:
        logger.error("Failed to fetch job status for %s: %s", numeric_id, exc)
        tool_error(f"Failed to fetch status for job J:{numeric_id}: {exc}")


@mcp.tool(
    tags={"beaker", "read", "jobs"},
    title="Get Job Results XML",
    annotations=READ_ONLY,
)
async def get_job_results_xml(
    ctx: Context,
    task_id: Annotated[
        str,
        Field(
            description="Beaker task ID (e.g. 'J:12345', 'RS:4321', 'R:99999'). "
            "Determines the scope of results returned."
        ),
    ],
    clone: Annotated[
        bool,
        Field(description="Return XML suitable for resubmission (no results). Default: false."),
    ] = False,
) -> str:
    """Export Beaker job results as XML.

    Returns the XML representation of a job component including its
    current state. Use clone=true to get XML suitable for resubmission.
    """
    formatted_id, err = parse_task_id(task_id)
    if err:
        tool_error(err)
    client = beaker_client(ctx)
    try:
        xml_text = await client.taskactions_to_xml(formatted_id, clone=clone)
        return xml_text
    except BeakerError as exc:
        tool_error(str(exc))
    except Exception as exc:
        logger.error("Failed to fetch results XML for %s: %s", task_id, exc)
        tool_error(f"Failed to fetch results XML for {task_id}: {exc}")


@mcp.tool(
    tags={"beaker", "read", "jobs"},
    title="Get Job Logs",
    annotations=READ_ONLY,
)
async def get_job_logs(
    ctx: Context,
    task_id: Annotated[
        str,
        Field(
            description="Beaker task ID (e.g. 'J:12345', 'R:99999', 'T:88888'). "
            "Returns log files for this component and its descendants."
        ),
    ],
) -> str:
    """List all log files for a Beaker job, recipe, or task.

    Returns URLs to log files including console.log, anaconda logs,
    and task output. Critical for debugging installation failures.
    """
    formatted_id, err = parse_task_id(task_id)
    if err:
        tool_error(err)
    client = beaker_client(ctx)
    try:
        files_raw = await client.taskactions_files(formatted_id)
        files = [LogFileEntry.model_validate(f) for f in files_raw]
        return format_job_logs(files, formatted_id)
    except BeakerError as exc:
        tool_error(str(exc))
    except Exception as exc:
        logger.error("Failed to fetch logs for %s: %s", task_id, exc)
        tool_error(f"Failed to fetch logs for {task_id}: {exc}")


# ---------------------------------------------------------------------------
# Write tools
# ---------------------------------------------------------------------------


@mcp.tool(
    tags={"beaker", "write", "jobs"},
    title="Submit Job",
    annotations=DESTRUCTIVE,
)
async def submit_job(
    ctx: Context,
    job_xml: Annotated[
        str,
        Field(description="Complete Beaker job XML string defining the job to submit."),
    ],
    force: Annotated[
        bool,
        Field(description="Skip mandatory-field warnings and submit as-is. Default: false."),
    ] = False,
) -> str:
    """Submit a Beaker job from a complete job XML document.

    The XML is validated before submission. Missing optional fields
    are auto-filled with sensible defaults. Uses Kerberos auth via
    the bkr CLI if available, otherwise falls back to XML-RPC password auth.
    """
    check_write_allowed(ctx, "submit_job")
    if not job_xml or not job_xml.strip():
        tool_error("job_xml is required. Provide a valid Beaker job XML string.")

    client = beaker_client(ctx)
    structural_errors, filled_xml, auto_filled, still_missing = validate_and_autofill_job_xml(
        job_xml
    )
    if structural_errors:
        header = "Job XML has structural errors that must be fixed:\n"
        body = "\n".join(f"  - {e}" for e in structural_errors)
        tool_error(header + body)

    if still_missing and not force:
        parts: list[str] = []
        if auto_filled:
            parts.append("The following fields were auto-filled with defaults:\n")
            parts.append("\n".join(f"  + {m}" for m in auto_filled))
            parts.append("\n\n")
        parts.append("The following fields still need your input:\n")
        parts.append("\n".join(f"  - {m}" for m in still_missing))
        parts.append(
            "\n\nPlease provide these values in the job XML and "
            "resubmit, or re-call with force=true to submit as-is."
        )
        parts.append("\n\nUpdated XML with defaults applied:\n\n" + filled_xml)
        return "".join(parts)

    submit_xml = filled_xml if auto_filled else job_xml

    if client._use_bkr:
        result = await _submit_via_bkr(client, submit_xml)
    else:
        result = await _submit_via_xmlrpc(client, submit_xml)

    if auto_filled:
        note = "\n\nNote -- the following defaults were auto-filled:\n"
        note += "\n".join(f"  + {m}" for m in auto_filled)
        result += note

    return result


@mcp.tool(
    tags={"beaker", "write", "jobs"},
    title="Clone Job",
    annotations=DESTRUCTIVE,
)
async def clone_job(
    ctx: Context,
    job_id: Annotated[str, Field(description="Job ID to clone (e.g. 'J:12345' or '12345').")],
) -> str:
    """Clone (re-submit) an existing Beaker job.

    Fetches the original job's XML in clone mode, then submits it
    as a new job. Useful for retrying failed jobs or running the
    same test again.
    """
    check_write_allowed(ctx, "clone_job")
    numeric_id, err = parse_job_id(job_id)
    if err:
        tool_error(err)
    client = beaker_client(ctx)
    try:
        xml_text = await client.taskactions_to_xml(f"J:{numeric_id}", clone=True)
    except BeakerError as exc:
        tool_error(f"Failed to fetch clone XML for J:{numeric_id}: {exc}")
    except Exception as exc:
        tool_error(f"Failed to fetch clone XML: {exc}")

    if client._use_bkr:
        return await _submit_via_bkr(client, xml_text)
    return await _submit_via_xmlrpc(client, xml_text)


@mcp.tool(
    tags={"beaker", "write", "jobs"},
    title="Cancel Job",
    annotations=DESTRUCTIVE,
)
async def cancel_job(
    ctx: Context,
    task_id: Annotated[
        str,
        Field(
            description="Task ID to cancel (e.g. 'J:12345', 'RS:4321'). "
            "Cancelling any part cancels the entire job."
        ),
    ],
    reason: Annotated[str, Field(description="Reason for cancellation.")] = "Cancelled via MCP",
) -> str:
    """Cancel a running or queued Beaker job.

    Note: cancelling any part of a job (recipe, recipe set) cancels
    the entire job. The reason is recorded in the job history.
    """
    check_write_allowed(ctx, "cancel_job")
    formatted_id, err = parse_task_id(task_id)
    if err:
        tool_error(err)
    client = beaker_client(ctx)
    try:
        await client.taskactions_stop(formatted_id, reason)
        return f"Successfully cancelled {formatted_id}. Reason: {reason}"
    except BeakerError as exc:
        tool_error(str(exc))
    except Exception as exc:
        logger.error("Failed to cancel %s: %s", task_id, exc)
        tool_error(f"Failed to cancel {task_id}: {exc}")


@mcp.tool(
    tags={"beaker", "write", "jobs"},
    title="Watch Job",
    # MUTATING, not READ_ONLY: the auto-retry path resubmits jobs, and a
    # readOnlyHint=true would let clients skip confirmation for that.
    # It is not primarily destructive either, so not DESTRUCTIVE.
    annotations=MUTATING,
    # Task-enabled only when the [tasks] extra is installed -- FastMCP refuses
    # to start a server with task-enabled tools but no TasksExtension.
    task=TASKS_AVAILABLE,
)
async def watch_job(
    ctx: Context,
    job_id: Annotated[str, Field(description="Beaker job ID (e.g. 'J:12345' or '12345').")],
    auto_retry: Annotated[
        bool,
        Field(
            description=(
                "Opt in to automatic correction-and-resubmit of failed jobs. "
                "Default False: when a correctable failure is found, the watch "
                "ends with the analysis and suggested fix and NOTHING is "
                "resubmitted (even if a client auto-accepts confirmation "
                "prompts). With True, each retry still asks for confirmation "
                "on supporting clients."
            ),
        ),
    ] = False,
    max_retries: Annotated[
        int, Field(description="Max auto-correct-and-resubmit cycles. Default: 2.")
    ] = 2,
    poll_interval: Annotated[
        int, Field(description="Seconds between status polls. Default: 30.")
    ] = 30,
    max_polls: Annotated[
        int,
        Field(
            description="Maximum status polls per job before giving up, bounding the "
            "watch to max_polls * poll_interval seconds. Default: 120."
        ),
    ] = 120,
    progress: Progress = Progress(),  # noqa: B008 -- FastMCP dependency injection
) -> str | InputRequiredResult:
    """Watch a Beaker job until completion, with failure analysis and ask-first retry.

    Polls the job until it settles (bounded by max_polls). On success,
    returns a report. On failure, performs deep analysis (failure reasons,
    constraints, suggestions) and, when a corrected XML can be generated and
    retries remain, asks before resubmitting (MRTR confirmation on modern
    clients, task input on clients with the tasks extension, elicitation on
    legacy clients). The confirmation fails closed: a declined, unanswered,
    errored, or unvalidatable confirmation ends the watch with the analysis
    report and nothing is resubmitted, and every retry cycle asks again --
    one affirmative authorizes exactly one resubmission. Progress is
    reported to clients that request progress notifications. Also works on
    already-finished jobs for post-mortem analysis.

    Held reservations are reported as success: a reservation job
    (/distribution/install + /distribution/reservesys) intentionally stays
    un-Finished while it holds the machine, so when the poll detects the
    hold (install passed, reservesys task Running with result Pass), the
    watch stops and returns a success report naming the reserved system
    and the remaining hold time.
    """
    check_write_allowed(ctx, "watch_job")
    numeric_id, err = parse_job_id(job_id)
    if err:
        tool_error(err)
    client = beaker_client(ctx)
    full_report_parts: list[str] = []
    current_id = numeric_id
    retries_used = 0
    corrected_xml: str | None = None

    # Resume leg (end-and-reenter): the client answered the retry
    # confirmation. The watch state -- report so far, the failed job, the
    # retry budget, and the corrected XML awaiting submission -- travelled in
    # InputRequiredResult.request_state and comes back on ctx.request_state.
    # Restoring it lets the tool skip re-polling the already-diagnosed job
    # and go straight to the retry decision below.
    resumed = _load_watch_state(ctx)
    if resumed is not None:
        full_report_parts = resumed["report"]
        current_id = resumed["current_id"]
        retries_used = resumed["retries_used"]
        corrected_xml = resumed["corrected_xml"]

    # Fail-closed gate for the confirmation channel. An affirmative in
    # ctx.input_responses may authorize a resubmit ONLY when it answers THIS
    # watch's question, proven by the echoed request_state having validated
    # into `resumed`. An answer with no (or corrupt) state is exactly what a
    # failed confirmation round-trip looks like from inside the tool: the
    # SDK's requestState boundary has already rejected the client's echo
    # with "Invalid or expired requestState" (mcp/server/request_state.py,
    # e.g. a >600s token TTL expiry or an args-binding mismatch), and the
    # client's retry then re-sends the stale answer without the state. Such
    # an answer must end the watch, never resubmit -- observed live as an
    # unconfirmed auto-resubmit of a corrected job (J:1200580179).
    stale_answer = resumed is None and _retry_answer_present(ctx)
    # One affirmative authorizes one resubmission: after consuming the
    # channel's answer, later retry cycles in this same invocation must ask
    # again rather than re-reading the same answer.
    answer_consumed = False

    while True:
        if corrected_xml is None:
            try:
                data = await _poll_until_done(
                    client, current_id, poll_interval, max_polls, progress
                )
            except ToolError as exc:
                full_report_parts.append(str(exc))
                break

            if data is None:
                full_report_parts.append(
                    f"\nJob J:{current_id} did not finish within {max_polls} polls "
                    f"({max_polls * poll_interval} seconds at {poll_interval}s interval). "
                    "Call watch_job again to keep watching, or get_job_status to check manually."
                )
                break

            status = data.get("status", "Unknown")
            result = data.get("result", "Unknown")

            held = data.pop("_held_reservation", None)
            diagnosis = diagnose_job(data)
            full_report_parts.append(diagnosis)

            if held is not None:
                # A held reservation IS the success state for a
                # reservesys job -- report it as such instead of polling
                # until max_polls against a job that will not finish.
                time_remaining = await _reservesys_time_remaining(client, current_id)
                full_report_parts.append(
                    _format_held_reservation_report(held, time_remaining)
                )
                break

            is_failed = status in FAILURE_STATUSES or result in FAILURE_RESULTS
            if not is_failed:
                is_finished = data.get("is_finished", False)
                if is_finished:
                    full_report_parts.append(
                        "\nJob completed successfully -- no failure analysis needed."
                    )
                else:
                    full_report_parts.append(
                        f"\nJob is in a positive state ({status} / {result}) "
                        "-- no failure to analyse. Stopping watch."
                    )
                break

            try:
                analysis_text, fixed_xml = await attempt_auto_fix(
                    client.config.url, int(current_id), client.rest_get_text
                )
            except Exception as exc:
                logger.error("Failure analysis error for J:%s: %s", current_id, exc)
                full_report_parts.append(f"\nFailure analysis could not be completed: {exc}")
                break

            full_report_parts.append("")
            full_report_parts.append(analysis_text)

            if fixed_xml is None:
                full_report_parts.append("\nNo automatic correction available -- exiting.")
                break

            if retries_used >= max_retries:
                full_report_parts.append(
                    f"\nReached maximum auto-retries ({max_retries}). "
                    "Please review the suggestions above."
                )
                break

            corrected_xml = fixed_xml

        # Resubmission is OPT-IN by parameter (default False). The
        # confirmation prompts below are client-mediated and some clients
        # auto-accept them (verified live: a silent resubmit occurred via an
        # auto-accepted confirmation channel); an explicit argument is
        # auditable in the tool call and cannot be auto-accepted away.
        if not auto_retry:
            full_report_parts.append(
                "\nA correctable failure was found and a fixed XML was "
                "generated, but automatic resubmission is disabled by "
                "default. Nothing was submitted. Review the analysis above; "
                "to proceed, either resubmit manually via submit_job/clone_job "
                "or re-run watch_job with auto_retry=True (each retry then "
                "still asks for confirmation on supporting clients)."
            )
            break

        # A fix is in hand, retries remain, and the caller opted in -- ask
        # before resubmitting.
        # On modern/task clients the first round returns an InputRequiredResult
        # (nothing is submitted) and the re-entered call reads the answer; a
        # decline or non-answer ends the watch. Legacy sync clients get an
        # inline elicitation round-trip. Every route out of this gate fails
        # closed: the answer is honored only when the resume state validated
        # it as THIS watch's confirmation, each retry cycle needs its own
        # affirmative, and an error while asking ends the watch with the
        # report instead of propagating (or worse, resubmitting).
        if stale_answer:
            full_report_parts.append(
                "\nAuto-retry confirmation could not be validated -- an answer "
                "arrived without the watch state it belongs to, so the "
                "confirmation round-trip failed. Ending watch. "
                "The suggested fix was NOT submitted; review the analysis "
                "above and resubmit manually via submit_job or clone_job "
                "if wanted."
            )
            break
        try:
            granted = await ask_confirmation(
                ctx,
                f"Job J:{current_id} failed: {_failure_summary(full_report_parts)}. "
                f"Resubmit with the known fix (auto-retry {retries_used + 1}/{max_retries})?",
                key=_RETRY_KEY,
                request_state=json.dumps(
                    {
                        "report": full_report_parts,
                        "current_id": current_id,
                        "retries_used": retries_used,
                        "corrected_xml": corrected_xml,
                    }
                ),
                ignore_responses=answer_consumed,
            )
        except Exception as exc:
            logger.error("Retry confirmation failed for J:%s: %s", current_id, exc)
            full_report_parts.append(
                "\nAuto-retry confirmation could not be completed -- asking for "
                f"confirmation failed: {exc}. Ending watch. "
                "The suggested fix was NOT submitted; review the analysis "
                "above and resubmit manually via submit_job or clone_job "
                "if wanted."
            )
            break
        if isinstance(granted, InputRequiredResult):
            return granted
        if granted is not True:
            full_report_parts.append(
                "\nAuto-retry declined (or left unanswered) -- ending watch. "
                "The suggested fix was NOT submitted; review the analysis above "
                "and resubmit manually via submit_job or clone_job if wanted."
            )
            break

        # The affirmative is spent: any later retry cycle in this invocation
        # must ask again (ask_confirmation gets ignore_responses=True).
        answer_consumed = True
        retries_used += 1
        full_report_parts.append(f"\n--- Auto-retry {retries_used}/{max_retries} ---")

        try:
            if client._use_bkr:
                submit_result = await _submit_via_bkr(client, corrected_xml)
            else:
                submit_result = await _submit_via_xmlrpc(client, corrected_xml)
        except ToolError as exc:
            full_report_parts.append(f"\nAuto-retry submission failed: {exc}")
            break

        full_report_parts.append(submit_result)
        new_id = extract_job_id_from_message(submit_result)
        if new_id is None:
            full_report_parts.append("Could not parse new job ID. Exiting.")
            break
        current_id = new_id
        corrected_xml = None
        full_report_parts.append(f"Now watching corrected job J:{current_id} ...\n")

    return "\n".join(full_report_parts)


@mcp.tool(
    tags={"beaker", "write", "jobs"},
    title="Extend Watchdog",
    annotations=DESTRUCTIVE,
)
async def extend_watchdog(
    ctx: Context,
    seconds: Annotated[int, Field(description="Number of seconds to extend by.")],
    task_id: Annotated[
        int,
        Field(description="Numeric task ID (e.g. 12345). Provide this OR job_id."),
    ] = 0,
    job_id: Annotated[
        str,
        Field(
            description="Job ID (e.g. 'J:12345' or '12345'). "
            "If provided, the tool finds the running task automatically."
        ),
    ] = "",
) -> str:
    """Extend the watchdog timer for a running Beaker task.

    Use this to extend a Beaker reservation and prevent the system
    from being reclaimed. Beaker's watchdog automatically aborts
    recipes that exceed their timeout — this tool pushes that
    deadline forward.

    Provide either a task_id directly, or a job_id and the tool will
    find the currently running task for you.
    """
    check_write_allowed(ctx, "extend_watchdog")
    if seconds <= 0:
        tool_error("seconds must be a positive integer.")
    if not task_id and not job_id:
        tool_error(
            "Provide either task_id (numeric, e.g. 12345) or "
            "job_id (e.g. 'J:12345'). Use get_job_status to find your job ID."
        )

    client = beaker_client(ctx)
    resolved_task_id = task_id

    if not resolved_task_id and job_id:
        numeric_id, err = parse_job_id(job_id)
        if err:
            tool_error(err)
        try:
            data = await client.rest_get_json(f"/jobs/{numeric_id}")
            job = JobInfo.model_validate(data)
            found = _find_running_task(job)
            if found is None:
                tool_error(
                    f"No running/reserved task found in job J:{numeric_id}. "
                    "The job may have already finished."
                )
            resolved_task_id = int(found)
        except BeakerNotFoundError:
            tool_error(f"Job J:{numeric_id} not found.")
        except Exception as exc:
            tool_error(f"Failed to look up job J:{numeric_id}: {exc}")

    try:
        await client.recipes_tasks_extend(resolved_task_id, seconds)
        hours = seconds / 3600
        source = f" (from job J:{job_id})" if job_id else ""
        return (
            f"Watchdog extended for task T:{resolved_task_id}{source} "
            f"by {seconds} seconds ({hours:.1f} hours)."
        )
    except BeakerError as exc:
        tool_error(str(exc))
    except Exception as exc:
        logger.error("Failed to extend watchdog for T:%s: %s", resolved_task_id, exc)
        tool_error(f"Failed to extend watchdog for T:{resolved_task_id}: {exc}")


@mcp.tool(
    tags={"beaker", "write", "jobs"},
    title="Set Job Response",
    annotations=DESTRUCTIVE,
)
async def set_job_response(
    ctx: Context,
    task_id: Annotated[
        str,
        Field(description="Task ID for the recipe set or job (e.g. 'RS:4321' or 'J:12345')."),
    ],
    response: Annotated[
        str,
        Field(description="Response to set: 'ack' or 'nak' (nak is an alias for waiving)."),
    ],
) -> str:
    """Set the response (ack/nak) for a Beaker recipe set or job.

    Used to acknowledge or waive recipe set results. Setting 'nak'
    is equivalent to waiving the result.
    """
    check_write_allowed(ctx, "set_job_response")
    if response not in ("ack", "nak"):
        tool_error(f"Invalid response '{response}'. Must be 'ack' or 'nak'.")
    formatted_id, err = parse_task_id(task_id)
    if err:
        tool_error(err)
    client = beaker_client(ctx)
    try:
        await client.jobs_set_response(formatted_id, response)
        return f"Set response '{response}' on {formatted_id}."
    except BeakerError as exc:
        tool_error(str(exc))
    except Exception as exc:
        logger.error("Failed to set response on %s: %s", task_id, exc)
        tool_error(f"Failed to set response on {task_id}: {exc}")


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

_ACTIVE_STATUSES = {"Running", "Reserved", "Waiting", "Installing", "Scheduled"}

# Channel key for the watch_job retry confirmation (MRTR input_requests map).
_RETRY_KEY = "watch_job_retry"


def _channel_responses(ctx: Context) -> dict[str, Any] | None:
    """Read ``ctx.input_responses`` without letting a malformed payload raise.

    The property reparses the raw wire params, so a malformed
    ``inputResponses`` field makes it raise; that must never kill the watch
    before the report exists, so read it defensively everywhere.
    """
    try:
        responses = getattr(ctx, "input_responses", None)
    except Exception:
        return None
    return responses if isinstance(responses, dict) else None


def _retry_answer_present(ctx: Context) -> bool:
    """True when the confirmation channel carries an answer to our retry ask."""
    responses = _channel_responses(ctx)
    return responses is not None and _RETRY_KEY in responses


def _load_watch_state(ctx: Context) -> dict[str, Any] | None:
    """Restore the watch state carried by a prior retry-confirmation ask.

    A resume leg is identified by the client's answer to our retry question
    being present in ``ctx.input_responses``; the state itself travels in the
    echoed ``ctx.request_state`` (sealed on the wire by the framework, or
    Redis-backed in a task worker). Returns ``None`` on a fresh call -- and
    also when the state is missing or corrupt, in which case the answer on
    the channel is stale (it cannot be matched to this watch) and the caller
    must fail closed rather than honor it.
    """
    responses = _channel_responses(ctx)
    if responses is None or _RETRY_KEY not in responses:
        return None
    try:
        raw = getattr(ctx, "request_state", None)
    except Exception:
        return None
    if not isinstance(raw, str):
        return None
    try:
        state = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(state, dict):
        return None
    report = state.get("report")
    current_id = state.get("current_id")
    corrected = state.get("corrected_xml")
    retries = state.get("retries_used", 0)
    if (
        not isinstance(report, list)
        or not isinstance(current_id, (int, str))
        or not isinstance(corrected, str)
        or not isinstance(retries, int)
    ):
        return None
    return {
        "report": [str(part) for part in report],
        "current_id": current_id,
        "retries_used": retries,
        "corrected_xml": corrected,
    }


def _failure_summary(report_parts: list[str]) -> str:
    """One-line failure excerpt for the retry-confirmation question.

    Uses the diagnosis (the last non-empty report entry at ask time), kept
    short so the question stays readable in a client's confirmation UI.
    """
    summary = ""
    for part in report_parts:
        if part.strip():
            summary = part.strip()
    first_line = summary.splitlines()[0] if summary else "see the analysis report"
    return first_line[:200]


def _find_running_task(job: JobInfo) -> str | None:
    """Return the first active task ID from a job, or None."""
    for rs in job.recipesets:
        for recipe in rs.recipes:
            if recipe.status in _ACTIVE_STATUSES:
                for task in recipe.tasks:
                    if task.status in _ACTIVE_STATUSES:
                        return task.id
                if recipe.tasks:
                    return recipe.tasks[-1].id
    return None


async def _submit_via_bkr(client: Any, job_xml: str) -> str:
    from mcp_beaker.utils.bkr_cli import bkr_job_submit

    try:
        job_id = await bkr_job_submit(job_xml)
        return format_submit_success(
            client.config.url, job_id, auth_method="Kerberos (bkr CLI)",
        )
    except RuntimeError as exc:
        tool_error(str(exc))
    except Exception as exc:
        logger.error("Failed to submit job via bkr: %s", exc)
        tool_error(f"Failed to submit job via bkr: {exc}")


async def _submit_via_xmlrpc(client: Any, job_xml: str) -> str:
    try:
        job_id = await client.jobs_upload(job_xml)
        return format_submit_success(
            client.config.url,
            job_id,
            auth_method=f"XML-RPC (user={client.config.username})",
        )
    except BeakerError as exc:
        tool_error(str(exc))
    except Exception as exc:
        logger.error("Failed to submit job: %s", exc)
        tool_error(f"Failed to submit job: {exc}")


async def _poll_until_done(
    client: Any,
    numeric_id: str,
    poll_interval: int,
    max_polls: int,
    progress: Progress = Progress(),  # noqa: B008 -- FastMCP dependency injection
) -> dict[str, Any] | None:
    """Poll a job until it settles.

    Returns the job data when the job is finished, reaches a positive
    state, or is detected as a held reservation (the data then carries an
    ``_held_reservation`` marker), or ``None`` when ``max_polls`` is
    exceeded. Raises ToolError when the job cannot be fetched. Progress is
    reported per poll cycle when the client requested progress
    notifications.
    """
    max_polls = max(max_polls, 1)
    # Progress is dependency-injected by FastMCP when invoked through the
    # server; in direct calls (tests) it stays unbound and reporting no-ops.
    bound = progress._impl is not None
    if bound:
        await progress.set_total(max_polls)

    for poll_count in range(1, max_polls + 1):
        try:
            data: dict[str, Any] = await client.rest_get_json(f"/jobs/{numeric_id}")
        except BeakerNotFoundError:
            tool_error(f"Job J:{numeric_id} not found.")
        except Exception as exc:
            tool_error(f"Failed to fetch job J:{numeric_id}: {exc}")

        status = data.get("status", "Unknown")
        result = data.get("result", "Unknown")
        is_finished = data.get("is_finished", False)

        if is_finished or status not in RUNNING_STATUSES:
            return data

        # A reservesys job holds the machine by staying un-Finished: the
        # recipe parks in Running/Waiting with the reservesys task Running
        # and result Pass. That is a SUCCESS terminal state for the watch
        # -- return on the first poll where it holds instead of burning
        # the whole poll budget (observed live: J:1200580468 Running,
        # J:1200587253 Waiting).
        held = _detect_held_reservation(data)
        if held is not None:
            if bound:
                await progress.set_message(
                    f"Job J:{numeric_id}: system {held['fqdn'] or 'unknown'} "
                    "reserved, holding"
                )
                await progress.increment()
            data["_held_reservation"] = held
            return data

        is_positive = result not in FAILURE_RESULTS and status in POSITIVE_SETTLED_STATUSES
        if is_positive:
            logger.info(
                "Job J:%s reached positive state (%s / %s) -- stopping poll.",
                numeric_id,
                status,
                result,
            )
            return data

        logger.info(
            "Job J:%s still %s -- poll #%d/%d, waiting %ds...",
            numeric_id,
            status,
            poll_count,
            max_polls,
            poll_interval,
        )
        if bound:
            await progress.set_message(
                f"Job J:{numeric_id} still {status} "
                f"(poll {poll_count}/{max_polls}, {result})"
            )
            await progress.increment()
        await asyncio.sleep(poll_interval)

    logger.info(
        "Job J:%s not finished after %d polls -- giving up.",
        numeric_id,
        max_polls,
    )
    return None


# ---------------------------------------------------------------------------
# Held-reservation detection (/distribution/reservesys success state)
# ---------------------------------------------------------------------------

RESERVESYS_TASK_NAME = "/distribution/reservesys"
INSTALL_TASK_NAME = "/distribution/install"
# A held recipe may display as either: Running (task still nominally
# active) or Waiting (the scheduler has nothing left to do; the recipe is
# parked in the hold).
HELD_RECIPE_STATUSES = {"Running", "Waiting"}


def _detect_held_reservation(data: dict[str, Any]) -> dict[str, Any] | None:
    """Detect a job parked in a successful /distribution/reservesys hold.

    All of these must hold: the job is not Finished; a recipe is Running
    or Waiting; its task list has a /distribution/reservesys task that is
    Running with result Pass; and the /distribution/install task, when
    present, is Completed with result Pass. Returns the hold details
    (system FQDN, recipe ID) or None. Works on the plain job JSON the
    poll loop already fetched -- no extra request needed.
    """
    if data.get("is_finished", False):
        return None
    for rs in data.get("recipesets") or []:
        for recipe in rs.get("recipes") or []:
            if recipe.get("status") not in HELD_RECIPE_STATUSES:
                continue
            tasks = recipe.get("tasks") or []
            reservesys = next(
                (t for t in tasks if t.get("name") == RESERVESYS_TASK_NAME), None
            )
            if reservesys is None:
                continue
            if (
                reservesys.get("status") != "Running"
                or reservesys.get("result") != "Pass"
            ):
                continue
            install = next(
                (t for t in tasks if t.get("name") == INSTALL_TASK_NAME), None
            )
            if install is not None and not (
                install.get("status") == "Completed"
                and install.get("result") == "Pass"
            ):
                continue
            system = recipe.get("system")
            fqdn = system.get("fqdn", "") if isinstance(system, dict) else ""
            logger.info(
                "Held reservation detected (recipe R:%s, system %s).",
                recipe.get("id", "?"),
                fqdn or "unknown",
            )
            return {"recipe_id": recipe.get("id", "?"), "fqdn": fqdn}
    return None


async def _reservesys_time_remaining(client: Any, numeric_id: str) -> str | None:
    """Best-effort remaining-hold time for a detected reservation.

    Fetches the job results XML once and returns the reservesys task's
    duration attribute (Beaker reports it as ``Time Remaining ...`` while
    the hold is active). Any failure returns None -- the hold report is
    still useful without it.
    """
    try:
        xml_text = await client.rest_get_text(f"/jobs/{numeric_id}.xml")
        # Beaker hub XML, same trust level as utils/diagnosis.py's parsing.
        root = ET.fromstring(xml_text)  # noqa: S314
    except Exception as exc:
        logger.debug("Could not fetch hold time for J:%s: %s", numeric_id, exc)
        return None
    for task_el in root.iter("task"):
        if task_el.get("name") == RESERVESYS_TASK_NAME:
            duration = task_el.get("duration", "")
            if duration:
                return duration
            return None
    return None


def _format_held_reservation_report(
    held: dict[str, Any], time_remaining: str | None
) -> str:
    """Success report for a held reservation, appended after the diagnosis."""
    fqdn = held.get("fqdn") or "unknown system"
    recipe_id = held.get("recipe_id", "?")
    lines = [
        "\nJob completed successfully -- held reservation detected.",
        f"System {fqdn} is reserved and held for you (recipe R:{recipe_id}).",
        "The job intentionally stays in this state until the reservation "
        "is released (run return2beaker.sh on the guest, or release via "
        "the API) or expires.",
    ]
    if time_remaining:
        lines.append(f"Reservation time remaining: {time_remaining}")
    lines.append(
        "watch_job will not report further. Use get_job_status to check "
        "the hold, extend_watchdog to extend it, and release the system "
        "when you are done."
    )
    return "\n".join(lines)
