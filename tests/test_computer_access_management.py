from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ordax_dev_agent.computer_filesystem_actions import (
    _host_administrative_status,
    computer_access_management_status,
    update_computer_access_policy,
)
from ordax_dev_agent.config import AgentConfig


class ComputerAccessManagementTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.allowed = self.root / "allowed"
        self.allowed.mkdir()
        self.settings = self.state / "agent-settings.json"
        self.settings.write_text(json.dumps({
            "control_plane_protocol": "cloudflare-v3",
            "computer_access": {
                "enabled": True,
                "full_access": True,
                "full_filesystem": True,
                "allowed_roots": [str(self.allowed)],
                "allowed_applications": [],
            },
        }), encoding="utf-8")
        self.config = AgentConfig(
            agent_name="test", poll_seconds=0.25, state_dir=self.state,
            agent_repo_path=self.root / "agent", hordax_path=self.root / "hordax",
            bridge_path=self.root / "bridge", workspace_root=self.allowed,
            projects={}, default_project="missing", device_id="device-management-test",
        )

    def test_host_admin_status_is_not_applicable_off_windows(self) -> None:
        with patch("ordax_dev_agent.computer_filesystem_actions.sys.platform", "linux"):
            self.assertEqual(
                {"windows_administrator": None, "state": "not_applicable"},
                _host_administrative_status(),
            )

    def test_host_admin_status_reports_actual_windows_token(self) -> None:
        with patch("ordax_dev_agent.computer_filesystem_actions.sys.platform", "win32"), patch(
            "ordax_dev_agent.computer_filesystem_actions.ctypes.windll", create=True
        ) as windll:
            for token, state in ((0, "limited"), (1, "administrator")):
                windll.shell32.IsUserAnAdmin.return_value = token
                self.assertEqual(
                    {"windows_administrator": bool(token), "state": state},
                    _host_administrative_status(),
                )
            windll.shell32.IsUserAnAdmin.side_effect = OSError("unavailable")
            self.assertEqual(
                {"windows_administrator": None, "state": "unverified"},
                _host_administrative_status(),
            )

    def test_status_never_reads_legacy_local_permissions_as_authority(self) -> None:
        status = computer_access_management_status(self.config)
        self.assertFalse(status["enabled"])
        self.assertFalse(status["full_access"])
        self.assertFalse(status["full_filesystem"])
        self.assertEqual([], status["allowed_roots"])
        self.assertEqual([], status["allowed_applications"])
        self.assertEqual("account_device_activation", status["authorization_source"])
        self.assertTrue(status["activation_required"])
        self.assertIn("host_administrative_status", status)
        self.assertNotIn("settings_path", status)
        self.assertNotIn("revision", status)

    def test_environment_variables_cannot_grant_computer_access(self) -> None:
        with patch.dict("os.environ", {
            "ORDAX_COMPUTER_ACCESS_ENABLED": "1",
            "ORDAX_COMPUTER_FULL_ACCESS": "1",
            "ORDAX_COMPUTER_FULL_FILESYSTEM": "1",
            "ORDAX_COMPUTER_ALLOWED_ROOTS": str(self.allowed),
            "ORDAX_COMPUTER_ALLOWED_APPLICATIONS": "tool.exe",
        }, clear=False):
            status = computer_access_management_status(self.config)
        self.assertFalse(status["enabled"])
        self.assertFalse(status["full_access"])
        self.assertFalse(status["full_filesystem"])
        self.assertEqual([], status["allowed_roots"])
        self.assertEqual([], status["allowed_applications"])
        self.assertTrue(status["activation_required"])

    def test_local_permission_mutation_is_removed(self) -> None:
        with self.assertRaisesRegex(PermissionError, "OrdaX Account device activation"):
            update_computer_access_policy(self.config, {
                "enabled": True, "full_access": True, "full_filesystem": True,
            })
        raw = json.loads(self.settings.read_text(encoding="utf-8"))
        self.assertTrue(raw["computer_access"]["full_access"])
        # Old values may remain on disk during upgrade, but they cannot grant access.

if __name__ == "__main__":
    unittest.main()
