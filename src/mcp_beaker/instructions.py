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
   Correctable failures end the watch with a suggested fix (nothing is
   resubmitted unless you pass `auto_retry=True`, and each retry still
   asks for confirmation). Held reservations are reported as success:
   when the watch detects the hold (install passed, reservesys task
   Running with result Pass), it stops and returns a report naming the
   reserved system and the remaining hold time.
4. `get_job_logs` for log URLs and `get_job_results_xml` for the
   results XML when diagnosing failures; `cancel_job` / `clone_job` /
   `set_job_response` to manage the job afterwards.

## Reservations and system condition
The **condition** field governs scheduler eligibility, not reservation
rights: **Automated** = the scheduler may run jobs against the system
(the default pool state); **Manual** = deliberately excluded from
scheduling so a person can work on it job-free.

Ways to hold a machine:
- **Job-based (Automated systems — the usual path)**: submit a job with
  `/distribution/install` + `/distribution/reservesys` and let the
  scheduler auto-pick a matching free system. The recipe holds the
  machine for RESERVETIME (default 356400s = 99h).
- **Manual reservation**: `reserve_system` requires condition=Manual
  (upstream docs); on this Beaker instance an Automated system can also
  be manually reserved if you **loan it first** — the error says so.
- **Loan** (`loan_system`) is a temporary permission grant, not a
  reservation: the recipient may reserve/provision/schedule even without
  normal access, and only recipient + owner may use the system while
  loaned. Reservation claims a machine you can already use; a loan
  grants the right. Typical flow: loan -> reserve -> work -> release ->
  `return_loan`.

**A reservesys job stays Running while it holds the machine — that IS
the success state.** The job only reaches Finished when the reservation
is released or expires, so do not wait for job-Finished on reservation
jobs: after `/distribution/install` completes, treat the reservesys
task Running with result Pass as success. The recipe-level status may
display as either Running or Waiting while held — Waiting means the
scheduler has nothing left to do (the recipe is parked in the hold);
what matters is the reservesys task's own status and result, not the
recipe-level label. `watch_job` detects this hold and reports the
reservation as success (naming the system and the remaining hold
time); afterwards use `get_job_status` to check the hold and
`extend_watchdog` to extend it.
- `provision_system` (distro tree ID) reinstalls a system you hold;
  `release_system` frees it; `power_system` and `extend_watchdog`
  operate on systems/recipes you already hold.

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
