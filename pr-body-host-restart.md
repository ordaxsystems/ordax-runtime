## forge.host_restart — graceful Forge Host restart (Runtime)

Implements the Runtime half of `forge_host_restart` (gateway half: ordax-platform #475), following the `computer.system_metrics` (#527) pattern: action + spec + thin handler + gateway contract + scope + tests.

### What it does

- New mixin `ordax_dev_agent/forge_host_actions.py` (`ForgeHostActions.forge_host_restart`, schema `ordax.forge.host_restart/1`):
  - Windows only; only the `edition` field (`^[a-z][a-z0-9-]{1,39}$`); Forge repo root from the canonical project binding (`resolve_project_for_repository`, `ordaxsystems/forge`), never a model-supplied path.
  - Reads the edition manifest (`editions/<id>/edition.json`, root of the repo) and requires the launcher `apps/forge/product/scripts/open-edition-ui.ps1`.
  - Locates the running edition Host the same way the launcher does: `node.exe` running `scripts/start-host.mjs` + `--forge-edition=<id>` + `--forge-owner-core-approved` (one CIM query), loopback listeners, then origin verification over HTTP (session + `projects_list` with exactly one project matching the manifest name). Multiple hosts or an unverifiable origin abort.
  - Graceful shutdown (`POST /api/shutdown`, expects 202) and waits up to 30 s for the old PID to exit — never a forced kill; on timeout the restart aborts.
  - Relaunches through the edition launcher (detached, no `-OwnerPreApproved`, no repo flags) and waits up to 180 s for the new Host to answer with verified origin; rejects a relaunch that yields the same PID.
  - Returns `{schema, edition, previous_pid, pid, origin, http_status: 200, project_name}`.
- Registration: `actions.py` (mixin + dispatch), `product_mcp.py` (tool spec, `effect="write"`), `product_mcp_handlers.py` (thin handler), `product_gateway.py` (typed action, `allowed_fields={"edition"}`, `project_required=False`; sanitizer keeps only the bounded restart evidence), `product_action_scope.py` (`DEVICE_SCOPED_ACTIONS`).
- Deliberately NOT in the headless/`_DEVICE_OBSERVATION_ACTIONS` lists: restart is a write and the launcher opens the Chrome UI.

### Tests (PC, Python 3.12)

- New `tests/test_forge_host_restart.py`: 8/8 pass (validation, no-host launch, happy path with shutdown + relaunch, shutdown timeout aborts without forcing, multiple hosts rejected, unverified origin rejected, launch timeout, same-PID rejected).
- `tests/test_forge_host_restart.py` + `tests/test_product_gateway.py` + `tests/test_product_mcp.py`: 45/45 pass.
- `tests/test_action_concurrency.py`: 9/9 pass.
- `tests/test_product_mcp_server.py`: passes with the installed Runtime python (`%LOCALAPPDATA%\Programs\OrdaX MCP\runtime\python.exe`, exit 0). It cannot run under the system Python 3.12 because `httpx` is not installed there (pre-existing environment limitation, unrelated to this change).

### Notes / limits

- `activeRuns` is not in the response: the count of interrupted in-flight runs is only visible through the Forge op `forge_host_health`, not the Host HTTP surface.
- No merge: Runtime PRs stay unmerged by the P0 rule (deploy needs the owner's go-ahead). The gateway half (#475, incl. the `forge-host-control` grant profile) and this Runtime half must both land + be released/installed before `forge_host_restart` works live.
