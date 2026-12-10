# Doze: MCP on demand

A small local gateway that starts MCP servers **when their tools, resources or prompts are used**, rather than when an AI client starts. Use one stdio frontend per client and one lightweight broker per OS/user/configuration. Python 3.12+; official MCP Python SDK 1.30.0. See [tested server compatibility](COMPATIBILITY.md).

## What it saves

Measured on the author's machine (WSL2 Ubuntu) with 13 configured servers: 11 local stdio servers and 2 remote ones.

| One client session | Without Doze | With Doze, idle | With Doze, 2 servers in use |
|---|---|---|---|
| Memory used by MCP processes | 975 MB | 103 MB | 478 MB |
| Processes | 13 | 1 | 8 |
| Time until tools are available | 3.4 s | 0.7 s | n/a |

| Three client sessions | Without Doze | With Doze, idle | With Doze, 2 servers in use |
|---|---|---|---|
| Memory used by MCP processes | 2,840 MB | 312 MB | 688 MB |
| Processes | 39 | 3 | 10 |
| Time until tools are available | 10.3 s | 1.9 s | n/a |

The cost is a wait on the first call to a sleeping server: 1.5 s for Serena and 0.4 s for n8n here, then about 0.1 s for a repeat call.

How to read these numbers:

- Memory is proportional set size (PSS) summed over each process tree, taken a few seconds after the tool list was returned. "In use" means one session had called one Serena tool and one n8n tool.
- Each figure is a single run, not an average.
- Each Doze frontend costs about 100 MB by itself. With only one or two light servers, Doze can use more memory than it saves.
- Memory in use depends on which servers are awake; a heavy server narrows the gap while it runs.
- One of the local servers launches a process on the Windows side, which is not counted in either column.

```text
Codex -------- stdio frontend --+
Claude Code -- stdio frontend --+-- authenticated loopback broker
Antigravity -- stdio frontend --+          |
                               first tool call starts upstream
                                         |
                               GitHub / Context7 / Serena
                               idle timeout closes connections
```

## Install and run

```sh
git clone https://github.com/June74/doze.git
cd doze
uv sync --locked
uv run doze init --config /absolute/path/config.json --workspace /your/project
# Edit config.json to add your trusted server commands; see examples/config.json.
uv run doze prime --config /absolute/path/config.json --workspace /your/project
uv run doze serve --config /absolute/path/config.json --workspace /your/project
```

`prime` deliberately connects to enabled servers once, saves their tool schemas, resource/template and prompt definitions, and server instructions, then closes them. Run it for each workspace, after changing configuration, or after an upstream definition changes. `serve` reads that catalog without connecting to upstreams or starting the broker. A missing catalog fails with instructions to prime it; discovery does not silently launch servers during agent startup.

For client configuration, prefer the installed executable at an absolute path, e.g. `/home/you/doze/.venv/bin/doze`, instead of `uv run`. This avoids dependency resolution at client startup. Keep the checkout/virtual environment available while clients use it.

```sh
doze status --config /absolute/path/config.json
doze stop --config /absolute/path/config.json
```

The broker starts on the first call, remains as a small idle process, and stops only with `stop` or OS shutdown. Upstream processes/connections close after 300 idle seconds by default. Session-isolated connections also close when their frontend exits cleanly. Abrupt client death is covered by idle eviction. Idle time never includes an active call. No tool call is automatically retried, including after a disconnect, crash, or timeout: an interrupted write may already have happened.

## Clients

Replace existing direct MCP definitions with **one** gateway definition. Keep the originals in a private backup/profile, otherwise clients will still start those servers directly. All clients should use the same absolute config, state directory, and canonical workspace to share a broker. Restart/reconnect clients after configuration changes.

Codex (`config.toml`):

```toml
[mcp_servers.doze]
command = "/home/you/doze/.venv/bin/doze"
args = ["serve", "--config", "/home/you/.config/doze/config.json", "--workspace", "/home/you/project"]
```

Claude Code / Antigravity (`mcpServers` in the client's MCP JSON configuration):

```json
{
  "mcpServers": {
    "doze": {
      "command": "/home/you/doze/.venv/bin/doze",
      "args": ["serve", "--config", "/home/you/.config/doze/config.json", "--workspace", "/home/you/project"]
    }
  }
}
```

For Windows clients using WSL servers, set `command` to `C:\\Windows\\System32\\wsl.exe` and use args:

```json
["-d", "Ubuntu", "--", "/home/you/doze/.venv/bin/doze", "serve", "--config", "/home/you/.config/doze/config.json", "--workspace", "/home/you/project"]
```

This shares the **WSL** broker with Linux clients. Native Windows frontends otherwise use a separate Windows broker and require Windows executables/paths. Do not reuse a Linux virtual environment on Windows.

Native Windows AI clients often place stdio servers in a Windows job that kills
all descendants on exit. A broker cannot safely outlive that job. In this case
the gateway refuses automatic startup: run `doze broker --config ...`
in a separate terminal first (keep it running), then start your client. No upstream
servers launch until a tool call. The WSL configuration above supports automatic
broker startup and is recommended for Windows clients working on WSL projects.

## Configuration

See [examples/config.json](examples/config.json). `command`/`args` are executed directly, without a shell. Pin upstream versions in your own config; example commands require the relevant tools/authentication to already be installed. No API tokens or subscription credentials are bundled or obtained automatically.

| Field | Meaning |
|---|---|
| `version` | Must be `1` |
| `allowed_workspaces` | Existing trusted directories; descendants accepted after resolving symlinks |
| `servers.<id>.enabled` | Defaults to `true`; disabled definitions stay on disk |
| `transport` | `stdio` (default) or Streamable HTTP `http` |
| `command`, `args`, `cwd`, `env` | Stdio launch; default cwd is the selected workspace |
| `url`, `headers` | HTTP connection; configured auth headers only |
| `sharing` | `session` (default) or explicit `workspace` |
| `idle_timeout_seconds` | Default 300 |
| `startup_timeout_seconds` | Default 30 |
| `call_timeout_seconds` | Default 120 |

`${WORKSPACE}` expands to the canonical workspace. `${NAME}` reads an environment variable **from the broker**; missing variables fail closed. Restart the broker after changing its environment or credentials. It inherits the environment of the first frontend to launch it. Keep workspace-dependent values explicit in config rather than relying on which client starts first.

Tools are exposed as `server__tool`, with deterministic shortened names where necessary (64-character limit). Descriptions, schemas, annotations, structured results, text/images/resources in results, error results and result metadata are preserved. Calls through one upstream connection are serialized. Different server connections run concurrently.

Prompt names use the same namespace. Resource URIs/templates are namespaced and
routed back to their source server on read. Resource references in tool content,
typed structured-content links and UI metadata are rewritten; ordinary URI fields
in application data are preserved. Upstream servers receive the selected workspace
as their single MCP filesystem root. Cached server instructions are included in
the frontend's initialization response, labeled by server.

**Isolation matters:** the default creates one upstream connection per frontend session and workspace. This preserves mutable server state but may create multiple upstream processes when several agents actually use them. `sharing: "workspace"` pools one connection across clients in that workspace. Enable it only for a server whose authentication and state are safe to share. Keep Serena/session-mutating servers isolated. Different OS brokers never pool processes.

## Scope and trust

This release proxies tools, resource/template discovery and reads, and prompt discovery/retrieval. It does not proxy subscriptions, dynamic list-change notifications, server-to-client sampling, elicitation, OAuth authorization flows, progress notifications, tasks, or application-specific UI message bridges. Cached catalogs are explicitly refreshed. Interactive UI behavior is not established by successfully reading an HTML UI resource. Unsupported consent dialogs are not advertised or auto-approved. Tools requiring unsupported capabilities may not work. HTTP servers can already exist remotely: the gateway delays their connection, not the remote host process.

Configuration is trusted executable code. The workspace allowlist controls routing; it is **not a filesystem sandbox** for upstream tools. Approval remains the AI client's responsibility; the gateway grants no additional approval. It neither launches AI agents nor changes provider subscription entitlements. Tool/prompt calls must be cataloged and their servers enabled. Resource reads may address dynamic URIs within an enabled resource-capable server. Clients cannot register arbitrary commands.

Local RPC binds to `127.0.0.1`, requires a random bearer secret, and has a 16 MiB frame limit. POSIX state directories must be user-owned mode `0700`; state files use `0600`. On Windows use the default private `%LOCALAPPDATA%` directory or a directory with equivalent user-only ACLs. Same-user processes are trusted; this is not a defense against malware running as your user. Do not expose or forward the broker port. The protocol is private and is not a remotely accessible MCP HTTP endpoint.

Catalogs contain upstream-provided schemas/descriptions; keep state local. Tokens live only in private runtime state, never source control. Arguments, responses, environment variables and upstream stderr are not logged. Authentication stays in existing launchers or environment references. Deleting a stale descriptor does not kill arbitrary PIDs; broker ownership uses OS file locks.

Changing config fails closed for existing frontends/calls; stop the broker, prime again, reconnect clients. A disconnected in-flight call is cancelled and its connection closed. A client dying between operations leaves its connection eligible for normal idle eviction. Process-tree cleanup uses the pinned SDK's subprocess cleanup, including platform-specific termination behavior. Uncooperative detached daemons created independently by an upstream are outside this ownership model.

## Development

```sh
uv sync --locked --group dev
uv run ruff check .
uv run ruff format --check .
uv run pytest -q
```

Tests use real SDK MCP subprocesses and local brokers. They cover cold startup, discovery cleanup, result forwarding, resource/template/prompt routing, cached instructions, workspace roots, reuse/isolation, explicit sharing, concurrency, idle eviction, cancellation, crashes, auth, workspace boundaries and broker election. CI runs Linux and Windows. These fixtures do not establish compatibility with every third-party server or AI client.

MIT licensed. No cloud service, dashboard or model API calls.
