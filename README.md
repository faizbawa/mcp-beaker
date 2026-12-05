# mcp-beaker

![PyPI Version](https://img.shields.io/pypi/v/mcp-beaker)
[![PyPI Downloads](https://static.pepy.tech/badge/mcp-beaker)](https://pepy.tech/projects/mcp-beaker)
[![CI](https://github.com/faizbawa/mcp-beaker/actions/workflows/ci.yml/badge.svg)](https://github.com/faizbawa/mcp-beaker/actions/workflows/ci.yml)
![License](https://img.shields.io/github/license/faizbawa/mcp-beaker)
![Python](https://img.shields.io/pypi/pyversions/mcp-beaker)

MCP server for [Beaker](https://beaker-project.org/) lab automation -- system provisioning, job management, distro discovery, and failure diagnosis.

Works with any Beaker server instance. Built on [FastMCP v4](https://gofastmcp.com/) (speaks the 2026-07-28 MCP protocol revision, negotiates backward to older clients) and designed for use with AI coding assistants (Cursor, Claude Desktop, etc.).

## Features

- **27 tools** covering the full Beaker lifecycle: systems, jobs, distros, tasks
- **Hostname filter**: list or search systems by FQDN substring (e.g. `ampere-mtsnow`), combined with availability presets (`free`/`available`/`all`)
- **Beaker Py3 compatible**: works with both legacy and modernized Beaker REST APIs
- **Flexible auth**: Kerberos (native GSSAPI/SPNEGO or `bkr` CLI fallback) and password (XML-RPC)
- **Job XML validation**: auto-fills missing fields, infers distro families
- **Failure diagnosis**: deep analysis with auto-retry on correctable failures
- **10 documentation topics** exposed as MCP resources
- **2 workflow prompts** for common tasks (reserve system, diagnose job)
- **Generic**: works with any Beaker URL, configurable SSL/CA settings

## Modern MCP features

- **Usage instructions** shipped to every connecting client via the handshake — Beaker-specific agent guidance (auth model, search vs list, job lifecycle, write-gating)
- **Full tool annotations** — all four hints (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`) declared on every tool, so clients can gate destructive calls
- **Tool-list caching hints** (`cache_ttl=300`, private scope; override with `BEAKER_CACHE_TTL`) — caching clients stop re-fetching the tool list every turn
- **Response limiting** on the 8 unbounded-output tools, capped at 200 KB (`BEAKER_MAX_RESPONSE_BYTES`) with an explicit truncation marker; fixed-shape tools keep their advertised output schemas
- **`ToolError` on failures** — clients see `isError=true` with a clean message, never an `"Error: ..."` string or a raw traceback
- **Progress notifications** from `watch_job` on clients that request them; polling is bounded by `max_polls` (default 120)
- **Ask-first auto-retry** in `watch_job`: a correctable failure asks "Resubmit with the known fix?" before submitting anything — MRTR confirmation on 2026-07-28 clients, task input on clients with the tasks extension, elicitation on legacy clients; a decline ends the watch with the analysis report and nothing is resubmitted
- **Tasks extension** (recommended `[tasks]` extra): `watch_job` and `reserve_system` can run as background tasks on supporting clients — long `watch_job` polls no longer block the call, and per-poll progress is observable via `tasks/get`
- **Read-only mode**: `--read-only` / `--enabled-tools` gate the 12 write tools; read tools are never blocked

## Installation

### Container (recommended)

The container image bundles everything -- no host dependencies beyond
`podman` (or `docker`). Kerberos authentication happens inside the container
via `KRB5_PRINCIPAL` and `KRB5_PASSWORD` environment variables.

```bash
# Pull the pre-built image from GHCR
podman pull ghcr.io/faizbawa/mcp-beaker:latest

# Or build locally from the repo
podman build -t mcp-beaker:latest -f Containerfile .
```

### Pip / uvx

**Recommended setup includes the `[tasks]` extra** — it lets `watch_job` and
`reserve_system` run as background tasks on supporting clients, so hours-long
Beaker jobs no longer block the tool call (per-poll progress stays observable
via `tasks/get`). Clients without task support are unaffected; the extra only
adds the capability.

```bash
# Recommended (uv)
pip install uv
uvx mcp-beaker[tasks]

# Recommended (pip)
pip install mcp-beaker[tasks]
mcp-beaker

# With native Kerberos support as well (no bkr CLI needed -- requires krb5-devel on host)
pip install mcp-beaker[tasks,kerberos]

# Minimal install (no background-task support; watches run synchronously)
uvx mcp-beaker

# Local development (with the tasks extra)
uv run --directory /path/to/mcp-beaker --extra tasks mcp-beaker
```

## Configuration

### Cursor / VS Code

Add to your `.cursor/mcp.json` (or `.vscode/mcp.json`):

#### Container (recommended)

```json
{
  "mcpServers": {
    "beaker": {
      "command": "podman",
      "args": [
        "run", "--rm", "-i", "--network=host",
        "-e", "BEAKER_URL=https://beaker.example.com",
        "-e", "KRB5_PRINCIPAL=your-user@YOUR.REALM",
        "-e", "KRB5_PASSWORD=your-kerberos-password",
        "ghcr.io/faizbawa/mcp-beaker:latest"
      ]
    }
  }
}
```

The container runs `kinit` internally -- no volume mounts, no host
dependencies. Use `--network=host` so the container can reach your
Kerberos KDC and Beaker server (especially over VPN).

#### Container with mounted ticket cache (no password in config)

Instead of storing your Kerberos password in `mcp.json`, you can mount
a pre-existing ticket cache from the host:

**Step 1 -- Create a file-based ticket on the host:**

```bash
kinit -c FILE:/tmp/krb5cc_beaker your-user@YOUR.REALM
```

Re-run this whenever the ticket expires (typically every 10 hours).

**Step 2 -- Mount the ticket into the container:**

```json
{
  "mcpServers": {
    "beaker": {
      "command": "podman",
      "args": [
        "run", "--rm", "-i", "--network=host",
        "-v", "/tmp/krb5cc_beaker:/tmp/krb5cc_0:ro,Z",
        "-e", "BEAKER_URL=https://beaker.example.com",
        "ghcr.io/faizbawa/mcp-beaker:latest"
      ]
    }
  }
}
```

The container detects the valid ticket and skips `kinit` entirely.
No `KRB5_PRINCIPAL` or `KRB5_PASSWORD` needed. The `:ro,Z` mount flags
ensure read-only access with proper SELinux labeling.

> **Note:** The host typically uses KCM (D-Bus) for credential storage,
> which containers cannot access. That's why you need `kinit -c FILE:...`
> to create a file-based cache that can be bind-mounted.

**SSL certificates:** Many Beaker servers use internal CA certificates that
are not in the container's default trust store. You have three options:

1. **Disable verification** (simplest, fine on a trusted corporate network):

```json
"-e", "BEAKER_SSL_VERIFY=false",
```

2. **Pass CA cert inline** via `BEAKER_CA_CERT_DATA` (no volume mount needed):

```json
"-e", "BEAKER_CA_CERT_DATA=-----BEGIN CERTIFICATE-----\nMIID...your-ca-cert...\n-----END CERTIFICATE-----",
```

3. **Mount a CA bundle** (single file):

```json
"-v", "/path/to/ca-bundle.crt:/tmp/ca-bundle.crt:ro",
"-e", "BEAKER_CA_CERT=/tmp/ca-bundle.crt",
```

#### Pip / uvx

```json
{
  "mcpServers": {
    "beaker": {
      "command": "uvx",
      "args": ["mcp-beaker[kerberos]"],
      "env": {
        "BEAKER_URL": "https://beaker.example.com",
        "BEAKER_AUTH_METHOD": "kerberos",
        "BEAKER_KERBEROS_BACKEND": "http"
      }
    }
  }
}
```

### Streamable HTTP mode

```bash
uvx mcp-beaker --transport streamable-http --port 8000
```

```json
{
  "mcpServers": {
    "beaker": {
      "url": "http://localhost:8000/mcp",
      "type": "streamableHttp"
    }
  }
}
```

## Environment Variables

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `BEAKER_URL` | Yes | -- | Base URL of your Beaker server |
| `BEAKER_AUTH_METHOD` | No | `kerberos` | `kerberos` or `password` |
| `BEAKER_KERBEROS_BACKEND` | No | `http` | `http` (native SPNEGO) or `bkr` (bkr CLI) |
| `BEAKER_USERNAME` | For password auth | -- | Beaker username |
| `BEAKER_PASSWORD` | For password auth | -- | Beaker password |
| `BEAKER_OWNER` | No | `$USER` | Default owner for job queries |
| `BEAKER_SSL_VERIFY` | No | `true` | Verify SSL certificates |
| `BEAKER_CA_CERT` | No | -- | Path to CA certificate bundle |
| `BEAKER_READ_ONLY` | No | `false` | Block all write tools (set by `--read-only`) |
| `BEAKER_ENABLED_TOOLS` | No | -- | Comma-separated tool allowlist (set by `--enabled-tools`) |
| `BEAKER_CACHE_TTL` | No | `300` | Seconds clients may cache the tool list |
| `BEAKER_MAX_RESPONSE_BYTES` | No | `200000` | Response cap for unbounded-output tools |
| `KRB5_PRINCIPAL` | Container only | -- | Kerberos principal for `kinit` inside container |
| `KRB5_PASSWORD` | Container only | -- | Kerberos password for `kinit` inside container |
| `BEAKER_CA_CERT_DATA` | Container only | -- | PEM-encoded CA certificate written to file at startup |

## CLI Options

```
mcp-beaker [OPTIONS]

Options:
  --transport [stdio|sse|streamable-http]  Transport type (default: stdio)
  --port INTEGER                           Port for HTTP transports (default: 8000)
  --host TEXT                              Host for HTTP transports (default: 0.0.0.0)
  --path TEXT                              Path for streamable-http (default: /mcp)
  --beaker-url TEXT                        Beaker server URL
  --ssl-verify / --no-ssl-verify           Verify SSL certs (default: verify)
  --ca-cert TEXT                           CA certificate bundle path
  --auth-method [kerberos|password]        Authentication method
  --kerberos-backend [http|bkr]            Kerberos backend (default: http)
  --read-only                              Disable all write tools (read tools always allowed)
  --enabled-tools TEXT                     Comma-separated allowlist of write-capable tools
                                           (write tools not listed are blocked; read tools
                                           always available)
  --env-file FILE                          Path to .env file
  -v, --verbose                            Increase verbosity (-v info, -vv debug)
  --version                                Show version
  --help                                   Show this message
```

## Tools

### Read Tools (15)

| Tool | Description |
|------|-------------|
| `list_systems` | List systems by availability (all/available/free) and optional hostname substring |
| `search_systems` | Search systems by hostname, CPU, architecture, memory, pool, and other hardware attributes |
| `get_system_details` | Hardware specs, CPU info, pool membership, ownership, status for a system |
| `get_system_status` | Current condition, reservation, and loan status for a system |
| `get_system_history` | Activity history for a system |
| `get_system_arches` | Supported OS families and architectures |
| `list_jobs` | Filter jobs by owner, status, whiteboard |
| `get_job_status` | Job status with failure diagnosis |
| `get_job_results_xml` | Export job results as XML |
| `get_job_logs` | List log files for a job/recipe/task |
| `list_distro_trees` | Search distros by name, family, arch, tags |
| `list_os_families` | List all known OS families |
| `whoami` | Show authenticated user info |
| `list_lab_controllers` | List all lab controllers |
| `search_tasks` | Search the task library (limit up to 500) |

### Write Tools (12)

| Tool | Description |
|------|-------------|
| `submit_job` | Submit a job from XML (with validation and auto-fill) |
| `clone_job` | Clone and resubmit an existing job |
| `cancel_job` | Cancel a running/queued job |
| `watch_job` | Poll until completion (bounded by `max_polls`, default 120) with failure analysis, auto-retry, and progress notifications |
| `reserve_system` | Manually reserve a system |
| `release_system` | Release a manually reserved system |
| `loan_system` | Grant a loan for a system to a user |
| `return_loan` | Return a current system loan |
| `power_system` | Power on/off/reboot a system |
| `provision_system` | Provision a reserved system with a distro |
| `extend_watchdog` | Extend a running task's watchdog timer |
| `set_job_response` | Ack/nak (waive) a recipe set result |

## Authentication

### Kerberos (recommended)

Ensure you have a valid ticket:

```bash
kinit your-username@YOUR.REALM
```

The server supports two Kerberos backends, controlled by `BEAKER_KERBEROS_BACKEND`:

| Value | Backend | Install |
|-------|---------|---------|
| `http` (default) | **Native GSSAPI/SPNEGO** -- lightweight, pip-installable | `pip install mcp-beaker[kerberos]` |
| `bkr` | **`bkr` CLI** subprocesses -- traditional, requires RPM | `yum install beaker-client` |

Both backends use the same Kerberos ticket from `kinit`.

### Password

Set `BEAKER_AUTH_METHOD=password` along with `BEAKER_USERNAME` and `BEAKER_PASSWORD`. The server authenticates via the XML-RPC `auth.login_password()` method. Note: this requires server-side LDAP to be enabled.

## Architecture

```
src/mcp_beaker/
  __init__.py           # Click CLI entry point
  config.py             # BeakerConfig + ServerSettings dataclasses
  exceptions.py         # Custom exceptions
  client.py             # BeakerClient (XML-RPC + REST, pooled connections)
  instructions.py       # Server-level usage instructions for clients
  models/               # Pydantic response models
  servers/
    __init__.py         # FastMCP server, lifespan, DI helper, response limiting
    helpers.py          # Shared tool-annotation presets + ToolError helper
    systems.py          # System tools (6 read + 6 write)
    jobs.py             # Job tools (4 read + 6 write)
    distros.py          # Distro tools (2 read)
    tasks.py            # Task tools (1 read)
    general.py          # General tools (2 read)
    prompts.py          # Workflow prompt templates
    resources.py        # Beaker documentation resources
  utils/
    xml_validation.py   # Job XML validation/auto-fill
    diagnosis.py        # Failure analysis engine
    formatting.py       # Human-readable formatters
    bkr_cli.py          # bkr CLI helpers
    parsing.py          # ID parsing utilities
```

## Development

```bash
cd mcp-beaker
uv sync --dev
uv run pytest
uv run ruff check src/
```

## License

MIT
