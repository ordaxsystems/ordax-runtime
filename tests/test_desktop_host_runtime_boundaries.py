from __future__ import annotations

import os
from dataclasses import replace
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ordax_dev_agent.actions import ActionRegistry
from ordax_dev_agent.config import AgentConfig
from ordax_dev_agent.desktop_host_main import (
    DESKTOP_DEV_ACTIONS, DESKTOP_OS_ACTIONS, _desktop_status_handoff, main,
)
from ordax_dev_agent.product_action_scope import (COMPUTER_DEVICE_ACTIONS, DEVICE_BLENDER_ACTIONS,
    NATIVE_SURFACE_DEVICE_ACTIONS, PROJECT_MCP_ACTIONS, REPOSITORY_CATALOG_DEVICE_ACTIONS)


class DesktopOsRuntimeBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "OrdaX OS Desktop Dev"
        self.root.mkdir()
        (self.root / "native-state").mkdir()
        self.state = self.root / "native-state" / "product-runtime"
        self.state.mkdir()
        (self.state / "agent-settings.json").write_text(
            '{"device_id":"11111111-1111-4111-8111-111111111111",'
            '"control_plane_protocol":"cloudflare-v3",'
            '"product_mcp_url":"https://mcp.ordax.com.br"}', encoding="utf-8")
        (self.state / "device-token.cloudflare-v3.txt").write_text("b" * 64, encoding="ascii")
        self.config = AgentConfig(
            agent_name="OrdaX Desktop", poll_seconds=60,
            state_dir=self.state, agent_repo_path=self.root / "package",
            hordax_path=self.root / "Files", bridge_path=self.root / "package",
            device_id="11111111-1111-4111-8111-111111111111",
            product_mcp_url="https://mcp.ordax.com.br", projects={},
        )

    def test_native_os_capabilities_have_one_canonical_device_scope_owner(self):
        self.assertEqual(DESKTOP_OS_ACTIONS,
                         frozenset({"agent.status", "computer.access_status"})
                         | COMPUTER_DEVICE_ACTIONS | DEVICE_BLENDER_ACTIONS
                         | REPOSITORY_CATALOG_DEVICE_ACTIONS | NATIVE_SURFACE_DEVICE_ACTIONS)
        self.assertEqual(NATIVE_SURFACE_DEVICE_ACTIONS,
                         frozenset({"ordax.surface.status", "ordax.surface.open"}))
    def test_unbound_native_host_advertises_only_implemented_readonly_capabilities(self):
        unbound_actions = frozenset({"agent.status", "computer.access_status"}) | NATIVE_SURFACE_DEVICE_ACTIONS
        registry = ActionRegistry(replace(self.config, computer_access_source="native-unbound"), computer_adapter={},
                                  allowed_action_names=unbound_actions)
        self.assertEqual(registry.names, ["agent.status", "computer.access_status", "ordax.surface.open", "ordax.surface.status"])
        policy = registry.execute("computer.access_status", {})
        self.assertTrue(policy.ok)
        self.assertFalse(policy.data["full_access"])
        self.assertFalse(registry.execute("computer.access_status", {"enabled": True}).ok)
        for forbidden in (
            "terminal.exec", "computer.terminal_exec", "computer.text_read",
            "computer.click", "computer.windows", "workspace.text_read",
            "workspace.text_write", "git.command", "process.start",
            "browser.navigate", "memory.remember",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertFalse(registry.execute(forbidden, {}).ok)

    def test_no_host_policy_may_accept_bad_allowlist(self):
        for bad in (None if False else set(["agent.status"]),
                    frozenset(), frozenset({"terminalx.exec"}),
                    frozenset({"agent.status", 5}),
                    ["agent.status"]):
            with self.subTest(value=str(bad)):
                with self.assertRaises(ValueError):
                    ActionRegistry(self.config, computer_adapter={},
                                   allowed_action_names=bad)

    def test_existing_generic_runtime_keeps_its_default_registry(self):
        normal = ActionRegistry(self.config)
        self.assertIn("agent.status", normal.names)
        self.assertIn("terminal.exec", normal.names)
        self.assertNotIn("ordax.surface.status", normal.names)
        self.assertNotIn("ordax.surface.open", normal.names)

    def run_host(self, *, config=None, env=None):
        variables = {
            "ORDAX_DESKTOP_USER_DATA": str(self.root),
            "ORDAX_AGENT_STATE_DIR": str(self.state),
            "ORDAX_RUNTIME_STATUS_NONCE": "c" * 64,
        }
        if env:
            variables.update(env)
        with (
            patch.dict(os.environ, variables, clear=True),
            patch("ordax_dev_agent.desktop_host_main.sys.platform", "win32"),
            patch("ordax_dev_agent.desktop_host_main.AgentConfig.from_env",
                  return_value=config if config is not None else self.config),
            patch("ordax_dev_agent.desktop_host_main.run", return_value=0) as dispatch,
        ):
            result = main()
        return result, dispatch

    def test_separate_enrolled_device_starts_single_existing_dispatcher(self):
        result, dispatch = self.run_host()
        self.assertEqual(result, 0)
        dispatch.assert_called_once()
        args, kwargs = dispatch.call_args
        self.assertEqual(args[0].device_id, self.config.device_id)
        self.assertEqual(args[0].state_dir, self.state)
        self.assertEqual(args[0].agent_name, "OrdaX Desktop")
        self.assertEqual(args[0].workspace_root, self.root / "Files")
        self.assertEqual(args[0].computer_access_source, "native-desktop")
        self.assertIsNone(kwargs["computer_adapter"])
        self.assertEqual(kwargs["allowed_action_names"], DESKTOP_OS_ACTIONS)
        self.assertEqual(kwargs["status_port"], 0)
        self.assertTrue(callable(kwargs["status_server_ready"]))
        from ordax_dev_agent.desktop_project_binding import read_desktop_project_links
        self.assertIs(kwargs["project_binding_provider"], read_desktop_project_links)

    def test_owner_dev_desktop_reuses_real_windows_actions_with_own_identity(self):
        result, dispatch = self.run_host(env={"ORDAX_DESKTOP_DEV_MCP": "1"})
        self.assertEqual(result, 0)
        config = dispatch.call_args.args[0]
        launch = dispatch.call_args.kwargs
        self.assertEqual(config.computer_access_source, "native-desktop")
        self.assertEqual(config.device_id, self.config.device_id)
        self.assertEqual(config.state_dir, self.state)
        self.assertEqual(config.workspace_root, self.root / "Files")
        self.assertNotIn(self.root / "native-state", config.protected_roots)
        self.assertEqual(config.state_dir, self.state)
        self.assertIsNone(launch["computer_adapter"])
        self.assertEqual(launch["allowed_action_names"], DESKTOP_DEV_ACTIONS)
        self.assertIn("computer.terminal_exec", DESKTOP_DEV_ACTIONS)
        self.assertIn("computer.processes", DESKTOP_DEV_ACTIONS)
        self.assertIn("computer.windows", DESKTOP_DEV_ACTIONS)
        self.assertIn("computer.screenshot", DESKTOP_DEV_ACTIONS)
        self.assertIn("computer.text_write", DESKTOP_DEV_ACTIONS)
        self.assertTrue(DEVICE_BLENDER_ACTIONS.issubset(DESKTOP_DEV_ACTIONS))
        self.assertTrue(DEVICE_BLENDER_ACTIONS.issubset(DESKTOP_OS_ACTIONS))
        self.assertTrue(REPOSITORY_CATALOG_DEVICE_ACTIONS.issubset(DESKTOP_DEV_ACTIONS))
        self.assertTrue(REPOSITORY_CATALOG_DEVICE_ACTIONS.issubset(DESKTOP_OS_ACTIONS))
        self.assertTrue(PROJECT_MCP_ACTIONS.issubset(DESKTOP_DEV_ACTIONS))
        self.assertTrue(PROJECT_MCP_ACTIONS.isdisjoint(DESKTOP_OS_ACTIONS))
        self.assertIn("terminal.exec", DESKTOP_DEV_ACTIONS)
        self.assertIn("process.start", DESKTOP_DEV_ACTIONS)
        self.assertIn("browser.navigate", DESKTOP_DEV_ACTIONS)
        self.assertIn("artifacts.list", DESKTOP_DEV_ACTIONS)
        self.assertIn("continuity.get", DESKTOP_DEV_ACTIONS)
        self.assertIn("ordax.surface.status", DESKTOP_DEV_ACTIONS)
        # The same shared registry implements the tools; no Desktop copy.
        with patch.dict(os.environ, {
            "ORDAX_COMPUTER_ACCESS_ENABLED": "1",
            "ORDAX_COMPUTER_FULL_ACCESS": "1",
            "ORDAX_COMPUTER_FULL_FILESYSTEM": "1",
        }, clear=False):
            registry = ActionRegistry(config, computer_adapter=None,
                                      allowed_action_names=DESKTOP_DEV_ACTIONS)
            self.assertEqual(set(registry.names), DESKTOP_DEV_ACTIONS)
            from ordax_dev_agent.capability_snapshot import device_capability_snapshot
            device_actions = [a for a in registry.names if a not in PROJECT_MCP_ACTIONS]
            snapshot = device_capability_snapshot(device_actions)
            self.assertEqual(snapshot["state"], "ready",
                "Project capabilities must not overflow the bounded Device Agent view")
            self.assertLessEqual(len(snapshot["capabilities"]), 64)
            status = registry.execute("computer.access_status", {})
            self.assertTrue(status.ok)
            self.assertFalse(status.data["enabled"])
            self.assertFalse(status.data["full_access"])
            self.assertFalse(status.data["full_filesystem"])
        self.assertFalse((self.state / "agent-settings.json").is_symlink())

    def test_desktop_dev_profile_is_not_implicitly_enabled(self):
        _, restricted = self.run_host()
        self.assertEqual(restricted.call_args.args[0].computer_access_source, "native-desktop")
        self.assertEqual(restricted.call_args.kwargs["allowed_action_names"], DESKTOP_OS_ACTIONS)
        self.assertIsNone(restricted.call_args.kwargs["computer_adapter"])
        with self.assertRaisesRegex(RuntimeError, "Invalid Desktop DEV"):
            self.run_host(env={"ORDAX_DESKTOP_DEV_MCP": "true"})

    def test_status_handoff_is_launch_bound_and_contains_no_authority(self):
        import json
        nonce = "d" * 64
        with patch.dict(os.environ, {"ORDAX_RUNTIME_STATUS_NONCE": nonce}, clear=False):
            path, publish = _desktop_status_handoff(self.state)
            publish(43210)
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(payload["schema"], "ordax.desktop-runtime-status-handoff/1")
        self.assertEqual(payload["launch_nonce"], nonce)
        self.assertEqual(payload["runtime_pid"], os.getpid())
        self.assertEqual(payload["port"], 43210)
        self.assertEqual(set(payload), {"schema", "launch_nonce", "runtime_pid", "port"})
        with patch.dict(os.environ, {"ORDAX_RUNTIME_STATUS_NONCE": nonce}, clear=False):
            _, duplicate = _desktop_status_handoff(self.state)
            with self.assertRaisesRegex(RuntimeError, "already exists"):
                duplicate(43211)
        path.unlink()

    def test_desktop_runtime_rejects_missing_or_invalid_status_launch_nonce(self):
        for nonce in ("", "short", "A" * 64):
            with self.subTest(nonce=nonce), self.assertRaisesRegex(RuntimeError, "status nonce"):
                self.run_host(env={"ORDAX_RUNTIME_STATUS_NONCE": nonce})

    def test_desktop_policy_cannot_inherit_windows_agent_grants_or_environment(self):
        settings = self.state / "agent-settings.json"
        import json
        data = json.loads(settings.read_text(encoding="utf-8"))
        data["computer_access"] = {
            "enabled": True, "full_access": True, "full_filesystem": True,
            "allowed_roots": [str(self.root)], "allowed_applications": [],
        }
        settings.write_text(json.dumps(data), encoding="utf-8")
        _, dispatch = self.run_host()
        config = dispatch.call_args.args[0]
        env = {
            "ORDAX_COMPUTER_ACCESS_ENABLED": "1",
            "ORDAX_COMPUTER_FULL_ACCESS": "1",
            "ORDAX_COMPUTER_FULL_FILESYSTEM": "1",
            "ORDAX_COMPUTER_ALLOWED_ROOTS": str(self.root),
        }
        with patch.dict(os.environ, env, clear=False):
            registry = ActionRegistry(config, computer_adapter=None,
                                      allowed_action_names=DESKTOP_OS_ACTIONS)
            status = registry.execute("computer.access_status", {})
            self.assertTrue(status.ok)
            self.assertFalse(status.data["enabled"])
            self.assertFalse(status.data["full_access"])
            self.assertFalse(status.data["full_filesystem"])
            self.assertEqual(status.data["allowed_roots"], [])
            self.assertEqual(status.data["relative_paths_base"], "")
            capabilities = status.data["runtime_capabilities"]
            self.assertIn("computer.access_status", capabilities["implemented_actions"])
            self.assertGreater(capabilities["implemented_action_count"], 1)
            self.assertIn("computer.terminal_exec", capabilities["device_terminal_process_actions"])
            self.assertIn("computer.process_start", capabilities["device_terminal_process_actions"])
            self.assertFalse(capabilities["remote_routing_evaluated"])
            from ordax_dev_agent.computer_filesystem_actions import update_computer_access_policy
            with self.assertRaises(PermissionError):
                update_computer_access_policy(config, {"enabled": True})
        self.assertTrue(json.loads(settings.read_text(encoding="utf-8"))["computer_access"]["full_access"])

    def test_windows_auxiliary_device_path_cannot_be_reused(self):
        with self.assertRaisesRegex(RuntimeError, "another device identity"):
            self.run_host(env={"ORDAX_AGENT_STATE_DIR":
                               str(self.root / "Windows Agent" / "DevAgent")})

    def test_enrollment_is_mandatory_and_cannot_auto_mint(self):
        from dataclasses import replace
        with self.assertRaisesRegex(RuntimeError, "has not been enrolled"):
            self.run_host(config=replace(self.config, device_id=None))
        self.assertEqual((self.state / "device-token.cloudflare-v3.txt").read_text(), "b" * 64)

    def test_credentials_missing_or_from_another_device_are_rejected(self):
        token = self.state / "device-token.cloudflare-v3.txt"
        token.unlink()
        with self.assertRaisesRegex(RuntimeError, "not been enrolled"):
            self.run_host()
        token.write_text("b" * 64, encoding="ascii")
        settings = self.state / "agent-settings.json"
        settings.write_text('{"device_id":"22222222-2222-4222-8222-222222222222",'
                            '"control_plane_protocol":"cloudflare-v3",'
                            '"product_mcp_url":"https://mcp.ordax.com.br"}', encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "identity is invalid"):
            self.run_host()

    def test_host_adapters_and_project_overrides_are_refused(self):
        from dataclasses import replace
        for bad in (replace(self.config, adapters=("windows",)),
                    replace(self.config, projects={"windows": {}})):
            with self.assertRaisesRegex(RuntimeError, "host-side adapters"):
                self.run_host(config=bad)

    def test_non_windows_host_is_not_this_profile(self):
        with patch.dict(os.environ, {}, clear=True), patch(
            "ordax_dev_agent.desktop_host_main.sys.platform", "linux"
        ):
            with self.assertRaisesRegex(RuntimeError, "requires Windows"):
                main()

    def test_symlink_owned_identity_root_fails_closed(self):
        import shutil
        shutil.rmtree(self.state)
        target = self.root / "outsider"
        target.mkdir()
        try:
            self.state.symlink_to(target, target_is_directory=True)
        except OSError as exc:
            self.skipTest("Windows symlink privilege unavailable: " + str(exc))
        with self.assertRaisesRegex(RuntimeError, "linked profile roots"):
            self.run_host()

    def test_runtime_entrypoint_requires_canonical_profile_path(self):
        for value in ("", "relative", str(self.root / "wrong-profile")):
            with self.subTest(value=value), self.assertRaises(RuntimeError):
                self.run_host(env={"ORDAX_DESKTOP_USER_DATA":value})

    def test_canonical_windows_runtime_dispatches_trusted_desktop_profile(self):
        from ordax_dev_agent import main as runtime_main
        with patch.dict(os.environ, {"ORDAX_RUNTIME_HOST_PROFILE": "ordax-desktop"}), patch.object(
            runtime_main, "_startup_log", side_effect=AssertionError("Windows agent state touched")
        ), patch("ordax_dev_agent.desktop_host_main.main", return_value=0) as desktop:
            self.assertEqual(runtime_main.main(), 0)
            desktop.assert_called_once_with()

    def test_unknown_runtime_profile_never_uses_windows_agent_identity(self):
        from ordax_dev_agent import main as runtime_main
        with patch.dict(os.environ, {"ORDAX_RUNTIME_HOST_PROFILE": "unknown"}), patch.object(
            runtime_main, "_startup_log", side_effect=AssertionError("Windows agent state touched")
        ), self.assertRaisesRegex(RuntimeError, "Unknown Product Runtime host profile"):
            runtime_main.main()


if __name__ == "__main__":
    unittest.main()
