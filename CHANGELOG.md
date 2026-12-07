# Changelog

All notable changes to this project will be documented in this file.

## [0.8.1] - Unreleased

### Changed

- **`watch_job` now reports a held reservation as success.** A reservation job (`/distribution/install` + `/distribution/reservesys`) stays un-Finished for the entire hold, so the watch used to poll until `max_polls` and end with "did not finish within N polls" — reading as failure while the machine sat there successfully reserved (observed live twice: J:1200580468 recipe Running, J:1200587253 recipe Waiting). The poll loop now detects the hold (job not finished; recipe Running or Waiting; reservesys task Running with result Pass; install task, if present, Completed with result Pass — all from the job JSON it already fetches) and stops on the first poll where the state holds, returning the normal success report plus a reservation section: the held system's FQDN and recipe ID, the remaining hold time (from the results XML, best-effort), and pointers to `get_job_status` / `extend_watchdog` / release. Normal test jobs (no reservesys task) and failed reservations (install failed, reservesys result not Pass) behave exactly as before.

### Docs

- Reservation-state guidance now covers the Waiting recipe-level display variant: a held reservation may show the recipe as Running OR Waiting (Waiting = scheduler has nothing left to do; the recipe is parked in the hold). Judge by the reservesys task's own status and result, not the recipe-level label. Learned from a live reservation (J:1200587253).

## [0.8.0] - 2026-12-05

### Changed (full-surface live validation)

- **`watch_job` resubmission is now opt-in via `auto_retry=True` (default False).** Full-surface live testing verified the server-side fail-closed confirmation works (decline/unanswered/refused all end with nothing submitted, via a neutral client) — but the Claude Code client **auto-accepts the confirmation channel itself**, silently resubmitting despite the guard. Client-mediated consent cannot be enforced server-side, so resubmission now requires an explicit, auditable argument. With `auto_retry=True`, each retry cycle still asks for confirmation on supporting clients; the default ends the watch with the analysis, the suggested fix, and nothing submitted.
- `submit_job` raises `ToolError` for structural XML validation failures (was a success-shaped return string, hiding failures from clients that check `isError`).

### Fixed (live validation)

- **`watch_job` auto-retry could resubmit with no confirmation at all** (fail-open,
  live incident: a corrected job J:1200580179 was resubmitted unconfirmed). The
  observed chain: the MRTR answer leg failed at the protocol layer ("Invalid or
  expired requestState" — the mcp SDK's requestState boundary rejecting the
  client's echoed state token, e.g. after the 600s TTL), and the client's retry
  then re-sent the affirmative `inputResponses` without the state.
  `ask_confirmation` honored any affirmative on the channel regardless of
  whether the state it answered had validated, and `_load_watch_state` treated
  missing/corrupt state as "just re-derive everything" — so the stale answer
  authorized the resubmit. The retry gate is now fail-closed: an affirmative
  whose `request_state` did not validate ends the watch with the analysis
  report and nothing is resubmitted; any exception from the confirmation
  machinery (guard or elicit) ends the watch the same way instead of
  propagating; and one affirmative authorizes exactly one resubmission —
  each retry cycle asks again (`ask_confirmation` gained
  `ignore_responses=` for that). `ctx.input_responses` is also read
  defensively now (a malformed wire payload makes the property raise).
  The failure-analysis text no longer claims the fix "will be resubmitted
  automatically".

- **Task-mode tools crashed on lifespan access** — `beaker_client`/`beaker_settings` read `ctx.request_context.lifespan_context`, which is `None` inside a background task worker (no wire request). They now fall back to the server-cached lifespan result via the `ctx.lifespan_context` property. Found by the first live task-mode `reserve_system` call.
- **`search_tasks` limit was ignored** — Beaker's `tasks.filter` XML-RPC method has no server-side limit (an unknown `limit` filter key is silently ignored), so a broad `osmajor` query returned the entire task library (24,372 tasks, riding the ~200KB byte cap). The limit is now applied client-side after fetching; the filters dict no longer carries a bogus key.
- **`get_system_history` `since` parameter raised an XML-RPC fault** — the string was passed unmarshaled; it is now converted to `xmlrpc.client.DateTime` as Beaker requires.
- **Concurrent XML-RPC calls corrupted the shared transport** — http.client-based transports are not thread-safe; parallel tool calls (each dispatched via `to_thread`) interleaved on one connection, surfacing as "Idle"/"Request-sent" connection errors (observed independently by two live-test agents). XML-RPC transactions and proxy replacement are now serialized by a lock held only inside worker threads.

### Added
- **Skills over MCP (SEP-2640, `io.modelcontextprotocol/skills`).** The
  server now serves generic Beaker domain knowledge as Agent Skills via
  FastMCP's `SkillsDirectoryProvider`, so skills-aware clients get
  progressive disclosure of the domain semantics that previously lived
  only in the always-on instructions. Three skills ship in the package
  (`src/mcp_beaker/skills/`, included in the wheel): `beaker-reservations`
  (job-based and manual reservation, the Running-is-success semantics of
  a reservesys hold, watchdog extension), `beaker-system-condition` (the
  condition field as scheduler eligibility, loan vs reservation), and
  `beaker-job-lifecycle` (submit/watch/diagnose/cancel/clone, the
  watchdog). Content policy: skills carry **public Beaker documentation
  only** — nothing workspace-, team-, or deployment-specific — and a test
  enforces the forbidden-strings list against future edits. The
  instructions and `beaker://docs` resources are unchanged (the skills
  are an additional surface: one-liners stay in the instructions so they
  are in context before an agent's first call; the skills carry the
  depth). The provider scans the directory once at startup; set
  `BEAKER_SKILLS_RELOAD=1` to re-scan per request while editing.
- Optional `[tasks]` extra (MCP Tasks extension,
  `io.modelcontextprotocol/tasks`): `watch_job` and `reserve_system` are
  task-enabled, so clients that support the extension can run them as
  background tasks instead of blocking the call — `watch_job` polls can run
  for an hour. Without the extra installed both tools simply run
  synchronously as before (`uv sync --extra tasks` / `pip install
  mcp-beaker[tasks]` to enable). Per-poll `watch_job` progress stays
  observable on the task path via `tasks/get`.
- `watch_job`'s auto-retry is now ask-first instead of a blind resubmit:
  when a failure has a correctable fix and retries remain, the tool asks
  "Resubmit with the known fix?" before submitting anything. On 2026-07-28
  (MRTR) clients this is a mid-task `InputRequiredResult` the client must
  answer and re-invoke with; on task-mode clients the question parks the
  task in `input_required` until answered via `tasks/update`; legacy
  clients get an inline elicitation round-trip. A declined or unanswered
  confirmation ends the watch with the full analysis report and nothing is
  resubmitted. The watch state (report so far, failed job, corrected XML)
  travels in `InputRequiredResult.request_state`, so the resumed call goes
  straight to the retry decision instead of re-polling the diagnosed job.

### Changed
- Upgrade FastMCP from 3.x to 4.2.6 (mcp SDK 2.3.0). FastMCP 4 speaks the
  2026-07-28 MCP protocol revision and negotiates backward to older clients,
  so Claude Desktop / Cursor / Claude Code connections keep working
  unchanged. The Python floor is unchanged (`>=3.11`) and no
  application-code changes were required for the upgrade itself.
- Tools now raise `ToolError` instead of returning `"Error: ..."` strings, so
  clients see `isError=true` with a clean message (never a raw traceback).
  The per-module `_error()` helpers were replaced by one shared helper in
  `mcp_beaker.servers.helpers`.
- Every tool now declares all four MCP annotation hints (readOnlyHint,
  destructiveHint, idempotentHint, openWorldHint) via shared presets
  (`READ_ONLY` / `DESTRUCTIVE` / etc.) — the MCP spec defaults
  destructiveHint=true when a hint is absent. Read tools are `READ_ONLY`;
  mutating tools are `DESTRUCTIVE`; `watch_job` is annotated `MUTATING`:
  its auto-retry path can resubmit jobs, so a `readOnlyHint=true` would
  wrongly let clients skip confirmation for a mutating call, but
  watching/diagnosing is its primary purpose so it is not `DESTRUCTIVE`
  either. It stays write-gated at runtime regardless of the annotation.
- Server-level usage instructions (`instructions=` in the MCP handshake):
  concise Beaker-specific agent guidance — auth model, search vs list,
  job lifecycle, reservation workflow, write-gating and output-cap
  behavior.
- Tool-list caching hints: the server advertises `cache_ttl=300` /
  `cache_scope='private'` (2026-07-28 protocol; env-overridable via
  `BEAKER_CACHE_TTL`), so caching clients stop re-fetching the tool list
  on every turn.
- HTTP layer consolidated: the three `rest_*_json` methods shared ~90
  triplicated lines (cookie assembly, login-redirect detection, error
  mapping); they now all delegate to one `_request()` helper on a single
  pooled `httpx.AsyncClient` (created lazily, closed in the lifespan
  teardown via `client.aclose()`), so REST calls reuse TCP/TLS
  connections instead of building a fresh client per call. Per-call
  timeouts are preserved.
- REST calls now honor `Retry-After` on HTTP 429: the wait is capped at
  30 seconds and the request is retried up to 2 times before raising the
  mapped error (a `BeakerConnectionError` explaining the rate limit).
- Fixed event-loop blocking in the re-auth path: `_reauth()` ran the
  synchronous XML-RPC login / SPNEGO HTTP exchange directly on the event
  loop after a stale connection; both now run via `asyncio.to_thread`,
  matching `_ensure_xmlrpc_auth` / `_ensure_rest_auth`.
- Output caps on unbounded results: `search_tasks` takes a `limit`
  parameter (default 50, hard max 500) and `list_systems` caps results at
  200 (previously `limit=0` requested page_size=10000). On top of the
  per-tool caps, `ResponseLimitingMiddleware` caps output of the
  unbounded-output tools (`search_tasks`, `list_systems`,
  `search_systems`, `list_distro_trees`, `list_jobs`,
  `get_job_results_xml`, `get_job_logs`, `get_system_history`) at
  200,000 bytes (env-overridable via `BEAKER_MAX_RESPONSE_BYTES`), with
  an explicit truncation marker. Fixed-shape tools are deliberately left
  unlimited so they keep their advertised output schemas.
- Added `AGENTS.md` at the repo root (commands, architecture, invariants,
  known gotchas) on the mcp-remote-ssh model.

### Fixed
- **Security: the `--read-only` / `--enabled-tools` CLI flags were no-ops.**
  The flags wrote `BEAKER_READ_ONLY` / `BEAKER_ENABLED_TOOLS` env vars that
  nothing read. The lifespan now loads them into `ServerSettings`
  (`ServerSettings.from_env()`) and every mutating tool calls
  `check_write_allowed()` first, raising `ToolError` when blocked:
  `reserve_system`, `release_system`, `power_system`, `loan_system`,
  `return_loan`, `provision_system`, `submit_job`, `clone_job`, `cancel_job`,
  `watch_job`, `extend_watchdog`, `set_job_response`. Read tools are never
  blocked by the allowlist.
- **Security: `fqdn` was interpolated unquoted into REST URL paths**,
  allowing path injection. `fqdn` is now `urllib.parse.quote(fqdn, safe='')`-escaped
  in `client.py` loan grant/return/status calls and `get_system_details`.
- `watch_job` no longer polls forever: a `max_polls` parameter (default 120,
  bounding the watch to `max_polls * poll_interval` seconds) stops the loop
  with a clear message, and per-poll progress is reported to clients that
  request progress notifications via the injected `Progress` dependency.
- Re-authenticate once when XML-RPC returns `IdentityFailure` / `403 Anonymous`
  after a stale `beaker_auth_token`. Beaker cookies expire after 6 hours and
  the client previously kept `_authenticated=True`, so `whoami` / `submit_job`
  failed until the MCP process was restarted.
- REST session auth no longer uses httpx's deprecated per-request `cookies=`
  (15 DeprecationWarnings in the test run under httpx 0.28): the
  `beaker_auth_token` is sent as an explicit `Cookie:` request header built
  per request, and the shared client's cookie jar is cleared before every
  request so a stale `Set-Cookie` can never be replayed — e.g. after the
  session is cleared while XML-RPC re-auth is pending, or under the `bkr`
  backend where REST calls must stay anonymous.
- `Retry-After` parsing hardened: HTTP-dates without a timezone (asctime
  format) parse to a naive datetime and previously raised a `TypeError`
  that escaped the mapped error handling — they are now treated as UTC.
  Non-finite (`nan`/`inf`) and zero/negative waits, which made
  `asyncio.sleep` return immediately (failing open), now fall back to the
  1-second default.
- Login-redirect detection now matches the response URL's *path*
  (`/login`) instead of substring-matching the whole URL, so a Beaker
  host whose name merely contains "login" (e.g. `loginnode01.example.com`)
  is no longer mistaken for an authentication redirect.
- `--enabled-tools` help text no longer overpromises: the allowlist
  restricts write-capable tools only; read tools are always available.

### Notes

- The `[tasks]` extra is now the recommended setup (README and container image include it): it unblocks hours-long `watch_job` / `reserve_system` as background tasks on supporting clients. Clients without task support are unaffected.

## [0.7.1] - 2026-08-19

### Added
- `hostname` filter on `list_systems` and `search_systems` — substring match on system FQDN (`System/Name`). Combines with availability presets (`free`/`available`/`all`) on `list_systems`. Wildcards (`%`) are optional; match is always `contains`.

## [0.6.1] - 2026-07-15

### Fixed
- `kinit` password prompt leaking to stdout, breaking MCP stdio transport (Cursor, Claude Desktop)
- Suppress both stdout and stderr from `kinit` in entrypoint (`>/dev/null 2>&1`)
- Add `udp_preference_limit = 0` to container `krb5.conf` to force TCP for Kerberos, preventing silent failures in networks that drop UDP KDC packets

### Added
- Mounted ticket cache auth method -- mount a host `kinit -c FILE:...` ccache into the container, no password in config needed
- Entrypoint checks `klist -s` before attempting `kinit`, skipping it when a valid ticket is already present
- README documentation for the mounted ticket cache workflow

## [0.5.0] - 2026-06-29

### Added
- `search_systems` tool — search Beaker systems by CPU vendor, model, family, architecture, memory, pool, and other hardware attributes
- `_build_search_params` helper to map filter dicts to Beaker's `systemsearch-N.*` query parameters
- Support for comparison operators (`>=`, `<=`) in numeric filters (cores, memory)
- 11 new tests covering search parameter building, CPU/pool/arch/memory searches, edge cases

## [0.4.0] - 2026-06-29

### Added
- CPU details in `get_system_details` output: vendor, model name, family, model, stepping, speed, processors, cores, sockets, hyper-threading, and CPU flags
- Pool membership in `get_system_details` output: list of Beaker pool names the system belongs to
- 12 new fields on `SystemInfo` model matching the Beaker REST API contract
- Test assertions for all new CPU and pool fields

### Fixed
- Test mock data now uses correct `arches` field name (was `arch`, silently ignored by Pydantic)

### Contributors
- @tasharma1

## [0.3.1] - 2026-04-28

### Fixed
- REST POST/PATCH calls (`loan_system`, `return_loan`) now trigger SPNEGO authentication before making the request, fixing 401 errors when using the `http` Kerberos backend

## [0.3.0] - 2026-04-28

### Added
- `loan_system` tool -- grant a loan for a Beaker system to a specific user (or yourself)
- `return_loan` tool -- return the current loan on a Beaker system
- `BeakerClient.systems_loan_grant()` and `systems_loan_return()` convenience methods
- REST API support: `POST /systems/<fqdn>/loans/` and `PATCH /systems/<fqdn>/loans/+current`
- `bkr loan-grant` and `bkr loan-return` CLI wrappers in `bkr_cli.py`
- `rest_post_json()` and `rest_patch_json()` HTTP helpers on `BeakerClient`
- 8 new tests for loan tools (recipient, self-loan, comment, error handling)

## [0.2.3] - 2026-03-23

### Added
- Generic cross-platform container support -- zero volume mounts required
- `entrypoint.sh` runs `kinit` inside the container from `KRB5_PRINCIPAL` and `KRB5_PASSWORD` env vars
- Built-in DNS-discovery `krb5.conf` -- no host Kerberos config needed
- Keytab support: mount a `.keytab` file to `/etc/krb5.keytab` for passwordless auth

### Changed
- Container config simplified from 6 volume mounts to zero
- Updated README, example configs, and CHANGELOG for generic container usage

## [0.2.1] - 2026-03-23

### Added
- Pre-built container image on GHCR (`ghcr.io/faizbawa/mcp-beaker`)
- GitHub Actions workflow to publish container image on every release
- Multi-stage Containerfile to strip compiler toolchain from final image

## [0.2.0] - 2026-03-23

### Added
- Native GSSAPI/SPNEGO Kerberos authentication -- no `bkr` CLI required
- `BEAKER_KERBEROS_BACKEND` env var (`http` default, `bkr` fallback)
- `--kerberos-backend` CLI option
- `gssapi` as optional dependency (`pip install mcp-beaker[kerberos]`)
- Session cookie injection into REST API calls for authenticated endpoints
- 17 new unit tests for auth strategies (SPNEGO, bkr routing, cookie injection)
- `Containerfile` for building a batteries-included OCI image (`podman`/`docker`)
- Pre-built container image published to `ghcr.io/faizbawa/mcp-beaker` on every release
- Multi-stage build to strip compiler toolchain from final image
- Container documentation with KCM Kerberos ticket forwarding via volume mounts

### Changed
- `_use_bkr` routing now driven by `kerberos_backend` config instead of auto-detection
- Job submission in `servers/jobs.py` uses `client._use_bkr` instead of standalone `is_bkr_available()`
- XML-RPC connection retry re-authenticates using the correct backend

## [0.1.1] - 2026-03-12

### Added
- 102 unit tests covering all 23 MCP tools
- CI workflow (Python 3.11, 3.12, 3.13)
- Publish workflow with PyPI trusted publishing
- LICENSE file (MIT)
- README badges (PyPI version, downloads, CI, license, Python versions)
- CONTRIBUTING.md, CHANGELOG.md
- GitHub issue and PR templates

### Fixed
- Pydantic model validation for nullable fields from Beaker REST API
- Integer-to-string coercion for job/recipe/task IDs
- Stale XML-RPC connection handling with automatic retry
- `list_jobs` fallback to job ID list when REST detail fetch fails
- XML-RPC `DateTime` object stringification in `get_system_history`
- `systems_get_osmajor_arches` routed through authenticated XML-RPC

## [0.1.0] - 2026-03-12

### Added
- Initial release with 23 MCP tools (13 read, 10 write)
- Dual authentication: Kerberos (via `bkr` CLI) and password (via XML-RPC)
- Job XML validation with auto-fill for missing fields
- Failure diagnosis engine with auto-retry
- 10 documentation topics as MCP resources
- 2 workflow prompts (reserve system, diagnose job)
- CLI with stdio, SSE, and streamable-http transport support
