from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from ordax_dev_agent.actions import ActionRegistry
from ordax_dev_agent.config import AgentConfig
from ordax_dev_agent.models import ActionResult
from ordax_dev_agent.product_action_scope import COMPUTER_DEVICE_ACTIONS


class ComputerDispatchPolicyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.registry = ActionRegistry(AgentConfig(
            agent_name="test", poll_seconds=0.25, state_dir=root / "state",
            agent_repo_path=root / "agent", hordax_path=root / "hordax",
            bridge_path=root / "bridge", workspace_root=root,
            projects={}, default_project="missing",
        ))
        self.settings = self.registry.config.state_dir / "agent-settings.json"
        self.settings.parent.mkdir(parents=True, exist_ok=True)

    def policy(self, enabled):
        self.settings.write_text(json.dumps({"computer_access": {
            "enabled": enabled, "full_access": True,
        }}), encoding="utf-8")

    def test_missing_account_grant_blocks_every_device_handler_before_side_effects(self):
        # Even a local settings file claiming full access cannot mint the
        # account-owned, device-bound grant.
        self.policy(True)
        for action in COMPUTER_DEVICE_ACTIONS - {"computer.access_status"}:
            with self.subTest(action=action):
                handler = Mock(return_value=ActionResult(True, "should not run"))
                self.registry._actions[action] = handler
                result = self.registry.execute(action, {})
                self.assertFalse(result.ok)
                self.assertIn("active Account device grant", result.summary)
                handler.assert_not_called()

    def test_local_policy_changes_never_grant_or_revoke_account_activation(self):
        handler = Mock(return_value=ActionResult(True, "observed"))
        self.registry._actions["computer.screen_info"] = handler
        for enabled in (True, False, True):
            self.policy(enabled)
            result = self.registry.execute("computer.screen_info", {})
            self.assertFalse(result.ok)
            self.assertIn("active Account device grant", result.summary)
        handler.assert_not_called()

    def test_environment_disable_overrides_saved_full_access(self):
        self.policy(True)
        with patch.dict("os.environ", {"ORDAX_COMPUTER_ACCESS_ENABLED": "false"}):
            self.assertFalse(self.registry.execute("computer.screen_info", {}).ok)

    def test_invalid_settings_fail_closed_and_owner_status_stays_readable(self):
        self.settings.write_text("{invalid", encoding="utf-8")
        self.assertFalse(self.registry.execute("computer.screen_info", {}).ok)
        activity = self.registry.execute("computer.activity_status", {})
        self.assertTrue(activity.ok)
        self.assertFalse(activity.data["active"])
        self.policy(False)
        access = self.registry.execute("computer.access_status", {})
        activity = self.registry.execute("computer.activity_status", {})
        self.assertTrue(access.ok)
        self.assertFalse(access.data["enabled"])
        self.assertTrue(activity.ok)
        self.assertFalse(activity.data["active"])


if __name__ == "__main__":
    unittest.main()
