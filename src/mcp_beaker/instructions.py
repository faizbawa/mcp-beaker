"""Server-level usage instructions for AI agents working WITH this MCP server
(its Beaker tools), shipped to every connecting client via the MCP handshake."""

USAGE_INSTRUCTIONS = """\
# Beaker lab automation

These tools drive the Beaker test lab: hardware inventory, reservations,
distros, and test jobs.

## Session and auth
- Auth is Kerberos by default (negotiated server-side from the
  environment; no credentials are passed through tool calls). Call
  `whoami` first to verify the session works.
- Beaker session cookies expire after ~6 hours. XML-RPC calls re-authenticate
  automatically when Beaker reports an anonymous session; pure-REST flows do
  not — if auth errors persist across calls, restart the server.

## Finding hardware
- `search_systems` for hardware-attribute queries (CPU vendor/model,
  arch, memory, pool, owner), which map to Beaker `advancedsearch`
  syntax; `list_systems` for availability presets (`available` / `free`
  / `all`) via REST query parameters — only its `hostname` filter uses
  `advancedsearch`. Both are capped — narrow filters beat dumping
  inventory.
- `get_system_details` / `get_system_status` / `get_system_arches` for a
  single FQDN; `get_system_history` for past usage.

## Job lifecycle
1. `list_distro_trees` to pick a distro (name patterns support SQL `%`
   wildcards), `search_tasks` to find task names.
2. `submit_job` with Beaker job XML (see the `reserve_system` and
   `diagnose_beaker_job` prompts for ready-made templates).
3. `watch_job` to wait for completion — pass `max_polls` so it cannot
   poll forever; progress updates flow to clients that request them.
4. `get_job_logs` for log URLs and `get_job_results_xml` for the
   results XML when diagnosing failures; `cancel_job` / `clone_job` /
   `set_job_response` to manage the job afterwards.

## Reservations
- `reserve_system` (FQDN) -> `provision_system` (distro tree ID) ->
  work on the host -> `release_system`. `loan_system` / `return_loan`
  take a system out of the automated pool without provisioning.
- `power_system` and `extend_watchdog` operate on systems/recipes you
  already hold.

## Read-only mode
Destructive tools (reserve/release/power/provision/loan/submit/cancel/
clone/watch/extend/set_response) are gated: the server may run in
read-only mode or with a tool allowlist. If blocked, the ToolError says
so — do not retry, ask the operator to change server settings.

## Output caps
Large list/XML tools truncate at a byte cap rather than flooding your
context. Filter server-side (narrower `search_systems` criteria, smaller
`limit`) instead of pulling huge listings and grepping locally.
"""
