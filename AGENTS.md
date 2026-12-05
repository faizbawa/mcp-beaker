# AGENTS.md

Instructions for AI coding agents working on **mcp-beaker** — an MCP server
(Python, FastMCP 4 / mcp SDK 2) exposing the Beaker lab (XML-RPC + REST) to
AI agents: system search/reservation, job submission and diagnosis.

## Commands

Package manager is **uv — never pip**.

```bash
uv sync --dev                     # set up the venv
uv run pytest tests/ -q           # full suite (all must pass)
uv run ruff check src/ tests/     # lint
uv run ruff format --check src/ tests/
uv run mypy src/                  # type check
```

Baselines (do not fix inside an unrelated change, do not add to them):
mypy has a ~30-error pre-existing baseline; ruff has 3 pre-existing
findings in `tests/test_tools_systems.py`; several files carry
`ruff format` drift (the repo uses a deliberate trailing-comma "hug"
style) — only format files you newly touch.

To smoke-test the server the way a real MCP client sees it (FastMCP 4's
StdioTransport runs with a minimal env, so pass `BEAKER_URL` explicitly):

```bash
BEAKER_URL=https://beaker.example.com uv run python -c "
import asyncio
from fastmcp import Client
from fastmcp.client.transports import StdioTransport
async def main():
    async with Client(StdioTransport('.venv/bin/mcp-beaker', [])) as c:
        tools = await c.list_tools()
        print(len(tools), c.instructions)
asyncio.run(main())
"
```

## Architecture

```
src/mcp_beaker/
├── __init__.py            # entrypoint / CLI (stdio + http transports)
├── client.py              # BeakerClient: XML-RPC (CookieTransport) +
│                          #   REST (shared pooled httpx.AsyncClient via
│                          #   _request(): session-cookie header,
│                          #   login-redirect detect, 404/401/403 mapping,
│                          #   429 Retry-After retry)
├── config.py              # BeakerConfig / ServerSettings from env
├── instructions.py        # server-level usage instructions (MCP handshake)
├── exceptions.py          # BeakerError hierarchy
└── servers/
    ├── __init__.py        # the FastMCP instance: lifespan, cache_ttl,
    │                      #   ResponseLimitingMiddleware (scoped),
    │                      #   check_write_allowed()
    ├── helpers.py         # SHARED FACILITIES — use these, don't reinvent:
    │                      #   annotation presets (READ_ONLY/MUTATING/
    │                      #   DESTRUCTIVE/OPEN_WORLD/IDEMPOTENT),
    │                      #   tool_error()
    ├── general.py         # whoami, list_lab_controllers
    ├── systems.py         # system search/details/reserve/loan/power
    ├── jobs.py            # job submit/watch/logs/results
    ├── distros.py         # distro tree / OS family lookup
    ├── tasks.py           # task library search
    ├── prompts.py         # reserve_system, diagnose_beaker_job prompts
    └── resources.py       # static Beaker docs resources
```

## Invariants — never regress these

1. **Every mutating tool must be gated with `check_write_allowed(ctx,
   tool_name)` as its first action** (read-only mode / enabled-tools
   allowlist). Enforced by `tests/test_write_gating.py`.
2. **Every tool must carry full annotations** via the shared presets in
   `servers/helpers.py` — the MCP spec defaults destructiveHint=true when
   absent. Enforced by `tests/test_tool_annotations.py`.
3. **Tools raise `ToolError` (via `tool_error()`), never return
   `"Error: ..."` strings** — clients must see `isError=true`. Enforced by
   tests.
4. **`fqdn` is quote-escaped (`quote(fqdn, safe='')`) in every REST URL
   path** — path injection guard.
5. The XML-RPC auth routines (`_ensure_password_auth`,
   `_ensure_spnego_auth`) are synchronous and must only ever be dispatched
   via `asyncio.to_thread` (`_ensure_xmlrpc_auth`, `_ensure_rest_auth`,
   `_reauth`) so the event loop is never blocked.
6. REST calls go through the shared pooled client (`_get_http_client()`,
   closed in the lifespan teardown via `client.aclose()`); the
   `beaker_auth_token` session cookie is sent as an explicit
   `Cookie:` request header assembled per request in `_request()`
   (re-auth rotates the token, and anonymous calls — e.g. under the
   `bkr` backend — must send none). Never pass per-request `cookies=`
   (deprecated in httpx 0.28) and never rely on the shared client's
   cookie jar: `_request()` clears the jar before every attempt so a
   stale Set-Cookie can never be replayed.

## Known gotchas

- FastMCP 4 StdioTransport boots with a minimal env — smoke tests must
  pass `BEAKER_URL` (and any auth env) explicitly.
- `fastmcp` 4.2+ is a meta-package over `fastmcp-slim`; both install into
  the same `fastmcp/` directory. If you see
  `ImportError: cannot import name 'FastMCP' from 'fastmcp' (unknown
  location)`, the venv is half-installed — fix with
  `uv sync --reinstall-package fastmcp --reinstall-package fastmcp-slim`.
- FastMCP's `Progress` raises `AssertionError` on `.set_total()` when no
  progress callback is wired — guard with `progress._impl is not None`
  (see `watch_job`).
- `ResponseLimitingMiddleware` nulls a limited tool's advertised
  `outputSchema`, so it is SCOPED to `UNBOUNDED_OUTPUT_TOOLS` in
  `servers/__init__.py`. Tools there return formatted strings with no
  schema to lose; fixed-shape tools stay out of the list.
- Beaker session cookies expire after ~6h. The client re-authenticates on
  `IdentityFailure`/anonymous faults, but if auth errors loop, restart the
  server process.
- Rate limiting: `_request()` retries HTTP 429 honoring `Retry-After`
  (capped at 30s, max 2 retries) before raising a mapped
  `BeakerConnectionError`.

## Git / release rules

- Local commits only on `upgrade/fastmcp-4` unless told otherwise; never
  push to a remote without the owner's explicit say-so.
- Version lives in `pyproject.toml` with a matching `CHANGELOG.md` entry
  (top entry per release, currently `[0.8.0] - Unreleased`).
