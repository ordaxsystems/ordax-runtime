"""Device-scoped terminal, sharing project executor without synthetic project."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ordax_dev_agent.developer_actions import DeveloperActions
from ordax_dev_agent.models import ActionResult


class Harness(DeveloperActions):
    def __init__(self):
        self.config = object()


class DeviceTerminalExecTests(unittest.TestCase):
    def setUp(self):
        self.actions = Harness()
        self.full = patch(
            "ordax_dev_agent.computer_filesystem_actions.effective_computer_access_policy",
            return_value=SimpleNamespace(enabled=True, full_access=True),
        )
        self.full.start()
        self.addCleanup(self.full.stop)

    def test_device_terminal_uses_shared_runner_without_project(self):
        with tempfile.TemporaryDirectory() as root, patch(
            "ordax_dev_agent.developer_actions._run",
            return_value=ActionResult(True, "command completed", {
                "stdout": "OK", "stderr": "", "returncode": 0,
                "command": ["python", "--version"], "timed_out": False,
            }),
        ) as runner:
            result = self.actions.computer_terminal_exec({
                "argv": ["python", "--version"], "cwd": root, "timeout_seconds": 15,
            })
        self.assertTrue(result.ok)
        self.assertNotIn("project", result.data)
        self.assertNotIn("command", result.data)
        self.assertEqual(result.data["stdout"], "OK")
        self.assertEqual(runner.call_args.kwargs["timeout"], 15)

    def test_foreground_timeout_defaults_to_one_minute_and_allows_explicit_longer_wait(self):
        # A Product claim remains single-flight until its foreground process
        # exits. Long jobs should instead use the existing process supervisor.
        for requested, expected in (({}, 60), ({"timeout_seconds": 1800}, 1800)):
            with self.subTest(timeout=expected), patch(
                "ordax_dev_agent.developer_actions._run",
                return_value=ActionResult(True, "command completed", {
                    "stdout": "OK", "stderr": "", "returncode": 0, "timed_out": False,
                }),
            ) as runner:
                result = self.actions.computer_terminal_exec({
                    "argv": ["python", "--version"], **requested,
                })
                self.assertTrue(result.ok)
                self.assertEqual(runner.call_args.kwargs["timeout"], expected)

    def test_terminal_requires_account_device_activation(self):
        with patch(
            "ordax_dev_agent.computer_filesystem_actions.effective_computer_access_policy",
            return_value=SimpleNamespace(enabled=True, full_access=False),
        ), patch("ordax_dev_agent.developer_actions._run") as runner:
            result = self.actions.computer_terminal_exec({"argv": ["echo", "NEVER"]})
            self.assertFalse(result.ok)
            self.assertEqual(result.data["error_code"], "account_device_activation_required")
            runner.assert_not_called()

    def test_reject_relative_cwd_before_exec(self):
        with patch("ordax_dev_agent.developer_actions._run") as runner:
            result = self.actions.computer_terminal_exec({"argv": ["echo", "NEVER"], "cwd": "relative"})
            self.assertFalse(result.ok)
            runner.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32", "Windows cmd.exe command-line quoting")
    def test_windows_shell_preserves_quotes_around_existing_path(self):
        # Reproduces the installed DEV bug: cmd.exe /s /c received a list
        # with a quoted path as its final argument; the file existed, but
        # the child saw literal quotes and silently skipped the IF body.
        with tempfile.TemporaryDirectory(prefix="ORDAX shell quoted ") as root:
            probe = Path(root) / "probe file.txt"
            probe.write_text("present", encoding="utf-8")
            result = self.actions.computer_terminal_exec({
                "cwd": root,
                "shell": True,
                "command": f'if exist "{probe}" (echo ORDAX_QUOTED_PATH_OK)',
            })
        self.assertTrue(result.ok, result.summary)
        self.assertIn("ORDAX_QUOTED_PATH_OK", result.data["stdout"])
        self.assertEqual(result.data["returncode"], 0)
        self.assertNotIn("command", result.data)

    def test_shell_command_and_argv_are_mutually_exclusive(self):
        with patch("ordax_dev_agent.developer_actions._run") as runner:
            result = self.actions.computer_terminal_exec({"argv": ["echo"], "command": "test", "shell": True})
            self.assertFalse(result.ok)
            runner.assert_not_called()

    def test_runner_launch_error_has_sanitized_receipt(self):
        with patch("ordax_dev_agent.developer_actions._run", side_effect=OSError("secret-path-in-error")):
            result = self.actions.computer_terminal_exec({"argv": ["missing-command"]})
        self.assertFalse(result.ok)
        self.assertEqual(result.data["error_code"], "terminal_launch_failed")
        self.assertNotIn("secret-path-in-error", str(result.data))


if __name__ == "__main__":
    unittest.main()
