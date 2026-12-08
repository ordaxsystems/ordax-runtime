"""Tests for native read-only USB media observation."""
from types import SimpleNamespace
from unittest import TestCase, mock
import json
import subprocess

from ordax_dev_agent.usb_media_actions import USBMediaActions, USB_SCHEMA
from ordax_dev_agent.product_gateway import PRODUCT_ACTIONS
from ordax_dev_agent.product_action_scope import DEVICE_SCOPED_ACTIONS
from ordax_dev_agent.action_contracts import dispatch_device_capability
from ordax_dev_agent.models import ActionResult


class MCPUSBMediaTests(TestCase):
    def setUp(self):
        self.agent = USBMediaActions()
        self.agent.config = SimpleNamespace()

    def test_product_usb_capabilities_are_device_scoped_read_only(self):
        for action in ("usb.list", "usb.inspect"):
            self.assertIn(action, DEVICE_SCOPED_ACTIONS)
            spec = PRODUCT_ACTIONS[action]
            self.assertEqual(spec.effect, "read")
            self.assertFalse(spec.project_required)
            self.assertEqual(dispatch_device_capability(action, {}).action, action)
        self.assertEqual(PRODUCT_ACTIONS["usb.list"].allowed_fields, frozenset())
        self.assertEqual(PRODUCT_ACTIONS["usb.inspect"].allowed_fields,
                         frozenset({"disk_number", "serial"}))
        self.assertNotIn("usb.update", PRODUCT_ACTIONS)
        self.assertNotIn("usb.repair", PRODUCT_ACTIONS)

    def test_invalid_payloads_fail_before_host_query(self):
        with mock.patch.object(self.agent, "_usb_os_read") as query:
            self.assertFalse(self.agent.usb_list({"disk_number": 1}).ok)
            for payload in (
                {},
                {"disk_number": True, "serial": "6699E36B"},
                {"disk_number": 1, "serial": "../../C"},
                {"disk_number": 1, "serial": ""},
                {"disk_number": 1, "serial": "A" * 65},
                {"disk_number": 1, "serial": "6699E36B", "command": "format"},
            ):
                self.assertFalse(self.agent.usb_inspect(payload).ok)
            query.assert_not_called()

    def test_list_requires_usb_readonly_receipt(self):
        valid = {
            "$schema": USB_SCHEMA, "physical_write": False, "device_count": 1,
            "devices": [{
                "disk_number": 1, "usb_serial": "6699E36B", "bus_type": "USB",
                "profile": "usb-readonly", "physical_write": False,
            }],
        }
        self.agent._usb_os_read = mock.Mock(return_value=ActionResult(True, "ok", valid))
        result = self.agent.usb_list({})
        self.assertTrue(result.ok)
        self.agent._usb_os_read.assert_called_once_with("list")

        invalid = dict(valid, device_count=2)
        self.agent._usb_os_read = mock.Mock(return_value=ActionResult(True, "ok", invalid))
        self.assertFalse(self.agent.usb_list({}).ok)

    def test_inspect_requires_exact_disk_serial_and_no_write_authority(self):
        device = {
            "disk_number": 1, "usb_serial": "6699E36B", "bus_type": "USB",
            "physical_write": False, "physical_write_authorized": False,
            "identity_verified": True, "partitions": [],
        }
        receipt = {"$schema": USB_SCHEMA, "physical_write": False,
                   "found": True, "device": device}
        self.agent._usb_os_read = mock.Mock(return_value=ActionResult(True, "ok", receipt))
        result = self.agent.usb_inspect({"disk_number": 1, "serial": "6699E36B"})
        self.assertTrue(result.ok)
        self.agent._usb_os_read.assert_called_once_with("inspect", 1, "6699E36B")

    def test_inspect_rejects_wrong_identity_or_write_flag(self):
        device = {
            "disk_number": 2, "usb_serial": "6699E36B", "bus_type": "USB",
            "physical_write": False, "physical_write_authorized": False,
            "identity_verified": True, "partitions": [],
        }
        receipt = {"$schema": USB_SCHEMA, "physical_write": False,
                   "found": True, "device": device}
        self.agent._usb_os_read = mock.Mock(return_value=ActionResult(True, "ok", receipt))
        self.assertFalse(self.agent.usb_inspect({
            "disk_number": 1, "serial": "6699E36B",
        }).ok)

        device["disk_number"] = 1
        device["physical_write_authorized"] = True
        self.assertFalse(self.agent.usb_inspect({
            "disk_number": 1, "serial": "6699E36B",
        }).ok)

    def test_native_query_is_fixed_read_only_and_validates_schema(self):
        body = {
            "$schema": USB_SCHEMA, "physical_write": False,
            "device_count": 0, "devices": [],
        }
        response = SimpleNamespace(
            returncode=0, stdout=json.dumps(body).encode("utf-8"), stderr=b"",
        )
        with mock.patch("ordax_dev_agent.usb_media_actions.os.name", "nt"), \
             mock.patch.object(self.agent, "_powershell_executable", return_value="powershell.exe"), \
             mock.patch("ordax_dev_agent.usb_media_actions.subprocess.run",
                        return_value=response) as run:
            result = self.agent._usb_os_read("list")
        self.assertTrue(result.ok)
        argv = run.call_args.args[0]
        self.assertEqual(argv[:4], [
            "powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive",
        ])
        self.assertEqual(argv[4], "-Command")
        self.assertIn("Get-Disk", argv[5])
        self.assertIn("physical_write = $false", argv[5])
        self.assertEqual(run.call_args.kwargs["timeout"], 30)
        self.assertEqual(run.call_args.kwargs["stdin"], subprocess.DEVNULL)

    def test_invalid_host_receipt_fails_closed(self):
        response = SimpleNamespace(
            returncode=0, stdout=b'{"$schema":"fake","physical_write":false}',
            stderr=b"",
        )
        with mock.patch("ordax_dev_agent.usb_media_actions.os.name", "nt"), \
             mock.patch.object(self.agent, "_powershell_executable", return_value="powershell.exe"), \
             mock.patch("ordax_dev_agent.usb_media_actions.subprocess.run",
                        return_value=response):
            result = self.agent._usb_os_read("list")
        self.assertFalse(result.ok)
        self.assertFalse(result.data["physical_write"])


if __name__ == "__main__":
    import unittest
    unittest.main()
