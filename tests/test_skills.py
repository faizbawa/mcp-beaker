"""Tests for the Skills-over-MCP surface (SEP-2640, MCP Skills extension).

The server serves generic Beaker domain knowledge as Agent Skills via
FastMCP's SkillsDirectoryProvider, so skills-aware clients get
progressive disclosure of the domain semantics that otherwise live only
in the always-on instructions.

Content policy: the skills may carry PUBLIC Beaker documentation only
(the kind documented at beaker-project.org) — nothing workspace-,
team-, or deployment-specific. The forbidden-strings test enforces that
policy against future edits.
"""

from __future__ import annotations

import sys
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from fastmcp.skills import SkillsClientExtension
from fastmcp.skills.provider import SkillsDirectoryProvider

import mcp_beaker
from mcp_beaker.servers import mcp

# Resolved from the installed package (not the source tree) so the test
# also exercises the path the provider uses in production.
SKILLS_DIR = Path(mcp_beaker.__file__).resolve().parent / "skills"

EXPECTED_SKILL_NAMES = {
    "beaker-reservations",
    "beaker-system-condition",
    "beaker-job-lifecycle",
}

# Workspace-, team-, or deployment-specific strings that must never
# appear in a skill file (checked case-insensitively).
FORBIDDEN_STRINGS = (
    "kvmautotest",
    "ampere",
    "mtsnow",
    "redhat",
    "rdu",
    "extendtesttime",
    "return2beaker",
)

# Server env for the scripted stdio test. The keys mirror the beaker
# entry of the workspace .mcp.json; the values are inert (the lifespan
# constructs the client but makes no network call at startup).
SERVER_ENV = {
    "BEAKER_URL": "https://beaker.test.example.com",
    "BEAKER_AUTH_METHOD": "password",
    "BEAKER_USERNAME": "testuser",
    "BEAKER_PASSWORD": "testpass",
    "BEAKER_OWNER": "testuser",
    "BEAKER_SSL_VERIFY": "false",
}


def _skill_files() -> list[Path]:
    return sorted(SKILLS_DIR.glob("*/SKILL.md"))


class TestSkillFiles:
    def test_expected_skill_directories_present(self):
        assert {p.parent.name for p in _skill_files()} == EXPECTED_SKILL_NAMES

    def test_skills_directory_ships_inside_the_package(self):
        # The provider resolves the directory relative to the package,
        # so it must live inside it for an installed wheel to serve the
        # skills. Pins the location against refactors.
        for name in EXPECTED_SKILL_NAMES:
            assert (SKILLS_DIR / name / "SKILL.md").is_file()

    async def test_provider_catalog_parses_and_matches(self):
        # Construction itself raises ValueError on any invalid Agent
        # Skills folder (missing/bad frontmatter, name not matching the
        # directory, ...), so a server never starts with skills missing.
        provider = SkillsDirectoryProvider(SKILLS_DIR)
        catalog = await provider.load_skills()
        assert {skill.frontmatter.name for skill in catalog.values()} == (EXPECTED_SKILL_NAMES)
        for rel_path, skill in catalog.items():
            assert rel_path == skill.frontmatter.name
            assert skill.frontmatter.description.strip()

    def test_forbidden_strings_absent(self):
        for path in _skill_files():
            text = path.read_text().lower()
            for forbidden in FORBIDDEN_STRINGS:
                assert forbidden not in text, f"{forbidden!r} found in {path}"

    def test_skills_stay_compact(self):
        # Progressive disclosure only works if the depth stays bounded;
        # the one-liners live in the instructions, not here.
        for path in _skill_files():
            assert len(path.read_text().splitlines()) <= 70, f"{path} grew past 70 lines"


class TestServerWiring:
    def test_skills_directory_provider_registered(self):
        assert any(
            type(provider).__name__ == "SkillsDirectoryProvider" for provider in mcp.providers
        ), "SkillsDirectoryProvider is not registered on the server"

    def test_skills_extension_registered(self):
        # The provider requires the MCP Skills extension; add_provider
        # auto-registers it. The tasks extension is registered iff the
        # [tasks] extra is installed (CI runs the default env without it).
        from mcp_beaker.servers.helpers import TASKS_AVAILABLE

        assert "io.modelcontextprotocol/skills" in mcp._extensions
        if TASKS_AVAILABLE:
            assert "io.modelcontextprotocol/tasks" in mcp._extensions
        else:
            assert "io.modelcontextprotocol/tasks" not in mcp._extensions

    async def test_server_lifespan_starts_with_skills_provider(self, monkeypatch):
        monkeypatch.setenv("BEAKER_URL", "https://beaker.test.example.com")
        async with mcp._lifespan_manager():
            pass


class TestScriptedClient:
    async def test_stdio_client_lists_and_reads_skills(self, tmp_path):
        """End-to-end over stdio: a fresh server process serves the three
        skills through the MCP Skills extension wire surface, and a
        skills-aware client can list them and read one with digest
        verification."""
        transport = StdioTransport(
            command=sys.executable,
            args=["-c", "from mcp_beaker import main; main()"],
            env=SERVER_ENV,
            keep_alive=False,
            log_file=tmp_path / "server.log",
        )
        async with Client(transport, extensions=[SkillsClientExtension()]) as client:
            skills = await client.list_skills()
            names = {skill.frontmatter.name for skill in skills}
            assert EXPECTED_SKILL_NAMES <= names

            entry = next(
                skill for skill in skills if skill.frontmatter.name == "beaker-reservations"
            )
            skill = await client.read_skill(entry.uri)
            content = skill.files["SKILL.md"].decode()
            assert "reservesys" in content
            assert "RESERVETIME" in content
            for forbidden in FORBIDDEN_STRINGS:
                assert forbidden not in content.lower()
