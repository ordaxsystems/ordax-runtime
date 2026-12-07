"""mode="window" screenshot contracts, independent from a Windows desktop.

Covers the fail-closed validation of the new handle-targeted capture
(missing/invalid handle, unknown window, minimized window, PID mismatch)
and the success wiring (handle/pid/mode in the result, no composited-screen
grab). The real PrintWindow/GDI capture itself can only run on Windows and
is exercised live on the device; here it is injected as a fake.
"""
from __future__ import annotations

import ctypes
import tempfile
import unittest
from ctypes import wintypes
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image, ImageGrab
from ordax_dev_agent import product_mcp_handlers as handlers
from ordax_dev_agent import product_mcp_server as server
from ordax_dev_agent.computer_control_actions import ComputerControlActions
from ordax_dev_agent.product_gateway import PRODUCT_ACTIONS


class FakeComputer(ComputerControlActions):
    def __init__(self, root: Path) -> None:
        self.config = SimpleNamespace(state_dir=root)

    @staticmethod
    def _windows_only() -> None:
        pass


def _fill_pid(pid_value: int):
    def _fill(hwnd, ref):
        ctypes.cast(ref, ctypes.POINTER(wintypes.DWORD)).contents.value = pid_value
        return 7  # owning thread id; only the filled PID matters here

    return _fill


class WindowScreenshotTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.fake = FakeComputer(Path(self.root.name))
        self.user32 = Mock()
        self.user32.IsWindow.return_value = True
        self.user32.IsIconic.return_value = False
        self.user32.GetWindowThreadProcessId.side_effect = _fill_pid(4242)
        self.fake._user32 = Mock(return_value=self.user32)
        self.captured = (Image.new("RGB", (640, 480), (10, 20, 30)), "printwindow")
        self.fake._capture_window_image = Mock(return_value=self.captured)

    def test_window_mode_requires_handle(self):
        result = self.fake.computer_screenshot({"mode": "window"})
        self.assertFalse(result.ok)
        self.assertEqual(result.data["error_code"], "window_handle_required")
        self.fake._capture_window_image.assert_not_called()

    def test_window_mode_rejects_invalid_handle(self):
        for bad in ("not-a-handle", "0xZZZ", "0x0", "0"):
            with self.subTest(handle=bad):
                result = self.fake.computer_screenshot({"mode": "window", "handle": bad})
                self.assertFalse(result.ok)
                self.assertEqual(result.data["error_code"], "window_handle_invalid")
        self.fake._capture_window_image.assert_not_called()

    def test_window_mode_treats_blank_handle_as_missing(self):
        result = self.fake.computer_screenshot({"mode": "window", "handle": "  "})
        self.assertFalse(result.ok)
        self.assertEqual(result.data["error_code"], "window_handle_required")

    def test_window_mode_rejects_unknown_window(self):
        self.user32.IsWindow.return_value = False
        result = self.fake.computer_screenshot({"mode": "window", "handle": "0x200"})
        self.assertFalse(result.ok)
        self.assertEqual(result.data["error_code"], "window_not_found")
        self.assertEqual(result.data["handle"], "0x200")
        self.fake._capture_window_image.assert_not_called()

    def test_minimized_window_is_an_explicit_error_not_a_black_image(self):
        self.user32.IsIconic.return_value = True
        result = self.fake.computer_screenshot({"mode": "window", "handle": "0x200"})
        self.assertFalse(result.ok)
        self.assertEqual(result.data["error_code"], "window_minimized_not_capturable")
        self.assertIn("minimized", result.summary)
        self.fake._capture_window_image.assert_not_called()

    def test_window_mode_captures_target_and_reports_handle_pid_mode(self):
        with patch.object(ImageGrab, "grab") as grab:
            result = self.fake.computer_screenshot({"mode": "window", "handle": "0x200"})
        self.assertTrue(result.ok, result.summary)
        grab.assert_not_called()  # never a composited-screen grab
        self.fake._capture_window_image.assert_called_once_with(0x200)
        data = result.data
        self.assertEqual(data["mode"], "window")
        self.assertEqual(data["handle"], "0x200")
        self.assertEqual(data["pid"], 4242)
        self.assertEqual(data["capture_method"], "printwindow")
        self.assertEqual((data["width"], data["height"]), (640, 480))
        self.assertTrue(Path(data["image_path"]).is_file())

    def test_window_mode_with_preview_reuses_the_same_capture(self):
        result = self.fake.computer_screenshot(
            {"mode": "window", "handle": "0x200", "include_preview": True}
        )
        self.assertTrue(result.ok, result.summary)
        self.assertEqual(result.data["mime_type"], "image/jpeg")
        self.fake._capture_window_image.assert_called_once_with(0x200)

    def test_window_mode_verifies_expected_pid_when_given(self):
        result = self.fake.computer_screenshot(
            {"mode": "window", "handle": "0x200", "expected_pid": 4242}
        )
        self.assertTrue(result.ok, result.summary)
        self.assertEqual(result.data["pid"], 4242)

        result = self.fake.computer_screenshot(
            {"mode": "window", "handle": "0x200", "expected_pid": 9999}
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.data["error_code"], "window_pid_mismatch")
        self.assertEqual(result.data["pid"], 4242)
        self.assertEqual(result.data["expected_pid"], 9999)

    def test_window_mode_rejects_non_integer_expected_pid(self):
        result = self.fake.computer_screenshot(
            {"mode": "window", "handle": "0x200", "expected_pid": "4242"}
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.data["error_code"], "window_pid_invalid")

    def test_desktop_and_active_window_modes_are_unchanged(self):
        with patch.object(
            ImageGrab, "grab", return_value=Image.new("RGB", (1280, 800), (1, 2, 3))
        ):
            result = self.fake.computer_screenshot({"mode": "desktop"})
        self.assertTrue(result.ok, result.summary)
        self.assertEqual(result.data["mode"], "desktop")
        self.assertNotIn("handle", result.data)
        self.assertNotIn("pid", result.data)
        self.fake._capture_window_image.assert_not_called()

    def test_unknown_mode_still_rejected(self):
        result = self.fake.computer_screenshot({"mode": "fullscreen"})
        self.assertFalse(result.ok)
        self.assertIn("active_window or window", result.summary)


class WindowCaptureRouteTests(unittest.TestCase):
    def test_gateway_declares_window_target_fields(self):
        shot = PRODUCT_ACTIONS["computer.screenshot"]
        self.assertTrue({"mode", "include_preview", "handle", "expected_pid"}.issubset(
            shot.allowed_fields
        ))
        typed = PRODUCT_ACTIONS["computer.type"]
        self.assertEqual(
            typed.allowed_fields, frozenset({"text", "handle", "expected_pid", "mode"})
        )

    def test_server_screenshot_forwards_handle_and_pid(self):
        with patch.object(server, "_invoke", return_value={"status": "succeeded"}) as fn:
            result = server.computer_screenshot(
                "dev-1", mode="window", handle="0x200", expected_pid=4242
            )
        self.assertEqual(result["status"], "succeeded")
        args = fn.call_args.kwargs["arguments"]
        self.assertEqual(args["mode"], "window")
        self.assertEqual(args["handle"], "0x200")
        self.assertEqual(args["expected_pid"], 4242)

    def test_server_screenshot_omits_unset_target_fields(self):
        with patch.object(server, "_invoke", return_value={}) as fn:
            server.computer_screenshot("dev-1")
        args = fn.call_args.kwargs["arguments"]
        self.assertEqual(args, {"mode": "desktop", "include_preview": False})

    def test_server_type_forwards_target_without_global_fallback(self):
        with patch.object(server, "_invoke", return_value={"status": "succeeded"}) as fn:
            result = server.computer_type(
                "dev-1", "hello", handle="0x200", expected_pid=4242
            )
        self.assertEqual(result["status"], "succeeded")
        args = fn.call_args.kwargs["arguments"]
        self.assertEqual(args["text"], "hello")
        self.assertEqual(args["handle"], "0x200")
        self.assertEqual(args["expected_pid"], 4242)
        self.assertEqual(args["mode"], "background")

    def test_handlers_mirror_the_server_target_parameters(self):
        with patch.object(handlers, "_invoke", return_value={}) as fn:
            handlers.computer_screenshot(
                "dev-1", "demo", mode="window", handle="0x200", expected_pid=4242
            )
        args = fn.call_args.kwargs["arguments"]
        self.assertEqual(args["handle"], "0x200")
        self.assertEqual(args["expected_pid"], 4242)
        with patch.object(handlers, "_invoke", return_value={}) as fn:
            handlers.computer_type(
                "dev-1", "demo", "hello", handle="0x200", expected_pid=4242
            )
        args = fn.call_args.kwargs["arguments"]
        self.assertEqual(args["handle"], "0x200")
        self.assertEqual(args["expected_pid"], 4242)
        self.assertEqual(args["mode"], "background")


if __name__ == "__main__":
    unittest.main()
