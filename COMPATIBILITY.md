# Installed-server compatibility

Verified against the owner's existing installations on November 11, 2026
(America/Chicago). All 13 servers passed the following **through a real MCP stdio
frontend and authenticated broker**, one server at a time in isolated probe state:

1. Explicit discovery and catalog creation; discovery connections closed.
2. Frontend initialization and listing cached tools/resources/templates/prompts
   without starting the broker or upstream server.
3. A selected read-only tool, resource read or prompt retrieval.
4. Frontend release and broker shutdown after the probe.

No credentials were copied into probe configurations. Personal launch definitions,
catalogs and reports are outside this repository. No model calls, agent runs,
database writes or editor mutations were requested.

| Installed server | Tools | Resources / templates / prompts | Successful read-only probe |
|---|---:|---|---|
| GitHub | 46 | 4 / 5 / 2 | `get_me` |
| Context7 | 2 | 0 / 0 / 0 | `resolve-library-id` |
| Serena | 23 | 0 / 0 / 0 | `get_current_config` |
| Blender 2.1.3 | 36 | 1 / 3 / 0 | Static viewport UI resource read, with bounded-connect adapter |
| Unity 10.2.0 | 47 | 18 / 6 / 0 | `mcpforunity://instances` resource |
| Playwright MCP 0.0.83 | 25 | 0 / 0 / 0 | `browser_tabs` list, then browser close |
| MarkItDown MCP 0.0.1a7 | 1 | 0 / 0 / 0 | Convert an existing local HTML fixture |
| Windows MCP | 20 | 0 / 0 / 0 | `DisplayInventory` across WSL to Windows |
| Chrome DevTools MCP 1.10.1 | 30 | 0 / 0 / 0 | `list_pages` |
| DBHub 1.4.0 | 2 | 0 / 0 / 0 | `SELECT 1` using the installed demo launcher |
| Exa hosted MCP | 2 | 1 / 0 / 1 | Read tool catalog resource and retrieve help prompt |
| n8n MCP 2.91.0 | 7 | 5 / 0 / 0 | Tool documentation and health-dashboard HTML resource |
| Rea 6.7.0 | 207 | 0 / 0 / 6 | `binary_session` status |

Server catalogs can change after upstream upgrades, including remote services.
These probes validate the selected behavior, not every tool or external backend.
The installed Rea package is a reverse-engineering toolkit; the probe did not open
a target binary or start debugging/instrumentation sessions.

## Dependencies and qualifications

- The missing Playwright browser cache was restored using the already installed
  Playwright CLI. Both browser servers then passed with the matching Chromium
  revision 1247. Test browser processes were checked after cleanup.
- Blender and Unity applications were closed. Their discovery/resources work;
  live scene editing requires a running application and its configured connector.
  Scene/editor operations were not tested or changed.
- The installed Blender package performs an unbounded socket connection during
  MCP startup. The optional [Blender adapter](src/ondemand_mcp/adapters/blender.py)
  bounds connection establishment to three seconds, allowing discovery when the
  add-on is offline. It leaves normal operation receive timeouts and all Blender
  settings unchanged, and refuses unqualified package versions other than 2.1.3.
  Invoke it with the **Blender MCP installation's Python interpreter** and the
  adapter's absolute filename. Configure `BLENDER_HOST`, `BLENDER_PORT` and optional
  `BLENDER_CONNECT_TIMEOUT_SECONDS`; the adapter does not install/start the add-on.
- Resource access is not proof of interactive MCP Apps/ChatGPT UI compatibility.
  The gateway retains resource metadata/references but does not implement those
  applications' message bridges. Consent/elicitation is not advertised or granted.
- DBHub's selected demo connection was tested; arbitrary production database
  drivers, credentials and permissions were not. n8n's installed documentation
  tools were tested; no authenticated n8n automation backend was modified.
- Host-managed private tools such as Codex's internal `node_repl` are outside
  this inventory. They remain owned by their host, not routed through this gateway.

## Local default policy

Only GitHub, Context7 and Serena remain enabled. The ten optional server definitions
are retained as **disabled** entries in the private gateway config. Existing client
direct definitions/backups remain preserved. To use an optional server, deliberately
enable its gateway entry, stop the broker, prime the workspace and reconnect the
client. Disabled optional servers are not included in ordinary startup or priming.
