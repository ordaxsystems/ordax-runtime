from __future__ import annotations

import unittest

from ordax_dev_agent.models import ActionResult
from ordax_dev_agent.product_gateway import (
    PRODUCT_ACTIONS,
    _sanitize_product_result,
)
from ordax_dev_agent.product_mcp import PRODUCT_MCP_TOOLS


PROCESS_ACTIONS = {
    "process.status",
    "process.list",
    "process.logs",
    "process.start",
    "process.write_stdin",
    "process.stop",
}


class ProductPersistentProcessRemoteTests(unittest.TestCase):
    def test_gateway_exposes_typed_project_scoped_process_actions(self) -> None:
        self.assertTrue(PROCESS_ACTIONS.issubset(PRODUCT_ACTIONS))
        for name in PROCESS_ACTIONS:
            self.assertTrue(PRODUCT_ACTIONS[name].project_required, name)
    def test_mcp_catalog_maps_all_process_tools_without_generic_executor(self) -> None:
        by_action = {tool.action: tool for tool in PRODUCT_MCP_TOOLS}
        self.assertTrue(PROCESS_ACTIONS.issubset(by_action))
        self.assertEqual(by_action["process.status"].effect, "read")
        self.assertEqual(by_action["process.list"].effect, "read")
        self.assertEqual(by_action["process.logs"].effect, "read")
        self.assertEqual(by_action["process.start"].effect, "execute")
        self.assertEqual(by_action["process.write_stdin"].effect, "execute")
        self.assertEqual(by_action["process.stop"].effect, "write")

    @staticmethod
    def _raw_state() -> dict:
        return {
            "process_id": "11111111-1111-1111-1111-111111111111",
            "project": "demo",
            "state": "running",
            "cwd": ".",
            "manager_pid": 999,
            "child_pid": 1000,
            "running": True,
            "ownership_valid": True,
            "token": "secret-ownership-token",
            "argv": ["python", "server.py"],
            "env": {"SECRET": "value"},
            "log_path": "C:/private/process.log",
        }
    def test_process_state_redacts_runtime_ownership_internals(self) -> None:
        result = _sanitize_product_result(
            "process.status",
            ActionResult(True, "status", self._raw_state()),
        )
        self.assertTrue(result.ok)
        self.assertEqual(result.data["child_pid"], 1000)
        for sensitive in ("token", "argv", "env", "log_path", "manager_pid"):
            self.assertNotIn(sensitive, result.data)

    def test_process_list_and_logs_sanitize_nested_state(self) -> None:
        listed = _sanitize_product_result(
            "process.list",
            ActionResult(True, "list", {"project": "demo", "processes": [self._raw_state()]}),
        )
        self.assertEqual(len(listed.data["processes"]), 1)
        self.assertNotIn("token", listed.data["processes"][0])
        logs = _sanitize_product_result(
            "process.logs",
            ActionResult(True, "logs", {
                "process": self._raw_state(), "tail": "ready\n", "size_bytes": 6, "truncated": False,
            }),
        )
        self.assertEqual(logs.data["tail"], "ready\n")
        self.assertNotIn("log_path", logs.data["process"])
    def test_mission_receipt_crosses_product_status_list_and_logs_safely(self) -> None:
        raw = self._raw_state()
        raw.update(
            task_title="Runtime DEV regression",
            mission={"id": "runtime-multichat-proof-20261122", "project_label": "ordax-runtime",
                     "secret": "not-for-product"},
            latest_checkpoint={
                "step": 3, "total": 3, "stage": "handoff", "status": "completed",
                "summary": "verified", "resume_ref": "commit:56dbd194",
                "source": "unverified_child_stdout", "extra": "never-expose",
            },
        )
        result = _sanitize_product_result("computer.process_status", ActionResult(True, "ok", raw))
        self.assertEqual(result.data["title"], "Runtime DEV regression")
        self.assertEqual(result.data["mission"], {
            "id": "runtime-multichat-proof-20261122", "project_label": "ordax-runtime",
        })
        cp = result.data["latest_checkpoint"]
        self.assertEqual((cp["step"], cp["total"], cp["status"]), (3, 3, "completed"))
        self.assertEqual(cp["source"], "unverified_child_stdout")
        self.assertNotIn("extra", cp)
        listed = _sanitize_product_result("computer.process_list", ActionResult(True, "ok", {
            "device_id": "device-123", "processes": [raw],
            "total_registered": 378, "returned": 24, "truncated": True,
            "secret": "remove", "token": "secret",
        }))
        self.assertEqual((listed.data["total_registered"], listed.data["returned"],
                          listed.data["truncated"]), (378, 24, True))
        self.assertEqual(listed.data["processes"][0]["latest_checkpoint"], cp)
        self.assertNotIn("secret", listed.data)
        self.assertNotIn("argv", listed.data["processes"][0])
        logs = _sanitize_product_result("computer.process_logs", ActionResult(True, "ok", {
            "process": raw, "tail": "ready\n", "size_bytes": 6, "truncated": False,
        }))
        self.assertEqual(logs.data["process"]["mission"], result.data["mission"])
        self.assertEqual(logs.data["process"]["latest_checkpoint"], cp)
        self.assertNotIn("log_path", logs.data["process"])

    def test_long_mission_projection_survives_product_status_list_and_logs(self) -> None:
        raw = self._raw_state()
        request_id = "22222222-2222-4222-8222-222222222222"
        device_id = "33333333-3333-4333-8333-333333333333"
        definition = {
            "schema": "ordax.long-mission/1", "objective": "Complete and verify",
            "scope": "Authorized device and project",
            "completion_criteria": ["Tests pass"],
            "steps": [{"id": "verify", "title": "Verify", "completion_criteria": ["Readback passes"]}],
        }
        checkpoint = {
            "step": 1, "total": 1, "stage": "terminal", "status": "completed",
            "step_id": "verify", "idempotency_key": "verify-once",
            "summary": "all checks passed", "resume_ref": "commit:abc123",
            "source": "unverified_child_stdout",
            "manifest_match": True, "terminal_checkpoint_valid": True,
            "untrusted_extra": "must-not-cross",
        }
        raw.update(
            request_id=request_id,
            mission={
                "id": "long-mission-e2e", "project_label": "ordax-runtime",
                "status": "completed", "scope": {"kind": "device", "device_id": device_id},
                "process_id": raw["process_id"], "request_id": request_id,
                "heartbeat_at_unix": 1234567890.0, "last_activity_at_unix": 1234567891.0,
                "verification_required": True, "objective": definition["objective"],
                "scope_description": definition["scope"], "definition": definition,
                "progress": checkpoint, "secret": "must-not-cross",
            },
            latest_checkpoint=checkpoint,
        )
        detail = _sanitize_product_result("computer.process_status", ActionResult(True, "ok", raw))
        self.assertEqual(detail.data["request_id"], request_id)
        mission = detail.data["mission"]
        self.assertEqual(mission["status"], "completed")
        self.assertEqual(mission["request_id"], request_id)
        self.assertEqual(mission["process_id"], raw["process_id"])
        self.assertEqual(mission["scope"], {"kind": "device", "device_id": device_id})
        self.assertEqual(mission["definition"], definition)
        self.assertTrue(mission["verification_required"])
        self.assertTrue(mission["progress"]["manifest_match"])
        self.assertEqual(detail.data["latest_checkpoint"]["idempotency_key"], "verify-once")
        for forbidden in ("secret", "argv", "env", "token", "log_path", "untrusted_extra"):
            self.assertNotIn(forbidden, repr(detail.data))

        listed = _sanitize_product_result("computer.process_list", ActionResult(True, "ok", {
            "device_id": device_id, "processes": [raw],
            "total_registered": 1, "returned": 1, "truncated": False,
        }))
        self.assertEqual(listed.data["processes"][0]["mission"]["status"], "completed")
        logs = _sanitize_product_result("computer.process_logs", ActionResult(True, "ok", {
            "process": raw, "tail": "ready\\n", "size_bytes": 6, "truncated": False,
        }))
        self.assertEqual(logs.data["process"]["request_id"], request_id)

        waiting = {**raw, "mission": {**raw["mission"], "status": "waiting"},
                   "latest_checkpoint": {**checkpoint, "status": "waiting"}}
        result = _sanitize_product_result("computer.process_status", ActionResult(True, "ok", waiting))
        self.assertEqual(result.data["mission"]["status"], "waiting")
        self.assertEqual(result.data["latest_checkpoint"]["status"], "waiting")

    def test_mission_metadata_is_not_accepted_from_arbitrary_nested_data(self) -> None:
        raw = self._raw_state()
        checkpoint = {
            "step": 1, "total": 3, "stage": "setup", "status": "running",
            "summary": "ready", "resume_ref": "commit:abc", "source": "unverified_child_stdout",
        }
        for bad in (
            {"id": "../outside", "project_label": "runtime"},
            {"id": "x", "project_label": "bad label"},
            {"id": "", "project_label": ""},
        ):
            with self.subTest(mission=bad):
                data = _sanitize_product_result("process.status", ActionResult(True, "ok", {
                    **raw, "mission": bad, "latest_checkpoint": checkpoint,
                })).data
                self.assertNotIn("mission", data)
                self.assertNotIn("latest_checkpoint", data)
        for bad in (
            {**checkpoint, "source": "verified"},
            {**checkpoint, "step": True},
            {**checkpoint, "step": 9},
            {**checkpoint, "summary": "control\n"},
            {**checkpoint, "resume_ref": "x" * 161},
        ):
            with self.subTest(checkpoint=bad):
                data = _sanitize_product_result("process.status", ActionResult(True, "ok", {
                    **raw, "mission": {"id": "safe", "project_label": "runtime"},
                    "latest_checkpoint": bad,
                })).data
                self.assertIn("mission", data)
                self.assertNotIn("latest_checkpoint", data)

    def test_stdin_result_exposes_only_receipt_metadata(self) -> None:
        result = _sanitize_product_result(
            "process.write_stdin",
            ActionResult(True, "queued", {
                "process_id": "11111111-1111-1111-1111-111111111111",
                "queued_bytes": 4,
                "newline": True,
                "token": "must-not-leak",
            }),
        )
        self.assertEqual(
            set(result.data),
            {"process_id", "queued_bytes", "newline"},
        )


if __name__ == "__main__":
    unittest.main()
