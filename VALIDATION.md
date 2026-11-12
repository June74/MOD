# Validation

Initial local verification, November 12, 2026 (UTC):

| Environment | Result |
|---|---|
| Ubuntu WSL, Python 3.12.14 | 23 tests passed |
| Native Windows, Python 3.12.14, separate virtual environment | 22 passed, 1 skipped |
| Ruff lint | Passed |
| Native Windows skip | Symlink creation requires OS privileges unavailable to this test account |

Tests exercise real MCP SDK subprocesses, local authenticated TCP RPC, and a
Streamable HTTP fixture. They assert actual process exit on idle, cancellation,
initialization timeout and call timeout; no automatic replay after a crash;
session isolation and explicitly shared connection reuse; and concurrent broker
startup election. Native Windows frontend integration uses an independently
started broker because the SDK's job object kills descendants when its frontend
closes. Windows job-owned frontends fail automatic startup with actionable advice.

Live WSL compatibility checks against the owner's already installed/authenticated
servers also passed:

| Server | Cached tools | Read-only call |
|---|---:|---|
| GitHub | 46 | `get_me` succeeded |
| Context7 | 2 | `resolve-library-id` succeeded |
| Serena | 23 | `get_current_config` succeeded |

Discovery connections were closed after caching. The live call probe then opened
each upstream through the broker and stopped the managed connections afterward.
No model calls, repository writes, credential disclosure or OAuth sign-ins were
needed for those probes. Personal configuration/catalogs are outside this repo.

CI additionally covers Python 3.12 and 3.14 on Linux and Windows. Consult its actual
run status; a declared matrix is not evidence that those runs passed. This is a
tools-only first release, not a claim of universal MCP/client compatibility.

## Version 0.2 compatibility expansion

The expanded suite passed 28 tests in WSL and 27 tests on native Windows, with
the same Windows symlink privilege skip. Focused final URI/adapter tests also
passed. Resource/template listing and reads, prompt retrieval, typed resource
references, cached initialization instructions and workspace roots are covered.

All 13 installed servers additionally passed cold listing and a selected read-only
request through a real stdio frontend and broker. The [compatibility report](COMPATIBILITY.md)
records exact counts, operations and qualifications. Missing browser binaries were
restored and both browser probes passed afterward; no test browser or native
Windows MCP helper processes remained in the post-probe checks. The normal profile
still enables only GitHub, Context7 and Serena, with 71 cached tools.
