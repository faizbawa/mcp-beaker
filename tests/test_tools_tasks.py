"""Tests for task tools: search_tasks."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from fastmcp.exceptions import ToolError

from mcp_beaker.exceptions import BeakerXMLRPCError
from mcp_beaker.servers.tasks import search_tasks


class TestSearchTasks:
    async def test_success(self, ctx, mock_client):
        result = await search_tasks(ctx, osmajor="RedHatEnterpriseLinux10")
        assert "/distribution/reservesys" in result
        mock_client.tasks_filter.assert_awaited_once()

    async def test_no_filters(self, ctx):
        with pytest.raises(ToolError, match="At least one"):
            await search_tasks(ctx)

    async def test_packages_parsed(self, ctx, mock_client):
        await search_tasks(ctx, packages="kernel, glibc")
        call_args = mock_client.tasks_filter.call_args[0][0]
        assert call_args["packages"] == ["kernel", "glibc"]

    async def test_types_parsed(self, ctx, mock_client):
        await search_tasks(ctx, types="Regression,Functional")
        call_args = mock_client.tasks_filter.call_args[0][0]
        assert call_args["types"] == ["Regression", "Functional"]

    async def test_empty_results(self, ctx, mock_client):
        mock_client.tasks_filter = AsyncMock(return_value=[])
        result = await search_tasks(ctx, osmajor="Foo")
        assert "No tasks" in result

    async def test_beaker_error(self, ctx, mock_client):
        mock_client.tasks_filter = AsyncMock(
            side_effect=BeakerXMLRPCError(1, "xmlrpc fault")
        )
        with pytest.raises(ToolError):
            await search_tasks(ctx, osmajor="Foo")

    async def test_unexpected_error(self, ctx, mock_client):
        mock_client.tasks_filter = AsyncMock(side_effect=ValueError("bad value"))
        with pytest.raises(ToolError):
            await search_tasks(ctx, distro_name="RHEL")


class TestSearchTasksLimit:
    """The limit is applied CLIENT-SIDE: Beaker's tasks.filter has no
    server-side limit (an unknown 'limit' filter key is ignored), so the
    raw results are sliced after fetching. Verified live."""

    @staticmethod
    def _many_tasks(n):
        return [{"id": i, "name": f"/task/{i}", "arches": []} for i in range(n)]

    async def test_default_limit(self, ctx, mock_client):
        mock_client.tasks_filter.return_value = self._many_tasks(300)
        result = await search_tasks(ctx, osmajor="RedHatEnterpriseLinux10")
        # filters must NOT carry a bogus 'limit' key into the XML-RPC call
        call_args = mock_client.tasks_filter.call_args[0][0]
        assert "limit" not in call_args
        assert result.count("/task/") == 50

    async def test_limit_clamped_to_max(self, ctx, mock_client):
        mock_client.tasks_filter.return_value = self._many_tasks(1000)
        result = await search_tasks(ctx, osmajor="RedHatEnterpriseLinux10", limit=100000)
        assert result.count("/task/") == 500

    async def test_limit_minimum_one(self, ctx, mock_client):
        mock_client.tasks_filter.return_value = self._many_tasks(10)
        result = await search_tasks(ctx, osmajor="RedHatEnterpriseLinux10", limit=0)
        assert result.count("/task/") == 1

    async def test_fewer_results_than_limit_untouched(self, ctx, mock_client):
        mock_client.tasks_filter.return_value = self._many_tasks(3)
        result = await search_tasks(ctx, osmajor="RedHatEnterpriseLinux10", limit=50)
        assert result.count("/task/") == 3
