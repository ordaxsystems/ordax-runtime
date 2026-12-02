from __future__ import annotations

import io
import json
import os
import signal
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout, redirect_stderr
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from ordax_dev_agent.config import AgentConfig
from ordax_dev_agent.control_plane import build_control_plane
from ordax_dev_agent.main import run, _start_local_watchdog, _wait_for_native_access
from ordax_dev_agent.models import AgentJob
from ordax_dev_agent.models import ActionResult
from ordax_dev_agent.actions import ActionRegistry, COMPUTER_GRAPHICAL_ACTIONS


DEVICE = "22222222-2222-4222-8222-222222222222"


class NativeRuntimeCompositionTests(unittest.TestCase):
    def setUp(self):
        # Resolve the OS temp root before intentionally clearing inherited
        # environment. Otherwise Windows tempfile can fall back to cwd, which
        # would place this fixture inside the Runtime source tree it must protect.
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        environment = patch.dict(os.environ, {}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        self.root = Path(temporary.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.config = AgentConfig(
            agent_name="native-test", poll_seconds=8,
            state_dir=self.state, agent_repo_path=self.root / "runtime-source",
            hordax_path=self.root / "unused", bridge_path=self.root / "unused",
            projects={}, device_id=DEVICE,
            product_mcp_url="https://mcp.ordax.com.br",
            # These composition tests inject a fake non-HTTPS control plane;
            # Product wake has its own HTTPS/authenticated transport suite.
            product_wake_enabled=False,
        )
        self.provider = Mock(return_value={"device_id": DEVICE, "device_token": "b" * 64})

    def test_windows_watchdog_receives_selected_health_port(self):
        with (
            patch("ordax_dev_agent.main.sys.platform", "win32"),
            patch("ordax_dev_agent.main.subprocess.Popen") as popen,
        ):
            _start_local_watchdog(self.config, health_port=43127)

        command = popen.call_args.args[0]
        self.assertEqual(command[command.index("-HealthPort") + 1], "43127")

    def test_packaged_watchdog_does_not_lock_atomic_upgrade_directory(self):
        install = self.root / "OrdaX MCP installation"
        install.mkdir()
        (install / "ordax-agent-watchdog.ps1").write_text("# fixture", encoding="utf-8")
        with (
            patch("ordax_dev_agent.main.sys.platform", "win32"),
            patch.dict(os.environ, {"ORDAX_PACKAGED_ROOT": str(install)}),
            patch("ordax_dev_agent.main.subprocess.Popen") as popen,
        ):
            _start_local_watchdog(self.config, health_port=8765)
        self.assertEqual(popen.call_args.kwargs["cwd"], str(self.state.resolve()))
        self.assertNotEqual(popen.call_args.kwargs["cwd"], str(install))
        command = popen.call_args.args[0]
        self.assertIn("-RestartTaskName", command)
        self.assertIn("OrdaX MCP", command)

        inside = replace(self.config, state_dir=install / "state")
        with (
            patch("ordax_dev_agent.main.sys.platform", "win32"),
            patch.dict(os.environ, {"ORDAX_PACKAGED_ROOT": str(install)}),
            patch("ordax_dev_agent.main.subprocess.Popen") as popen,
        ):
            with self.assertRaisesRegex(ValueError, "inside Runtime installation"):
                _start_local_watchdog(inside)
        popen.assert_not_called()

    def test_factory_uses_native_identity_without_creating_token_file(self):
        plane = build_control_plane(self.config, device_credential_provider=self.provider)
        self.addCleanup(plane.http.close)
        self.addCleanup(plane.product_central_session.close)
        self.assertEqual(plane.runtime_kind, "ordax-os")
        self.assertEqual(plane.http.headers["X-Ordax-Device-Id"], DEVICE)
        self.provider.assert_called_once_with()
        self.assertFalse((self.state / "device-token.cloudflare-v3.txt").exists())

    def test_stable_registry_never_advertises_native_unbound_computer_actions(self):
        stable = replace(self.config, computer_access_source="native-unbound")
        windows_compatible = replace(self.config, computer_access_source="windows-local")
        with patch.dict(os.environ, {
            "ORDAX_COMPUTER_ACCESS_ENABLED": "1",
            "ORDAX_COMPUTER_FULL_ACCESS": "1",
            "ORDAX_COMPUTER_FULL_FILESYSTEM": "1",
        }):
            registry = ActionRegistry(stable, computer_adapter={})
            from ordax_dev_agent.computer_filesystem_actions import load_computer_access_policy
            policy = load_computer_access_policy(stable)
        self.assertFalse(policy.enabled)
        self.assertFalse(policy.full_access)
        self.assertFalse(policy.full_filesystem)
        self.assertEqual(
            [name for name in registry.names if name.startswith("computer.")],
            ["computer.access_status"],
        )
        self.assertIn("ordax.surface.status", registry.names)
        self.assertIn("ordax.surface.open", registry.names)
        self.assertNotIn("computer.terminal_exec", registry.names)
        self.assertNotIn("computer.click", registry.names)
        # Product heartbeat and executable dispatch use this exact registry.
        self.assertFalse(registry.execute("computer.terminal_exec", {
            "argv": ["/bin/sh", "-c", "true"],
        }).ok)
        with self.assertRaisesRegex(ValueError, "trusted host action boundary"):
            ActionRegistry(
                stable, computer_adapter={},
                allowed_action_names=frozenset({"computer.terminal_exec"}),
            )
        dev = ActionRegistry(windows_compatible, computer_adapter={})
        self.assertIn("computer.terminal_exec", dev.names)

    def test_native_denial_cannot_fall_back_to_desktop_credential(self):
        (self.state / "device-token.cloudflare-v3.txt").write_text("a" * 64)
        with self.assertRaisesRegex(RuntimeError, "identity mismatch"):
            build_control_plane(self.config, device_credential_provider=lambda: None)

    def test_incomplete_native_configuration_fails_before_starting_services(self):
        for config in (
            replace(self.config, device_id=None),
            replace(self.config, product_mcp_url=None),
            replace(self.config, control_plane_protocol="legacy"),
        ):
            with self.subTest(config=config), patch("ordax_dev_agent.main.start_status_server") as server:
                with self.assertRaises(ValueError):
                    run(config, device_credential_provider=self.provider)
                server.assert_not_called()

    def test_registry_startup_failure_closes_status_server_once(self):
        with (
            patch("ordax_dev_agent.main.start_status_server") as server,
            patch("ordax_dev_agent.actions.ActionRegistry",
                  side_effect=RuntimeError("invalid native adapter")) as registry,
            patch("ordax_dev_agent.main._start_local_watchdog") as watchdog,
            redirect_stdout(io.StringIO()),
        ):
            server.return_value.server_port = 43219
            with self.assertRaisesRegex(RuntimeError, "invalid native adapter"):
                run(self.config, device_credential_provider=self.provider,
                    native_access_enabled=lambda: True, status_port=0)
            registry.assert_called_once()
            server.return_value.shutdown.assert_called_once_with()
            server.return_value.server_close.assert_called_once_with()
            watchdog.assert_not_called()

    def test_status_ready_callback_failure_does_not_double_close(self):
        def unavailable(_port):
            raise RuntimeError("native host refused status port")

        with (
            patch("ordax_dev_agent.main.start_status_server") as server,
            patch("ordax_dev_agent.actions.ActionRegistry") as registry,
            redirect_stdout(io.StringIO()),
        ):
            server.return_value.server_port = 43219
            with self.assertRaisesRegex(RuntimeError, "native host refused status port"):
                run(self.config, device_credential_provider=self.provider,
                    native_access_enabled=lambda: True, status_port=0,
                    status_server_ready=unavailable)
            server.return_value.shutdown.assert_called_once_with()
            server.return_value.server_close.assert_called_once_with()
            registry.assert_not_called()

    def test_status_shutdown_error_still_releases_socket(self):
        def unavailable(_port):
            raise RuntimeError("host callback failed")

        with (
            patch("ordax_dev_agent.main.start_status_server") as server,
            redirect_stdout(io.StringIO()),
        ):
            server.return_value.server_port = 43219
            server.return_value.shutdown.side_effect = RuntimeError("shutdown failed")
            with self.assertRaisesRegex(RuntimeError, "shutdown failed"):
                run(self.config, device_credential_provider=self.provider,
                    native_access_enabled=lambda: True, status_port=0,
                    status_server_ready=unavailable)
            server.return_value.server_close.assert_called_once_with()

    def test_native_local_access_status_reuses_os_identity_without_side_effects(self):
        from ordax_dev_agent.native_main import main as native_entrypoint
        argv = [
            "--local-access-status", "--distribution-profile", "owner-development",
            "--product-mode", "usb", "--system-root", str(self.root),
            "--state-root", str(self.state), "--workspace", str(self.root),
        ]
        store = Mock()
        store.read_enrolled_credential.return_value = {
            "device_id": DEVICE, "device_token": "b" * 64,
        }
        for policy, expected, code in ((True, "ENABLED", 0),
                                       (False, "DISABLED", 3),
                                       (None, "DISABLED", 3)):
            store.development_visibility_enabled.return_value = policy
            with (
                patch("ordax_dev_agent.native_main.identity_store", return_value=store) as factory,
                patch("ordax_dev_agent.native_main.sys.platform", "linux"),
                redirect_stdout(io.StringIO()) as stdout,
            ):
                self.assertEqual(native_entrypoint(argv), code)
            self.assertEqual(stdout.getvalue(), "NATIVE_PRODUCT_LOCAL_ACCESS=" + expected + "\n")
            self.assertNotIn("b" * 64, stdout.getvalue())
            factory.assert_called_once_with(self.root, self.state)
        self.assertFalse((self.state / "product-runtime").exists())

        store.development_visibility_enabled.side_effect = OSError("policy unreadable")
        with (
            patch("ordax_dev_agent.native_main.identity_store", return_value=store),
            patch("ordax_dev_agent.native_main.sys.platform", "linux"),
            redirect_stdout(io.StringIO()) as stdout,
        ):
            self.assertEqual(native_entrypoint(argv), 3)
        self.assertEqual(stdout.getvalue(), "NATIVE_PRODUCT_LOCAL_ACCESS=DISABLED\n")
        store.read_enrolled_credential.return_value = None
        store.development_visibility_enabled.reset_mock()
        with (
            patch("ordax_dev_agent.native_main.identity_store", return_value=store),
            patch("ordax_dev_agent.native_main.sys.platform", "linux"),
            redirect_stdout(io.StringIO()) as stdout,
        ):
            self.assertEqual(native_entrypoint(argv), 3)
        store.development_visibility_enabled.assert_not_called()

        with (
            patch("ordax_dev_agent.native_main.sys.platform", "linux"),
            redirect_stderr(io.StringIO()),
        ):
            with self.assertRaises(SystemExit) as rejected:
                native_entrypoint(argv + ["--full-access"])
        self.assertEqual(rejected.exception.code, 2)

    def test_stable_usb_local_status_uses_signed_policy_not_dev_default(self):
        from ordax_dev_agent.native_main import main as native_entrypoint
        argv = [
            "--local-access-status", "--distribution-profile", "stable-mvp",
            "--product-mode", "usb", "--system-root", str(self.root),
            "--state-root", str(self.state), "--workspace", str(self.workspace),
        ]
        store = Mock()
        store.read_enrolled_credential.return_value = {
            "device_id": DEVICE, "device_token": "c" * 64,
        }
        for allowed, text, exit_code in (
            (False, "DISABLED", 3), (True, "ENABLED", 0),
        ):
            store.signed_runtime_visibility_enabled.return_value = allowed
            with (
                patch("ordax_dev_agent.native_main.identity_store", return_value=store),
                patch("ordax_dev_agent.native_main.sys.platform", "linux"),
                redirect_stdout(io.StringIO()) as output,
            ):
                self.assertEqual(native_entrypoint(argv), exit_code)
            self.assertEqual(output.getvalue(), "NATIVE_PRODUCT_LOCAL_ACCESS=" + text + "\n")
            store.development_visibility_enabled.assert_not_called()
        store.read_enrolled_credential.return_value = None
        with (
            patch("ordax_dev_agent.native_main.identity_store", return_value=store),
            patch("ordax_dev_agent.native_main.sys.platform", "linux"),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(native_entrypoint(argv), 3)
        store.signed_runtime_visibility_enabled.reset_mock()
        store.signed_runtime_visibility_enabled.assert_not_called()

    def test_stable_usb_run_cannot_inherit_owner_dev_full_access(self):
        from ordax_dev_agent.native_main import main as native_entrypoint
        argv = [
            "--run", "--distribution-profile", "stable-mvp",
            "--product-mode", "usb", "--system-root", str(self.root),
            "--state-root", str(self.state), "--workspace", str(self.workspace),
            "--status-port", "8766",
        ]
        store = Mock()
        store.read_enrolled_credential.return_value = {
            "device_id": DEVICE, "device_token": "c" * 64,
        }
        store.signed_runtime_visibility_enabled.return_value = True
        with (
            patch("ordax_dev_agent.native_main.identity_store", return_value=store),
            patch("ordax_dev_agent.native_main.sys.platform", "linux"),
            patch("ordax_dev_agent.native_main.acquire_native_product_instance_lock", return_value=19),
            patch("ordax_dev_agent.native_main.os.close"),
            patch("ordax_dev_agent.native_main.os_graphical_adapter") as graphics,
            patch("ordax_dev_agent.main.run", return_value=0) as loop,
        ):
            self.assertEqual(native_entrypoint(argv), 0)
        graphics.assert_not_called()
        self.assertEqual(loop.call_args.kwargs["computer_adapter"], {})
        self.assertEqual(loop.call_args.args[0].computer_access_source, "native-unbound")
        from ordax_dev_agent.computer_filesystem_actions import load_computer_access_policy
        (loop.call_args.args[0].state_dir / "agent-settings.json").write_text(
            json.dumps({"computer_access": {
                "enabled": True, "full_access": True, "full_filesystem": True,
            }})
        )
        with patch.dict(os.environ, {
            "ORDAX_COMPUTER_ACCESS_ENABLED": "1",
            "ORDAX_COMPUTER_FULL_ACCESS": "1",
            "ORDAX_COMPUTER_FULL_FILESYSTEM": "1",
        }):
            policy = load_computer_access_policy(loop.call_args.args[0])
        self.assertFalse(policy.enabled)
        self.assertFalse(policy.full_access)
        self.assertFalse(policy.full_filesystem)
        self.assertIs(loop.call_args.kwargs["native_access_enabled"],
                      store.signed_runtime_visibility_enabled)
        self.assertNotIn("ORDAX_COMPUTER_FULL_ACCESS", os.environ)
        with (
            patch("ordax_dev_agent.native_main.sys.platform", "linux"),
            redirect_stderr(io.StringIO()),
        ):
            for forbidden in (
                argv + ["--full-access"],
                ["--local-access-status", "--distribution-profile", "stable-mvp",
                 "--product-mode", "native-disk"],
            ):
                with self.assertRaises(SystemExit) as result:
                    native_entrypoint(forbidden)
                self.assertEqual(result.exception.code, 2)
    def test_native_switch_deny_by_default_and_fails_closed(self):
        from ordax_dev_agent.main import _native_local_access_granted
        self.assertTrue(_native_local_access_granted(None))
        self.assertTrue(_native_local_access_granted(lambda: True))
        for unsafe in (False, None, 1, "true"):
            self.assertFalse(_native_local_access_granted(lambda unsafe=unsafe: unsafe))
        self.assertFalse(_native_local_access_granted(lambda: 1 / 0))

        with patch("ordax_dev_agent.main.start_status_server") as server:
            with self.assertRaisesRegex(TypeError, "OS-owned local Connector policy"):
                run(self.config, device_credential_provider=self.provider)
            with self.assertRaisesRegex(RuntimeError, "native_local_connector_disabled"):
                run(self.config, device_credential_provider=self.provider,
                    native_access_enabled=lambda: False)
            server.assert_not_called()

    def test_native_idle_wait_rechecks_existing_local_switch_without_new_scheduler(self):
        from threading import Event

        self.assertTrue(_wait_for_native_access(0, Event(), lambda: True))
        self.assertFalse(_wait_for_native_access(0, Event(), lambda: False))
        self.assertFalse(_wait_for_native_access(0, Event(), lambda: 1 / 0))
        stopped = Event()
        stopped.set()
        self.assertFalse(_wait_for_native_access(10, stopped, lambda: True))

        enabled = [True]
        test_case = self

        class RevokingWait:
            def is_set(self):
                return False

            def wait(self, seconds):
                test_case.assertLessEqual(seconds, 1.0)
                enabled[0] = False
                return False

        self.assertFalse(_wait_for_native_access(8, RevokingWait(), lambda: enabled[0]))
        self.assertFalse(enabled[0])

    def test_native_switch_revoked_after_claim_refuses_file_mutation(self):
        target = self.root / "revoked.txt"
        (self.state / "agent-settings.json").write_text(json.dumps({
            "computer_access": {"enabled": True, "full_access": True,
                                "allowed_roots": [str(self.root)]},
        }))
        job = AgentJob("revoked-local-job", "computer.text_write", {
            "path": str(target), "content": "should never be written", "create": True,
        })
        plane = Mock()
        plane.recover_pending_reports.return_value = 0
        plane.pair_if_needed.return_value = False
        revoked = threading.Event()

        def claim_then_revoke():
            revoked.set()
            return job

        plane.claim_next_job.side_effect = claim_then_revoke
        handlers = {}
        results = []

        def complete(completed, result):
            self.assertIs(completed, job)
            results.append(result)
            handlers[signal.SIGTERM]()

        plane.complete.side_effect = complete
        # Model a real policy transition, independent of how many threads
        # check the policy before the registry dispatch.
        switch = lambda: not revoked.is_set()
        with (
            patch("ordax_dev_agent.control_plane.build_control_plane", return_value=plane),
            patch("ordax_dev_agent.main.start_status_server") as server,
            patch("ordax_dev_agent.main._start_local_watchdog", return_value=None),
            patch("ordax_dev_agent.main.signal.signal",
                  side_effect=lambda kind, handler: handlers.__setitem__(kind, handler)),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(run(self.config, device_credential_provider=self.provider,
                                 native_access_enabled=switch, status_port=0), 0)
            server.return_value.shutdown.assert_called_once_with()
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0].ok)
        self.assertEqual(results[0].summary, "native_local_connector_disabled")
        self.assertFalse(target.exists())
        plane.complete.assert_called_once()

    def test_native_graphics_register_only_supplied_handlers_under_shared_policy(self):
        (self.state / "agent-settings.json").write_text(json.dumps({
            "computer_access": {
                "enabled": False,
                "allowed_roots": [str(self.workspace)],
            },
        }))
        handler = Mock(return_value=ActionResult(True, "native screen ready", {"width": 1280}))
        registry = ActionRegistry(self.config, computer_adapter={"computer.screen_info": handler})
        self.assertEqual(COMPUTER_GRAPHICAL_ACTIONS.intersection(registry.names), {"computer.screen_info"})
        self.assertFalse(registry.execute("computer.screen_info", {}).ok)
        handler.assert_not_called()
        (self.state / "agent-settings.json").write_text(json.dumps({
            "computer_access": {
                "enabled": True,
                "allowed_roots": [str(self.workspace)],
            },
        }))
        self.assertTrue(registry.execute("computer.screen_info", {}).ok)
        handler.assert_called_once_with({})
        self.assertFalse(registry.execute("computer.click", {"x": 1, "y": 1}).ok)
        for adapter in ({"computer.text_write": handler}, {"computer.screen_info": None}):
            with self.assertRaises(ValueError):
                ActionRegistry(self.config, computer_adapter=adapter)

    def test_denied_native_identity_stops_status_service_without_claiming_work(self):
        with (
            patch("ordax_dev_agent.main.start_status_server") as server,
            patch("ordax_dev_agent.main._start_local_watchdog", return_value=None),
            patch("ordax_dev_agent.main.signal.signal"),
            redirect_stdout(io.StringIO()),
        ):
            with self.assertRaisesRegex(RuntimeError, "identity mismatch"):
                run(self.config, device_credential_provider=lambda: None,
                    native_access_enabled=lambda: True)
            server.return_value.shutdown.assert_called_once_with()

    def test_native_revocation_after_control_creation_closes_transport(self):
        enabled = [True]
        plane = Mock()

        def construct(*_args, **_kwargs):
            # Revoke after preflight, before recovering any terminal receipt.
            enabled[0] = False
            return plane

        with (
            patch("ordax_dev_agent.control_plane.build_control_plane",
                  side_effect=construct),
            patch("ordax_dev_agent.main.start_status_server") as server,
            patch("ordax_dev_agent.main._start_local_watchdog", return_value=None),
            patch("ordax_dev_agent.main.signal.signal"),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(
                run(self.config, device_credential_provider=self.provider,
                    native_access_enabled=lambda: enabled[0], status_port=0),
                0,
            )
            server.return_value.shutdown.assert_called_once_with()
            server.return_value.server_close.assert_called_once_with()
        plane.recover_pending_reports.assert_not_called()
        plane.close.assert_called_once_with()

    def test_product_transport_status_counts_attempts_without_remote_probe(self):
        plane = Mock()
        plane.recover_pending_reports.return_value = 0
        plane.pair_if_needed.return_value = False
        handlers = {}
        snapshots = []

        def claim_empty():
            # Read only the existing local status provider. No additional
            # Product action, heartbeat, grant or SQL query may be triggered.
            snapshots.append(server.call_args.args[0]()["runtime"])
            handlers[signal.SIGTERM]()
            return None

        plane.claim_next_job.side_effect = claim_empty
        with (
            patch("ordax_dev_agent.control_plane.build_control_plane", return_value=plane),
            patch("ordax_dev_agent.main.start_status_server") as server,
            patch("ordax_dev_agent.main._start_local_watchdog", return_value=None),
            patch("ordax_dev_agent.main.signal.signal",
                  side_effect=lambda kind, handler: handlers.__setitem__(kind, handler)),
            patch.object(ActionRegistry, "agent_status",
                         return_value=ActionResult(True, "test", {})),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(run(
                self.config, device_credential_provider=self.provider,
                native_access_enabled=lambda: True, status_port=0,
            ), 0)

        self.assertEqual(len(snapshots), 1)
        counters = snapshots[0]
        self.assertEqual(counters["product_heartbeat_attempts"], 1)
        # Claim no longer waits for the heartbeat worker. The receipt may
        # already be committed or still in flight at this exact snapshot.
        self.assertIn(counters["product_heartbeat_successes"], (0, 1))
        self.assertEqual(counters["product_claim_attempts"], 1)
        self.assertEqual(counters["product_empty_claims"], 0)
        self.assertEqual(counters["product_jobs_claimed"], 0)
        self.assertEqual(counters["product_wake_reconciliations"], 0)
        self.assertIn(counters["product_catalog_reconcile_submissions"], (0, 1))
        # The first observation was captured inside claim_next_job(), before
        # it returned an empty queue. All subsequent local reads are passive.
        for _ in range(3):
            finished = server.call_args.args[0]()["runtime"]
            self.assertEqual(finished["product_claim_attempts"], 1)
            self.assertEqual(finished["product_empty_claims"], 1)
            self.assertEqual(finished["product_heartbeat_attempts"], 1)
            self.assertEqual(finished["product_heartbeat_successes"], 1)
        plane.claim_next_job.assert_called_once_with()
        self.assertEqual(plane.heartbeat.call_count, 2)  # online, offline

    def test_startup_sends_heartbeat_and_claims_while_a_durable_receipt_waits(self):
        recovery_started = threading.Event()
        release_recovery = threading.Event()
        statuses = []
        observed_at_claim = []
        handles = {}
        plane = Mock()

        def recover():
            recovery_started.set()
            if not release_recovery.wait(2):
                handles[signal.SIGTERM]()
                return 0
            return 1

        def claim():
            try:
                recovery_pending = recovery_started.wait(1) and not release_recovery.is_set()
                # Presence may settle independently while claim is in flight.
                deadline = time.monotonic() + 1.0
                while True:
                    readiness = server.call_args.kwargs["readiness_provider"]()
                    if readiness["runtime"]["product_dispatch_ready"] or time.monotonic() >= deadline:
                        break
                    time.sleep(0.005)
                observed_at_claim.append((recovery_pending, statuses.copy(),
                                          readiness["runtime"]["product_dispatch_ready"]))
            finally:
                handles[signal.SIGTERM]()
                release_recovery.set()
            return None

        plane.recover_pending_reports.side_effect = recover
        plane.claim_next_job.side_effect = claim
        plane.heartbeat.side_effect = lambda *args, **kwargs: statuses.append(kwargs["status"])
        with (
            patch("ordax_dev_agent.control_plane.build_control_plane", return_value=plane),
            patch("ordax_dev_agent.main.start_status_server") as server,
            patch("ordax_dev_agent.main._start_local_watchdog", return_value=None),
            patch("ordax_dev_agent.main.signal.signal",
                  side_effect=lambda kind, handler: handles.__setitem__(kind, handler)),
            patch.object(ActionRegistry, "agent_status", side_effect=AssertionError("startup status scan")),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(run(self.config, device_credential_provider=self.provider,
                                 native_access_enabled=lambda: True, status_port=0), 0)

        self.assertEqual(observed_at_claim, [(True, ["online"], True)])
        self.assertEqual(statuses, ["online", "offline"])
        plane.recover_pending_reports.assert_called_once_with()
        plane.close.assert_called_once_with()

    def test_existing_loop_executes_native_file_action_and_respects_policy(self):
        # Real registry, filesystem action and local policy; transport is isolated.
        # This is source integration evidence, not a credentialled device E2E.
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                path = self.workspace / ("allowed.txt" if enabled else "denied.txt")
                (self.state / "agent-settings.json").write_text(json.dumps({
                    "computer_access": {
                        "enabled": enabled,
                        "allowed_roots": [str(self.workspace)],
                    },
                }))
                job = AgentJob("native-file-job", "computer.text_write", {
                    "path": str(path), "content": "native runtime integration\n", "create": True,
                })
                plane = Mock()
                plane.recover_pending_reports.return_value = 0
                plane.pair_if_needed.return_value = False
                jobs = [job]
                plane.claim_next_job.side_effect = lambda: jobs.pop(0) if jobs else None
                handlers = {}
                results = []

                def complete(completed_job, result):
                    self.assertIs(completed_job, job)
                    results.append(result)
                    handlers[signal.SIGTERM]()

                plane.complete.side_effect = complete
                with (
                    patch("ordax_dev_agent.config.AgentConfig.from_env", side_effect=AssertionError("host config required")),
                    patch("ordax_dev_agent.control_plane.build_control_plane", return_value=plane) as factory,
                    patch("ordax_dev_agent.main.start_status_server") as server,
                    patch("ordax_dev_agent.main._start_local_watchdog", return_value=None) as watchdog,
                    patch("ordax_dev_agent.main.signal.signal", side_effect=lambda kind, handler: handlers.__setitem__(kind, handler)),
                    redirect_stdout(io.StringIO()),
                ):
                    server.return_value.server_port = 43219
                    self.assertEqual(run(self.config, device_credential_provider=self.provider,
                                         native_access_enabled=lambda: True, status_port=0), 0)
                    factory.assert_called_once_with(self.config, device_credential_provider=self.provider)
                    self.assertEqual(server.call_args.kwargs["port"], 0)
                    watchdog.assert_called_once_with(
                        self.config,
                        health_port=43219,
                    )
                    server.return_value.shutdown.assert_called_once_with()
                self.assertEqual(len(results), 1)
                self.assertEqual(results[0].ok, enabled, results[0].summary)
                self.assertEqual(path.exists(), enabled)
                if enabled:
                    self.assertEqual(path.read_text(), "native runtime integration\n")
                self.assertEqual(plane.heartbeat.call_args.kwargs["status"], "offline")
                plane.close.assert_called_once_with()
                self.assertFalse(COMPUTER_GRAPHICAL_ACTIONS.intersection(plane.heartbeat.call_args.args[0]))
                self.assertFalse((self.state / "device-token.cloudflare-v3.txt").exists())


    def test_slow_heartbeat_never_blocks_independent_claim(self):
        plane = Mock()
        plane.recover_pending_reports.return_value = 0
        entered = threading.Event()
        release = threading.Event()
        handlers = {}
        observed = []

        def heartbeat(*args, **kwargs):
            if kwargs.get("status") == "online":
                entered.set()
                if not release.wait(3):
                    raise AssertionError("heartbeat was not released")

        def claim():
            try:
                observed.append(entered.wait(1) and not release.is_set())
            finally:
                release.set()
                handlers[signal.SIGTERM]()
            return None

        plane.heartbeat.side_effect = heartbeat
        plane.claim_next_job.side_effect = claim
        with (
            patch("ordax_dev_agent.control_plane.build_control_plane", return_value=plane),
            patch("ordax_dev_agent.main.start_status_server"),
            patch("ordax_dev_agent.main._start_local_watchdog", return_value=None),
            patch("ordax_dev_agent.main.signal.signal",
                  side_effect=lambda kind, handler: handlers.__setitem__(kind, handler)),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(run(self.config, device_credential_provider=self.provider,
                                 native_access_enabled=lambda: True, status_port=0), 0)
        self.assertEqual(observed, [True])
        self.assertEqual(plane.heartbeat.call_count, 2)

    def test_product_loop_executes_two_jobs_concurrently_and_isolates_failure(self):
        jobs = [
            AgentJob("parallel-fail", "computer.processes", {}),
            AgentJob("parallel-ok", "computer.file_stat", {"path": str(self.workspace)}),
        ]
        plane = Mock()
        plane.recover_pending_reports.return_value = 0
        plane.pair_if_needed.return_value = False
        plane.claim_next_job.side_effect = lambda: jobs.pop(0) if jobs else None
        busy_heartbeat_observed = threading.Event()

        def observe_heartbeat(*_args, **kwargs):
            if kwargs.get("status") == "busy":
                busy_heartbeat_observed.set()

        plane.heartbeat.side_effect = observe_heartbeat
        handlers = {}
        completions = []
        completions_lock = threading.Lock()
        active = [0]
        maximum_active = [0]
        active_lock = threading.Lock()
        rendezvous = threading.Barrier(2, timeout=2.0)

        def execute(_registry, action, _payload):
            with active_lock:
                active[0] += 1
                maximum_active[0] = max(maximum_active[0], active[0])
            try:
                rendezvous.wait()
                # Keep both jobs active until the main loop has a chance to
                # publish the coalesced busy heartbeat. This tests the state
                # transition, not host scheduler latency between two sleeps.
                busy_heartbeat_observed.wait(timeout=2.0)
                time.sleep(0.08)
                if action == "computer.processes":
                    return ActionResult(False, "planned independent failure")
                return ActionResult(True, "independent job completed")
            finally:
                with active_lock:
                    active[0] -= 1

        def complete(completed_job, result):
            with completions_lock:
                completions.append((completed_job.id, result.ok))
                finished = len(completions) == 2
            if finished:
                handlers[signal.SIGTERM]()

        plane.complete.side_effect = complete
        with (
            patch("ordax_dev_agent.control_plane.build_control_plane", return_value=plane),
            patch("ordax_dev_agent.main.start_status_server") as server,
            patch("ordax_dev_agent.main._start_local_watchdog", return_value=None),
            patch("ordax_dev_agent.main._PRODUCT_HEARTBEAT_SECONDS", 0.02),
            patch("ordax_dev_agent.main.signal.signal",
                  side_effect=lambda kind, handler: handlers.__setitem__(kind, handler)),
            patch("ordax_dev_agent.actions.ActionRegistry.execute", new=execute),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(
                run(
                    self.config,
                    device_credential_provider=self.provider,
                    native_access_enabled=lambda: True,
                    status_port=0,
                ),
                0,
            )
            server.return_value.shutdown.assert_called_once_with()

        self.assertEqual(maximum_active[0], 2)
        plane.close.assert_called_once_with()
        self.assertCountEqual(
            completions,
            [("parallel-fail", False), ("parallel-ok", True)],
        )
        self.assertTrue(
            busy_heartbeat_observed.is_set(),
            "busy heartbeat must be published while both jobs remain active",
        )
        busy_heartbeats = [
            call for call in plane.heartbeat.call_args_list
            if call.kwargs.get("status") == "busy"
        ]
        self.assertTrue(
            busy_heartbeats,
            "main Product heartbeat must remain live while jobs execute",
        )


if __name__ == "__main__":
    unittest.main()
