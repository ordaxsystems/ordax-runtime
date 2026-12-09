from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from ordax_dev_agent.config import AgentConfig
from ordax_dev_agent.product_audit import (
    AUDIT_FILENAME,
    LocalJsonlAuditSink,
    audit_current_path,
)
from ordax_dev_agent.product_device_control_plane import ProductDeviceControlPlane
from ordax_dev_agent.product_gateway import ProductAuditEvent

DEVICE_ID = "22222222-2222-4222-8222-222222222222"


def event(**overrides):
    base = {
        "occurred_at_unix": 1_700_000_000,
        "request_id": "11111111-1111-4111-8111-111111111111",
        "subject_id": "86ce146d-4986-4baf-b1df-d83795ca4633",
        "grant_id": "22222222-2222-4222-8222-222222222222",
        "action": "git.status",
        "project": "demo",
        "phase": "decision",
        "decision": "allow",
        "reason": "grant_validated",
        "payload_fields": ("project",),
        "result_ok": None,
    }
    base.update(overrides)
    return ProductAuditEvent(**base)


def read_records(path: Path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def all_records(directory: Path):
    records = []
    for path in sorted(directory.glob("*.jsonl")):
        records.extend(read_records(path))
    return records


def config(root: Path) -> AgentConfig:
    return AgentConfig(
        agent_name="test-agent", poll_seconds=1.0,
        state_dir=root / "state", agent_repo_path=root / "agent",
        hordax_path=root / "hordax", bridge_path=root / "bridge",
        control_plane_protocol="cloudflare-v3", device_id=DEVICE_ID,
        product_mcp_url="https://product.example",
    )


def token(root: Path) -> None:
    state = root / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / "device-token.cloudflare-v3.txt").write_text("a" * 64, encoding="utf-8")


class LocalJsonlAuditSinkTests(unittest.TestCase):
    def test_appends_single_event_with_canonical_fields(self):
        with tempfile.TemporaryDirectory() as raw:
            sink = LocalJsonlAuditSink(Path(raw), DEVICE_ID)
            sink.record(event())
            path = audit_current_path(Path(raw))
            self.assertTrue(path.is_file())
            records = read_records(path)
            self.assertEqual(len(records), 1)
            record = records[0]
            self.assertEqual(record["v"], 1)
            self.assertEqual(record["schema"], "ordax.product-audit/1")
            self.assertEqual(record["occurred_at_unix"], 1_700_000_000)
            self.assertEqual(record["occurred_at"], "2023-11-14T22:13:20Z")
            self.assertEqual(record["request_id"], "11111111-1111-4111-8111-111111111111")
            self.assertEqual(record["subject_id"], "86ce146d-4986-4baf-b1df-d83795ca4633")
            self.assertEqual(record["device_id"], DEVICE_ID)
            self.assertEqual(record["grant_id"], "22222222-2222-4222-8222-222222222222")
            self.assertEqual(record["action"], "git.status")
            self.assertEqual(record["project"], "demo")
            self.assertEqual(record["phase"], "decision")
            self.assertEqual(record["decision"], "allow")
            self.assertEqual(record["reason"], "grant_validated")
            self.assertEqual(record["payload_fields"], ["project"])
            self.assertIsNone(record["result_ok"])

    def test_appends_decision_then_result_in_order(self):
        with tempfile.TemporaryDirectory() as raw:
            sink = LocalJsonlAuditSink(Path(raw), DEVICE_ID)
            sink.record(event())
            sink.record(event(phase="result", reason="local_action_completed", result_ok=True))
            records = read_records(audit_current_path(Path(raw)))
            self.assertEqual([item["phase"] for item in records], ["decision", "result"])
            self.assertEqual([item["result_ok"] for item in records], [None, True])

    def test_rejects_malformed_events(self):
        bad = [
            event(action=123),
            event(occurred_at_unix="1700000000"),
            event(occurred_at_unix=-1),
            event(occurred_at_unix=99999999999999999),
            event(request_id=""),
            event(payload_fields=["project"]),
            event(payload_fields=("x",) * 65),
            event(result_ok="yes"),
        ]
        with tempfile.TemporaryDirectory() as raw:
            sink = LocalJsonlAuditSink(Path(raw), DEVICE_ID)
            for item in bad:
                with self.subTest(item=item):
                    with self.assertRaises(ValueError):
                        sink.record(item)
            self.assertFalse(audit_current_path(Path(raw)).exists())

    def test_rejects_non_canonical_device_id(self):
        with tempfile.TemporaryDirectory() as raw:
            with self.assertRaises(ValueError):
                LocalJsonlAuditSink(Path(raw), "not-a-uuid")

    def test_rotates_and_bounds_total_files(self):
        with tempfile.TemporaryDirectory() as raw:
            sink = LocalJsonlAuditSink(Path(raw), DEVICE_ID, max_bytes=200, max_files=2)
            for index in range(20):
                sink.record(event(request_id=f"11111111-1111-4111-8111-1111111111{index:02d}"))
            directory = Path(raw) / "audit"
            files = sorted(path.name for path in directory.glob("*.jsonl"))
            self.assertLessEqual(len(files), 3)
            self.assertIn(AUDIT_FILENAME, files)
            records = all_records(directory)
            request_ids = [item["request_id"] for item in records]
            self.assertEqual(len(records), len(files))
            self.assertEqual(
                request_ids,
                [f"11111111-1111-4111-8111-1111111111{index:02d}" for index in range(20 - len(records), 20)],
            )

    def test_refuses_symlinked_audit_file(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            directory = root / "audit"
            directory.mkdir(parents=True, exist_ok=True)
            target = root / "outside.jsonl"
            target.write_text("", encoding="utf-8")
            try:
                os.symlink(target, directory / AUDIT_FILENAME)
            except OSError:
                self.skipTest("symlinks are not permitted in this environment")
            sink = LocalJsonlAuditSink(root, DEVICE_ID)
            with self.assertRaises(ValueError):
                sink.record(event())

    def test_concurrent_records_are_not_interleaved(self):
        with tempfile.TemporaryDirectory() as raw:
            sink = LocalJsonlAuditSink(Path(raw), DEVICE_ID)
            errors: list[BaseException] = []

            def write_batch(start: int) -> None:
                try:
                    for index in range(25):
                        sink.record(event(request_id=f"11111111-1111-4111-8111-{start:04d}{index:08d}"))
                except BaseException as error:  # noqa: BLE001 - collected and re-raised
                    errors.append(error)

            threads = [threading.Thread(target=write_batch, args=(batch,)) for batch in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(errors, [])
            records = read_records(audit_current_path(Path(raw)))
            self.assertEqual(len(records), 200)
            self.assertEqual(len({item["request_id"] for item in records}), 200)

    def test_control_plane_records_audit_under_state_dir(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            token(root)
            plane = ProductDeviceControlPlane(config(root))
            try:
                plane.record_product_audit(event())
            finally:
                plane.close()
            path = root / "state" / "audit" / AUDIT_FILENAME
            self.assertTrue(path.is_file())
            records = read_records(path)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["device_id"], DEVICE_ID)
            self.assertEqual(records[0]["action"], "git.status")


if __name__ == "__main__":
    unittest.main()
