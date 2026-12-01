from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ordax_dev_agent.computer_filesystem_actions import (
    _path_allowed,
    effective_computer_access_policy,
    load_computer_access_policy,
    update_computer_access_policy,
)
from ordax_dev_agent.computer_activity import bind_product_execution_provenance
from ordax_dev_agent.product_action_scope import (COMPUTER_DEVICE_ACTIONS, DEVICE_BLENDER_ACTIONS,
    REPOSITORY_CATALOG_DEVICE_ACTIONS)
from ordax_dev_agent.config import AgentConfig


class ComputerFullAccessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.allowed = self.root / "allowed"
        self.allowed.mkdir()
        self.outside = self.root / "outside"
        self.outside.mkdir()
        self.app = self.root / "example.exe"
        self.app.write_bytes(b"demo")
        # Even a legacy local configuration with Full Access enabled is ignored.
        (self.state / "agent-settings.json").write_text(
            json.dumps({
                "computer_access": {
                    "enabled": True,
                    "full_access": True,
                    "full_filesystem": True,
                    "allowed_roots": [str(self.allowed), str(self.outside)],
                    "allowed_applications": [str(self.app)],
                }
            }),
            encoding="utf-8",
        )
        self.config = AgentConfig(
            agent_name="test",
            poll_seconds=0.25,
            state_dir=self.state,
            agent_repo_path=self.root / "agent",
            hordax_path=self.root / "hordax",
            bridge_path=self.root / "bridge",
            workspace_root=self.allowed,
            projects={},
            default_project="missing",
            device_id="computer-activation-test",
        )

    def test_local_settings_and_environment_never_activate_computer_access(self) -> None:
        for env in ({}, {
            "ORDAX_COMPUTER_ACCESS_ENABLED": "1",
            "ORDAX_COMPUTER_FULL_ACCESS": "1",
            "ORDAX_COMPUTER_FULL_FILESYSTEM": "1",
            "ORDAX_COMPUTER_ALLOWED_ROOTS": str(self.outside),
            "ORDAX_COMPUTER_ALLOWED_APPLICATIONS": str(self.app),
        }):
            with patch.dict("os.environ", env, clear=False):
                policy = effective_computer_access_policy(self.config)
            self.assertFalse(policy.enabled)
            self.assertFalse(policy.full_access)
            self.assertFalse(policy.full_filesystem)
            self.assertFalse(_path_allowed(self.outside.resolve(), policy))
            self.assertFalse(policy.application_allowed(self.app))
        self.assertFalse(load_computer_access_policy(self.config).enabled)

    def test_account_activation_grants_full_device_access_and_revocation_removes_it(self) -> None:
        with bind_product_execution_provenance(
            request_id="req-computer-activation",
            subject_id="user:test",
            device_id="computer-activation-test",
            space_id=None,
            grant_id="grant-full-device",
            action="computer.terminal_exec",
            actions=COMPUTER_DEVICE_ACTIONS | DEVICE_BLENDER_ACTIONS | REPOSITORY_CATALOG_DEVICE_ACTIONS,
        ):
            activated = effective_computer_access_policy(self.config)
            self.assertTrue(activated.enabled)
            self.assertTrue(activated.full_access)
            self.assertTrue(activated.full_filesystem)
            self.assertTrue(_path_allowed(self.outside.resolve(), activated))
            self.assertTrue(activated.application_allowed(self.app))
            # Runtime state and Account credentials stay protected from filesystem writes.
            self.assertFalse(_path_allowed(self.state.resolve(), activated))

        revoked = effective_computer_access_policy(self.config)
        self.assertFalse(revoked.full_access)
        self.assertFalse(revoked.full_filesystem)
        self.assertFalse(_path_allowed(self.outside.resolve(), revoked))

    def test_partial_or_other_device_grants_do_not_enable_full_computer_access(self) -> None:
        with bind_product_execution_provenance(
            request_id="req-computer-partial",
            subject_id="user:test",
            device_id="computer-activation-test",
            space_id=None,
            grant_id="grant-partial",
            action="computer.text_read",
            actions=frozenset({"computer.text_read"}),
        ):
            partial = effective_computer_access_policy(self.config)
            self.assertFalse(partial.full_access)
            self.assertFalse(_path_allowed(self.outside.resolve(), partial))

        with bind_product_execution_provenance(
            request_id="req-computer-other-device",
            subject_id="user:test",
            device_id="another-computer",
            space_id=None,
            grant_id="grant-other-device",
            action="computer.terminal_exec",
            actions=COMPUTER_DEVICE_ACTIONS | DEVICE_BLENDER_ACTIONS | REPOSITORY_CATALOG_DEVICE_ACTIONS,
        ):
            other_device = effective_computer_access_policy(self.config)
            self.assertFalse(other_device.full_access)
            self.assertFalse(_path_allowed(self.outside.resolve(), other_device))

    def test_native_desktop_uses_account_grant_not_local_settings_or_environment(self) -> None:
        from dataclasses import replace

        native = replace(self.config, computer_access_source="native-desktop")
        with patch.dict("os.environ", {
            "ORDAX_COMPUTER_ACCESS_ENABLED": "1",
            "ORDAX_COMPUTER_FULL_ACCESS": "1",
            "ORDAX_COMPUTER_FULL_FILESYSTEM": "1",
        }, clear=False):
            inactive = effective_computer_access_policy(native)
        self.assertFalse(inactive.enabled)
        self.assertFalse(inactive.full_access)
        self.assertFalse(_path_allowed(self.outside.resolve(), inactive))

        with bind_product_execution_provenance(
            request_id="req-native-account-activation",
            subject_id="user:test",
            device_id="computer-activation-test",
            space_id=None,
            grant_id="grant-native-full-device",
            action="computer.terminal_exec",
            actions=COMPUTER_DEVICE_ACTIONS | DEVICE_BLENDER_ACTIONS | REPOSITORY_CATALOG_DEVICE_ACTIONS,
        ):
            with patch.dict("os.environ", {
                "ORDAX_COMPUTER_ACCESS_ENABLED": "0",
                "ORDAX_COMPUTER_FULL_ACCESS": "0",
                "ORDAX_COMPUTER_FULL_FILESYSTEM": "0",
            }, clear=False):
                activated = effective_computer_access_policy(native)
        self.assertTrue(activated.enabled)
        self.assertTrue(activated.full_access)
        self.assertTrue(activated.full_filesystem)
        self.assertTrue(_path_allowed(self.outside.resolve(), activated))
        self.assertFalse(_path_allowed(self.state.resolve(), activated))

    def test_local_permission_mutation_is_removed(self) -> None:
        with self.assertRaisesRegex(PermissionError, "OrdaX Account device activation"):
            update_computer_access_policy(self.config, {"enabled": True, "full_access": True})


if __name__ == "__main__":
    unittest.main()
