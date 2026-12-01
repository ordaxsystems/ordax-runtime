from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from ordax_dev_agent.native_main import (acquire_native_product_instance_lock, identity_store, main, native_config, os_graphical_adapter, self_test)
from ordax_dev_agent.computer_activity import bind_product_execution_provenance
from ordax_dev_agent.product_action_scope import (COMPUTER_DEVICE_ACTIONS, DEVICE_BLENDER_ACTIONS,
    REPOSITORY_CATALOG_DEVICE_ACTIONS)
from ordax_dev_agent.process_environment import external_process_environment


@unittest.skipUnless(sys.platform == "linux", "native OS executable uses the Linux kernel ABI")
class NativeProductPackageTests(unittest.TestCase):
    def setUp(self):
        environment = patch.dict(os.environ, {}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        native_flag = patch.object(sys, "_ordax_native_runtime", False, create=True)
        native_flag.start()
        self.addCleanup(native_flag.stop)

    def test_offline_package_probe_executes_files_terminal_and_supervised_process(self):
        proof = self_test()
        self.assertTrue(proof["ok"])
        self.assertFalse(proof["network_used"])
        self.assertFalse(proof["device_credential_used"])
        self.assertEqual(proof["graphical_actions"], [])
        self.assertGreater(proof["registered_action_count"], 100)
        self.assertEqual(proof["probes"], ["filesystem", "terminal", "supervised-process"])
        self.assertEqual(proof["supervised_process_actions"],
                         ["start", "status", "list", "write_stdin", "logs", "stop"])

    def test_native_registry_import_and_self_test_do_not_require_windows_pillow(self):
        # Test in a separate interpreter so already-loaded Windows modules in
        # this test runner cannot conceal imports of desktop-only libraries.
        code = """import builtins
original_import = builtins.__import__
def native_import(name, *args, **kwargs):
    if name == 'PIL' or name.startswith('PIL.'):
        raise ModuleNotFoundError('Windows-only Pillow import in Native bootstrap')
    return original_import(name, *args, **kwargs)
builtins.__import__ = native_import
from ordax_dev_agent.native_main import self_test
proof = self_test()
assert proof['ok'] and proof['graphical_actions'] == []
"""
        completed = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True, timeout=45, check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    def test_native_product_http_transport_boots_without_python_mcp_server_sdk(self):
        # Product MCP HTTPX transport is the canonical DEVICE client. Loading
        # the separate Python MCP server SDK must not be a prerequisite for
        # the Native OS agent's action registry or attestation client.
        code = """import builtins
import tempfile
from pathlib import Path
original_import = builtins.__import__
def native_import(name, *args, **kwargs):
    if name == 'mcp' or name.startswith('mcp.'):
        raise ModuleNotFoundError('MCP server SDK is unavailable in Buildroot')
    return original_import(name, *args, **kwargs)
builtins.__import__ = native_import
from ordax_dev_agent.native_main import native_config, self_test
from ordax_dev_agent.product_device_control_plane import ProductDeviceControlPlane
assert self_test()['ok']
device = '22222222-2222-4222-8222-222222222222'
with tempfile.TemporaryDirectory() as temporary:
    root = Path(temporary)
    private = root / 'private'
    private.mkdir(mode=0o700)
    config = native_config(private, root, device)
    control = ProductDeviceControlPlane(
        config,
        device_credential_provider=lambda: {
            'device_id': device, 'device_token': 'a' * 64
        },
    )
    try:
        assert control.runtime_kind == 'ordax-os'
        assert control.device_id == device
        assert not control.product_central_session.status.confirmed
    finally:
        control.product_central_session.close()
        control.http.close()
"""
        completed = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True, timeout=45, check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    def test_native_agent_bootstraps_without_optional_chromium_websocket_sdk(self):
        # The OS private Buildroot target provides HTTPX but not the browser
        # CDP WebSocket SDK. Prove registry and Product transport initialize
        # using the same code, rather than adding a second Linux dispatcher.
        code = """import builtins
import tempfile
from pathlib import Path
original_import = builtins.__import__
def native_import(name, *args, **kwargs):
    if name == 'websockets' or name.startswith('websockets.'):
        raise ModuleNotFoundError('Optional browser CDP SDK unavailable')
    return original_import(name, *args, **kwargs)
builtins.__import__ = native_import
from ordax_dev_agent.native_main import native_config, self_test
from ordax_dev_agent.product_device_control_plane import ProductDeviceControlPlane
proof = self_test()
assert proof['ok'] and proof['graphical_actions'] == []
device = '22222222-2222-4222-8222-222222222222'
with tempfile.TemporaryDirectory() as temporary:
    root = Path(temporary)
    private = root / 'private'
    private.mkdir(mode=0o700)
    config = native_config(private, root, device)
    transport = ProductDeviceControlPlane(
        config, device_credential_provider=lambda: {
            'device_id': device, 'device_token': 'a' * 64
        }
    )
    try:
        assert transport.runtime_kind == 'ordax-os'
        assert not transport.product_central_session.status.confirmed
    finally:
        transport.product_central_session.close()
        transport.http.close()
"""
        completed = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True, timeout=45, check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    def test_run_requires_explicit_owner_usb_profile_before_loading_identity(self):
        for arguments in (["--run"], ["--run", "--distribution-profile", "owner-development"]):
            with self.subTest(arguments=arguments), patch("ordax_dev_agent.native_main.identity_store") as store:
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    main(arguments)
                store.assert_not_called()

    def test_native_configuration_does_not_load_windows_defaults_or_copy_credential(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = native_config(root / "private", root / "workspace", "device-id")
            self.assertEqual(config.projects, {})
            self.assertEqual(config.state_dir, root / "private/product-runtime")
            self.assertEqual(config.workspace_root, root / "workspace")
            self.assertEqual(config.protected_roots, (root / "private",))
            self.assertEqual(list(root.iterdir()), [])

    def test_os_identity_owner_is_loaded_without_token_copy_and_rejects_unsafe_source(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            module = root / "system/surface/runtime/product_device_identity.py"
            module.parent.mkdir(parents=True)
            module.write_text("class ProductDeviceIdentityStore:\n    def __init__(self, state): self.state = state\n")
            module.chmod(0o644)
            store = identity_store(root / "system", root / "private")
            self.assertEqual(store.state, str(root / "private"))
            self.assertFalse((root / "private").exists())
            module.chmod(0o666)
            with self.assertRaises(ValueError):
                identity_store(root / "system", root / "private")

    def test_native_graphical_adapter_has_one_os_owner_and_no_win32_fallback(self):
        from ordax_dev_agent.actions import ActionRegistry, COMPUTER_GRAPHICAL_ACTIONS
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            system = root / "system"
            self.assertEqual(os_graphical_adapter(system), {})
            source = system / "surface/runtime/product_computer_adapter.py"
            source.parent.mkdir(parents=True)
            source.write_text(
                "from ordax_dev_agent.models import ActionResult\n"
                "def build_computer_adapter():\n"
                "    return {'computer.screen_info': lambda payload: "
                "ActionResult(True, 'OS-owned screen', {'width': 1920})}\n",
                encoding="utf-8",
            )
            source.chmod(0o644)
            handlers = os_graphical_adapter(system)
            self.assertEqual(set(handlers), {"computer.screen_info"})
            self.assertTrue(set(handlers).issubset(COMPUTER_GRAPHICAL_ACTIONS))
            state = root / "state"
            config = native_config(state, root, "22222222-2222-4222-8222-222222222222")
            config.state_dir.mkdir(parents=True)
            (config.state_dir / "agent-settings.json").write_text(json.dumps({
                "computer_access": {"enabled": True, "allowed_roots": [str(root)]},
            }))
            registry = ActionRegistry(config, computer_adapter=handlers)
            with bind_product_execution_provenance(
                request_id="native-graphics-account-activation",
                subject_id="native-test-owner",
                device_id=config.device_id,
                space_id=None,
                grant_id="native-test-full-computer",
                action="computer.screen_info",
                actions=COMPUTER_DEVICE_ACTIONS | DEVICE_BLENDER_ACTIONS | REPOSITORY_CATALOG_DEVICE_ACTIONS,
            ):
                screen = registry.execute("computer.screen_info", {})
            self.assertEqual(screen.data["width"], 1920)
            self.assertFalse(registry.execute("computer.click", {"x": 1, "y": 1}).ok)
            source.chmod(0o666)
            with self.assertRaisesRegex(ValueError, "unsafe"):
                os_graphical_adapter(system)
            source.chmod(0o644)
            source.write_text(
                "def build_computer_adapter():\n"
                "    return {'computer.terminal_exec': lambda payload: None}\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "invalid action"):
                os_graphical_adapter(system)
            source.write_text("not_a_factory = True\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "factory is unavailable"):
                os_graphical_adapter(system)
            source.unlink()
            self.assertEqual(os_graphical_adapter(system), {})
            source.symlink_to(root / "untrusted-module.py")
            with self.assertRaisesRegex(ValueError, "unsafe"):
                os_graphical_adapter(system)

    def test_native_graphics_are_loaded_only_under_explicit_owner_dev_full_access(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = root / "state"
            state.mkdir()
            store = Mock()
            store.read_enrolled_credential.return_value = {
                "device_id": "22222222-2222-4222-8222-222222222222",
                "device_token": "b" * 64,
            }
            store.development_visibility_enabled.return_value = True
            base_args = [
                "--run", "--distribution-profile", "owner-development",
                "--product-mode", "usb", "--system-root", str(root),
                "--state-root", str(state), "--workspace", str(root),
            ]
            adapter = {"computer.screen_info": Mock()}
            for full_access in (False, True):
                with self.subTest(full_access=full_access):
                    fd = os.open(os.devnull, os.O_RDONLY)
                    with (
                        patch("ordax_dev_agent.native_main.identity_store", return_value=store),
                        patch("ordax_dev_agent.native_main.acquire_native_product_instance_lock", return_value=fd),
                        patch("ordax_dev_agent.native_main.os_graphical_adapter", return_value=adapter) as loader,
                        patch("ordax_dev_agent.main.run", return_value=0) as runner,
                    ):
                        arguments = base_args + (["--full-access"] if full_access else [])
                        self.assertEqual(main(arguments), 0)
                    if full_access:
                        loader.assert_called_once_with(root)
                    else:
                        loader.assert_not_called()
                    self.assertEqual(
                        runner.call_args.kwargs["computer_adapter"],
                        adapter if full_access else {},
                    )
                    self.assertIs(
                        runner.call_args.kwargs["native_access_enabled"],
                        store.development_visibility_enabled,
                    )

    def test_full_filesystem_policy_keeps_os_owned_private_state_protected(self):
        from ordax_dev_agent.actions import ActionRegistry
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            private = root / "private"
            config = native_config(private, root, "22222222-2222-4222-8222-222222222222")
            config.state_dir.mkdir(parents=True)
            (config.state_dir / "agent-settings.json").write_text(json.dumps({
                "computer_access": {"enabled": True, "full_access": True, "full_filesystem": True},
            }))
            credential = private / "device-agent/product-device.json"
            credential.parent.mkdir()
            credential.write_text("private-state-probe")
            registry = ActionRegistry(config, computer_adapter={})
            result = registry.execute("computer.text_read", {"path": str(credential)})
            self.assertFalse(result.ok)
            self.assertNotIn("private-state-probe", json.dumps(result.data))

    def test_native_runtime_uses_canonical_exclusive_heartbeat_file_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "product-runtime"
            state.mkdir(mode=0o700)
            descriptor = acquire_native_product_instance_lock(state)
            self.assertTrue((state / "instance.lock").is_file())
            try:
                # A duplicate agent cannot run concurrently even when started
                # on the same host as the OS discovery loop.
                with self.assertRaisesRegex(RuntimeError, "native_product_runtime_instance_busy"):
                    acquire_native_product_instance_lock(state, timeout_seconds=0)
            finally:
                os.close(descriptor)
            retried = acquire_native_product_instance_lock(state, timeout_seconds=0)
            os.close(retried)

    def test_transient_native_discovery_report_contention_can_finish(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "product-runtime"
            state.mkdir(mode=0o700)
            with patch("ordax_dev_agent.native_main.fcntl.flock",
                       side_effect=[BlockingIOError(), None]) as acquire, patch(
                           "ordax_dev_agent.native_main.time.sleep") as sleep:
                descriptor = acquire_native_product_instance_lock(state, timeout_seconds=6)
                os.close(descriptor)
                self.assertEqual(acquire.call_count, 2)
                sleep.assert_called_once()

    def test_native_runtime_rejects_unsafe_lock_file_and_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "product-runtime"
            state.mkdir(mode=0o700)
            lock = state / "instance.lock"
            lock.write_text("owner")
            lock.chmod(0o666)
            with self.assertRaisesRegex(RuntimeError, "native_product_runtime_instance_lock_unsafe"):
                acquire_native_product_instance_lock(state, timeout_seconds=0)
            lock.chmod(0o600)
            state.chmod(0o755)
            with self.assertRaisesRegex(RuntimeError, "native_product_runtime_state_unsafe"):
                acquire_native_product_instance_lock(state, timeout_seconds=0)
            state.chmod(0o700)
            lock.unlink()
            external = Path(temporary) / "external"
            external.write_text("not a Runtime lock")
            lock.symlink_to(external)
            with self.assertRaises(OSError):
                acquire_native_product_instance_lock(state, timeout_seconds=0)
            self.assertEqual(external.read_text(), "not a Runtime lock")

    def test_missing_native_credential_never_starts_transport(self):
        with patch("ordax_dev_agent.native_main.identity_store") as owner:
            owner.return_value.read_enrolled_credential.return_value = None
            with patch("ordax_dev_agent.main.run") as run, self.assertRaisesRegex(RuntimeError, "identity_or_visibility"):
                main(["--run", "--distribution-profile", "owner-development", "--product-mode", "usb"])
            run.assert_not_called()

    def test_frozen_system_tools_receive_host_loader_paths_without_mutating_runtime(self):
        with patch.object(sys, "frozen", True, create=True):
            with patch.dict(os.environ, {"LD_LIBRARY_PATH": "/private/bundle"}):
                env = external_process_environment()
                self.assertNotIn("LD_LIBRARY_PATH", env)
                self.assertEqual(os.environ["LD_LIBRARY_PATH"], "/private/bundle")
            with patch.dict(os.environ, {"LD_LIBRARY_PATH": "/private/bundle", "LD_LIBRARY_PATH_ORIG": "/host/lib"}):
                self.assertEqual(external_process_environment()["LD_LIBRARY_PATH"], "/host/lib")
                self.assertEqual(external_process_environment({"LD_LIBRARY_PATH": "/explicit"})["LD_LIBRARY_PATH"], "/explicit")


if __name__ == "__main__":
    unittest.main()
