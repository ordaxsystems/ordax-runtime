"""UI Automation background-click contract: validate first, never guess."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from ordax_dev_agent.computer_background_click import (
    click_background_uia, validate_click_request,
)
from ordax_dev_agent.computer_background_input import UnsupportedBackgroundTarget
from ordax_dev_agent.computer_control_actions import ComputerControlActions


class BackgroundClickValidationTests(unittest.TestCase):
    def setUp(self):
        self.payload = {
            "mode": "background", "handle": "0xD015A",
            "expected_pid": 15392, "control_name": "SELECT",
            "button": "left", "clicks": 1,
        }

    def test_exact_target_required(self):
        self.assertEqual(
            validate_click_request(self.payload),
            (0xD015A, 15392, "SELECT", None, None),
        )
        self.assertEqual(
            validate_click_request(
                {**self.payload, "control_name": None, "x": 20, "y": 10}),
            (0xD015A, 15392, None, 20, 10),
        )
        for bad in (
            {"mode": "background", "control_name": "SELECT"},
            {**self.payload, "expected_pid": "15392"},
            {**self.payload, "expected_pid": True},
            {**self.payload, "handle": "invalid"},
            {**self.payload, "handle": "0x0"},
            {**self.payload, "control_name": ""},
            {**self.payload, "control_name": "SEL\nECT"},
            {**self.payload, "control_name": "A" * 129},
            {**self.payload, "mode": "foreground"},
            {**self.payload, "button": "right"},
            {**self.payload, "clicks": 2},
            {**self.payload, "control_name": "SELECT", "x": 20},
            {**self.payload, "control_name": None},
            {**self.payload, "control_name": None, "x": -1, "y": 10},
            {**self.payload, "control_name": None, "x": 20},
            {**self.payload, "unknown_field": 1},
        ):
            with self.subTest(bad=bad), self.assertRaises(UnsupportedBackgroundTarget):
                validate_click_request(bad)

    def test_non_windows_never_dispatches(self):
        with patch("ordax_dev_agent.computer_background_click.os.name", "posix"):
            with self.assertRaisesRegex(UnsupportedBackgroundTarget, "windows_only"):
                click_background_uia(self.payload)

    def test_background_click_routes_to_uia_not_global_mouse(self):
        receipt = {"mode": "background", "action_dispatched": True,
                   "side_effect_verified": False}
        with patch("ordax_dev_agent.computer_background_click.click_background_uia",
                   return_value=receipt) as backend, patch.object(
                       ComputerControlActions, "_user32",
                       side_effect=AssertionError("must not call global user32")):
            result = ComputerControlActions().computer_click(self.payload)
        self.assertTrue(result.ok)
        self.assertFalse(result.data["side_effect_verified"])
        backend.assert_called_once_with(self.payload)

    def test_control_text_still_routes_to_native_button(self):
        button_payload = {**self.payload, "control_name": None,
                          "control_text": "SELECT"}
        receipt = {"mode": "background", "action_dispatched": True,
                   "side_effect_verified": False}
        with patch("ordax_dev_agent.computer_background_button.click_background_button",
                   return_value=receipt) as button_backend, patch(
                       "ordax_dev_agent.computer_background_click.click_background_uia",
                       side_effect=AssertionError("must not call UIA")):
            result = ComputerControlActions().computer_click(button_payload)
        self.assertTrue(result.ok)
        button_backend.assert_called_once_with(button_payload)

    def test_two_targets_fail_closed(self):
        payload = {**self.payload, "control_text": "SELECT"}
        result = ComputerControlActions().computer_click(payload)
        self.assertFalse(result.ok)
        self.assertEqual(result.data["error_code"], "background_click_target_ambiguous")
        self.assertFalse(result.data["action_dispatched"])

    def test_no_target_fails_closed(self):
        payload = {"mode": "background", "handle": "0xD015A", "expected_pid": 15392}
        result = ComputerControlActions().computer_click(payload)
        self.assertFalse(result.ok)
        self.assertEqual(result.data["error_code"], "background_click_target_required")

    def test_uia_failure_surfaces_dedicated_code(self):
        with patch("ordax_dev_agent.computer_background_click.click_background_uia",
                   side_effect=UnsupportedBackgroundTarget(
                       "background_click_element_not_found")):
            result = ComputerControlActions().computer_click(self.payload)
        self.assertFalse(result.ok)
        self.assertEqual(result.data["error_code"], "background_click_element_not_found")
        self.assertFalse(result.data["action_dispatched"])


if __name__ == "__main__":
    unittest.main()
