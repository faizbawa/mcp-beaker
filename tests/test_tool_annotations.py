"""Every registered tool must declare full MCP tool annotations.

The MCP spec defaults destructiveHint=true when absent, so an unannotated
tool is treated as destructive by clients. All four hints must be set
explicitly on every tool in this server.
"""

from __future__ import annotations

import asyncio

from mcp_beaker.servers import mcp


def _all_tools():
    return asyncio.run(mcp.list_tools())


def test_every_tool_has_annotations():
    tools = _all_tools()
    assert tools, "no tools registered"
    missing = [t.name for t in tools if t.annotations is None]
    assert not missing, f"tools without annotations: {missing}"


def test_every_tool_sets_all_four_hints():
    for tool in _all_tools():
        a = tool.annotations
        assert a.read_only_hint is not None, f"{tool.name}: read_only_hint unset"
        assert a.destructive_hint is not None, f"{tool.name}: destructive_hint unset"
        assert a.idempotent_hint is not None, f"{tool.name}: idempotent_hint unset"
        assert a.open_world_hint is not None, f"{tool.name}: open_world_hint unset"


def test_expected_hints_on_representative_tools():
    tools = {t.name: t.annotations for t in _all_tools()}

    read_only = [
        "whoami",
        "list_lab_controllers",
        "list_systems",
        "search_systems",
        "get_system_details",
        "get_system_status",
        "get_system_history",
        "get_system_arches",
        "list_jobs",
        "get_job_status",
        "get_job_results_xml",
        "get_job_logs",
        "list_distro_trees",
        "list_os_families",
        "search_tasks",
    ]
    for name in read_only:
        assert name in tools, f"{name} not registered"
        assert tools[name].read_only_hint is True, name
        assert tools[name].destructive_hint is False, name

    # watch_job is neither read-only nor destructive: its auto-retry path
    # resubmits jobs (so readOnlyHint=true would wrongly let clients skip
    # confirmation), but observing/diagnosing is its primary purpose, so it
    # is not DESTRUCTIVE either. It remains write-gated at runtime.
    mutating = [
        "watch_job",
    ]
    for name in mutating:
        assert name in tools, f"{name} not registered"
        assert tools[name].read_only_hint is False, name
        assert tools[name].destructive_hint is False, name

    destructive = [
        "reserve_system",
        "release_system",
        "power_system",
        "loan_system",
        "return_loan",
        "provision_system",
        "submit_job",
        "clone_job",
        "cancel_job",
        "extend_watchdog",
        "set_job_response",
    ]
    for name in destructive:
        assert name in tools, f"{name} not registered"
        assert tools[name].destructive_hint is True, name
        assert tools[name].read_only_hint is False, name


def test_no_contradictory_hints():
    """A tool must never claim to be read-only AND destructive."""
    for tool in _all_tools():
        a = tool.annotations
        assert not (a.read_only_hint and a.destructive_hint), (
            f"{tool.name}: read-only + destructive"
        )
