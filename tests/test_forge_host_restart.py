"""forge.host_restart: graceful Forge Host restart through the edition launcher."""

from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from ordax_dev_agent.forge_host_actions import ForgeHostActions, _ForgeHostRestartError

ORIGIN = "http://127.0.0.1:47820"


class ForgeHostRestartTests(unittest.TestCase):
    def setUp(self):
        self.actions = ForgeHostActions()
        # The handler fails closed without agent config; the repo lookup
        # itself is mocked, so any config object works here.
        self.actions.config = SimpleNamespace()

    def _restart(self, payload, **mocks):
        """Call forge_host_restart with the repo/manifest/launcher lookups stubbed."""
        patches = [
            patch(
                "ordax_dev_agent.forge_host_actions.resolve_project_for_repository",
                return_value=SimpleNamespace(root=Path("C:/fake/forge")),
            ),
            patch.object(
                ForgeHostActions,
                "_forge_host_edition_project_name",
                return_value="Achegue-se",
            ),
            patch.object(Path, "is_file", return_value=True),
        ]
        for target, value in mocks.items():
            patches.append(patch.object(ForgeHostActions, target, value))
        with patches[0], patches[1], patches[2]:
            if len(patches) > 3:
                with patches[3]:
                    return self.actions.forge_host_restart(payload)
            return self.actions.forge_host_restart(payload)

    def test_invalid_edition_is_rejected(self):
        result = self._restart({"edition": "Bad Edition!"})
        self.assertFalse(result.ok)
        self.assertIn("edition must match", result.summary)
        result = self._restart({"edition": "acheguese", "extra": 1})
        self.assertFalse(result.ok)
        self.assertIn("unsupported field(s): extra", result.summary)
        result = self._restart({})
        self.assertFalse(result.ok)
        self.assertIn("edition must match", result.summary)

    def test_restart_without_running_host_launches_only(self):
        launcher = MagicMock()
        launcher.poll.return_value = None
        with (
            patch.object(
                ForgeHostActions,
                "_forge_host_find_origin",
                return_value=(None, None),
            ),
            patch.object(
                ForgeHostActions,
                "_forge_host_wait_origin",
                return_value=(9999, ORIGIN),
            ) as wait_origin,
            patch(
                "ordax_dev_agent.forge_host_actions.subprocess.Popen",
                return_value=launcher,
            ) as popen,
        ):
            result = self._restart({"edition": "acheguese"})
        self.assertTrue(result.ok, result.summary)
        self.assertEqual("ordax.forge.host_restart/1", result.data["schema"])
        self.assertEqual("acheguese", result.data["edition"])
        self.assertIsNone(result.data["previous_pid"])
        self.assertEqual(9999, result.data["pid"])
        self.assertEqual(ORIGIN, result.data["origin"])
        self.assertEqual(200, result.data["http_status"])
        self.assertEqual("Achegue-se", result.data["project_name"])
        wait_origin.assert_called_once()
        args = popen.call_args.args[0]
        self.assertIn("-Edition", args)
        self.assertIn("acheguese", args)

    def test_happy_path_shuts_down_then_relaunches(self):
        launcher = MagicMock()
        launcher.poll.return_value = None
        with (
            patch.object(
                ForgeHostActions, "_forge_host_processes", return_value=[7668]
            ),
            patch.object(
                ForgeHostActions,
                "_forge_host_find_origin",
                return_value=(7668, ORIGIN),
            ),
            patch.object(
                ForgeHostActions, "_forge_host_shutdown", return_value=True
            ) as shutdown,
            patch.object(
                ForgeHostActions, "_forge_host_wait_pid_exit", return_value=True
            ),
            patch.object(
                ForgeHostActions,
                "_forge_host_wait_origin",
                return_value=(1234, ORIGIN),
            ),
            patch(
                "ordax_dev_agent.forge_host_actions.subprocess.Popen",
                return_value=launcher,
            ),
        ):
            result = self._restart({"edition": "acheguese"})
        self.assertTrue(result.ok, result.summary)
        self.assertEqual(7668, result.data["previous_pid"])
        self.assertEqual(1234, result.data["pid"])
        shutdown.assert_called_once_with(ORIGIN)

    def test_shutdown_timeout_aborts_without_forcing(self):
        launcher = MagicMock()
        with (
            patch.object(
                ForgeHostActions, "_forge_host_processes", return_value=[7668]
            ),
            patch.object(
                ForgeHostActions,
                "_forge_host_find_origin",
                return_value=(7668, ORIGIN),
            ),
            patch.object(
                ForgeHostActions, "_forge_host_shutdown", return_value=True
            ),
            patch.object(
                ForgeHostActions, "_forge_host_wait_pid_exit", return_value=False
            ),
            patch(
                "ordax_dev_agent.forge_host_actions.subprocess.Popen",
                return_value=launcher,
            ) as popen,
        ):
            result = self._restart({"edition": "acheguese"})
        self.assertFalse(result.ok)
        self.assertIn("did not stop within 30 seconds", result.summary)
        popen.assert_not_called()

    def test_multiple_hosts_are_rejected(self):
        with (
            patch.object(
                ForgeHostActions,
                "_forge_host_find_origin",
                side_effect=_ForgeHostRestartError("forge_host_restart_multiple_hosts"),
            ),
        ):
            result = self._restart({"edition": "acheguese"})
        self.assertFalse(result.ok)
        self.assertIn("forge_host_restart_multiple_hosts", result.summary)

    def test_unverified_origin_is_rejected(self):
        with (
            patch.object(
                ForgeHostActions,
                "_forge_host_find_origin",
                side_effect=_ForgeHostRestartError("forge host origin could not be verified"),
            ),
        ):
            result = self._restart({"edition": "acheguese"})
        self.assertFalse(result.ok)
        self.assertIn("forge host origin could not be verified", result.summary)

    def test_launch_timeout_is_a_failure(self):
        launcher = MagicMock()
        launcher.poll.return_value = None
        with (
            patch.object(
                ForgeHostActions,
                "_forge_host_find_origin",
                return_value=(None, None),
            ),
            patch.object(
                ForgeHostActions,
                "_forge_host_wait_origin",
                return_value=None,
            ),
            patch(
                "ordax_dev_agent.forge_host_actions.subprocess.Popen",
                return_value=launcher,
            ),
        ):
            result = self._restart({"edition": "acheguese"})
        self.assertFalse(result.ok)
        self.assertIn("did not answer within 180 seconds after relaunch", result.summary)

    def test_same_pid_after_relaunch_is_rejected(self):
        launcher = MagicMock()
        launcher.poll.return_value = None
        with (
            patch.object(
                ForgeHostActions, "_forge_host_processes", return_value=[7668]
            ),
            patch.object(
                ForgeHostActions,
                "_forge_host_find_origin",
                return_value=(7668, ORIGIN),
            ),
            patch.object(
                ForgeHostActions, "_forge_host_shutdown", return_value=True
            ),
            patch.object(
                ForgeHostActions, "_forge_host_wait_pid_exit", return_value=True
            ),
            patch.object(
                ForgeHostActions,
                "_forge_host_wait_origin",
                return_value=(7668, ORIGIN),
            ),
            patch(
                "ordax_dev_agent.forge_host_actions.subprocess.Popen",
                return_value=launcher,
            ),
        ):
            result = self._restart({"edition": "acheguese"})
        self.assertFalse(result.ok)
        self.assertIn("did not produce a new process", result.summary)


if __name__ == "__main__":
    unittest.main()
