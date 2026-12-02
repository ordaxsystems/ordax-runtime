from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ordax_dev_agent.actions import ActionRegistry
from ordax_dev_agent.config import AgentConfig
from ordax_dev_agent.models import AgentJob
from ordax_dev_agent.persistent_process_actions import _parse_mission_spec
from ordax_dev_agent.persistent_process_runtime import ProcessRuntime


DEVICE_ID = "24630b00-e9c0-4d93-b38a-2367048cd9d1"
REQUEST_ID = "66666666-6666-4666-8666-666666666666"


def mission_spec() -> dict:
    return {
        "schema": "ordax.long-mission/1",
        "objective": "Validate one long-running task end to end",
        "scope": "This device and its isolated temporary workspace",
        "completion_criteria": [
            "The supervised process exits successfully",
            "The last checkpoint matches the manifest",
        ],
        "steps": [{
            "id": "verify",
            "title": "Verify terminal state",
            "completion_criteria": ["The child writes its terminal checkpoint"],
        }],
    }


class LongMissionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        project = self.root / "project"
        project.mkdir()
        self.registry = ActionRegistry(AgentConfig(
            agent_name="long-mission-test",
            poll_seconds=0.25,
            state_dir=self.root / "state",
            agent_repo_path=self.root / "agent",
            hordax_path=self.root / "hordax",
            bridge_path=self.root / "bridge",
            projects={"demo": {"path": str(project), "apps": []}},
            default_project="demo",
            device_id=DEVICE_ID,
        ))

    def test_authenticated_job_request_id_is_bound_to_process_start_only(self):
        job = AgentJob(
            id=REQUEST_ID,
            action="computer.process_start",
            payload={"argv": ["python", "--version"]},
        )
        payload = job.action_payload()
        self.assertEqual(payload["_ordax_product_request_id"], REQUEST_ID)
        self.assertNotIn("_ordax_product_request_id", job.payload)

        terminal = AgentJob(
            id=REQUEST_ID,
            action="computer.terminal_exec",
            payload={"argv": ["python", "--version"]},
        )
        self.assertNotIn("_ordax_product_request_id", terminal.action_payload())

    def test_mission_manifest_is_bounded_and_requires_valid_steps(self):
        spec = mission_spec()
        parsed = _parse_mission_spec(json.dumps(spec), "long-mission-e2e")
        self.assertEqual(parsed, spec)
        with self.assertRaisesRegex(ValueError, "requires ORDAX_MISSION_ID"):
            _parse_mission_spec(json.dumps(spec), "")
        with self.assertRaisesRegex(ValueError, "invalid object shape"):
            _parse_mission_spec("{}", "long-mission-e2e")
        invalid = mission_spec()
        invalid["steps"][0]["id"] = "../escape"
        with self.assertRaisesRegex(ValueError, "safe labels"):
            _parse_mission_spec(json.dumps(invalid), "long-mission-e2e")

    def test_long_mission_receipt_links_request_process_manifest_and_checkpoint(self):
        spec = mission_spec()
        checkpoint = {
            "step": 1,
            "total": 1,
            "stage": "verify",
            "status": "completed",
            "step_id": "verify",
            "summary": "terminal proof emitted",
            "resume_ref": "test:terminal",
            "idempotency_key": "verify-once",
        }
        child = (
            "import json; print('ORDAX_MISSION_CHECKPOINT|' + json.dumps("
            + repr(checkpoint) + "), flush=True)"
        )
        job = AgentJob(
            id=REQUEST_ID,
            action="computer.process_start",
            payload={
                "argv": [sys.executable, "-u", "-c", child],
                "cwd": str(self.root),
                "wait_seconds": 0.5,
                "env": {
                    "ORDAX_TASK_TITLE": "Long mission integration test",
                    "ORDAX_MISSION_ID": "long-mission-e2e",
                    "ORDAX_MISSION_PROJECT": "ordax-runtime",
                    "ORDAX_MISSION_SPEC": json.dumps(spec),
                },
            },
        )
        with patch(
            "ordax_dev_agent.computer_filesystem_actions.load_computer_access_policy",
            return_value=SimpleNamespace(enabled=True, full_access=True),
        ):
            started = self.registry.execute("computer.process_start", job.action_payload())
            self.assertTrue(started.ok, started.summary)
            process_id = started.data["process_id"]
            self.assertEqual(started.data["request_id"], REQUEST_ID)
            self.assertEqual(started.data["mission"]["definition"], spec)

            # process_start is deliberately asynchronous. Poll this exact
            # process_id until the supervisor has written its terminal receipt;
            # never start another child because the first status says waiting.
            deadline = time.monotonic() + 10
            status = None
            while time.monotonic() < deadline:
                status = self.registry.execute(
                    "computer.process_status", {"process_id": process_id},
                )
                self.assertTrue(status.ok, status.summary)
                lifecycle = status.data.get("mission", {}).get("status")
                if lifecycle in {"completed", "failed", "blocked"}:
                    break
                time.sleep(0.05)
            self.assertIsNotNone(status)
            manager = getattr(self.registry, "_persistent_process_handles", {}).get(process_id)
            if manager is not None:
                manager.wait(timeout=5)
            self.assertEqual(status.data["mission"]["status"], "completed")
            mission = status.data["mission"]
            self.assertEqual(mission["id"], "long-mission-e2e")
            self.assertEqual(mission["request_id"], REQUEST_ID)
            self.assertEqual(mission["process_id"], process_id)
            self.assertEqual(mission["status"], "completed")
            self.assertTrue(mission["verification_required"])
            self.assertTrue(mission["progress"]["manifest_match"])
            self.assertEqual(mission["progress"]["idempotency_key"], "verify-once")

            listing = self.registry.execute(
                "computer.process_list", {"mission_id": "long-mission-e2e"},
            )
            self.assertTrue(listing.ok, listing.summary)
            recovered = next(
                item for item in listing.data["processes"]
                if item["process_id"] == process_id
            )
            self.assertEqual(recovered["request_id"], REQUEST_ID)
            self.assertEqual(recovered["mission"]["status"], "completed")

            # A child cannot close the mission with a completed marker that
            # points at a different step than the ordered manifest.
            invalid_checkpoint = {**checkpoint, "step_id": "not-the-manifest-step"}
            with self.registry._process_log_path(
                self.registry._device_process_scope(), process_id,
            ).open("a", encoding="utf-8") as handle:
                handle.write("ORDAX_MISSION_CHECKPOINT|" + json.dumps(invalid_checkpoint) + "\n")
            invalid_status = self.registry.execute(
                "computer.process_status", {"process_id": process_id},
            )
            self.assertEqual(invalid_status.data["mission"]["status"], "waiting")
            self.assertFalse(invalid_status.data["mission"]["progress"]["manifest_match"])
            self.assertFalse(invalid_status.data["mission"]["progress"]["terminal_checkpoint_valid"])

    def test_same_mission_id_refuses_duplicate_live_process(self):
        mission_id = "long-mission-single-active"
        payload = {
            "argv": [sys.executable, "-u", "-c", (
                "import pathlib,time\n"
                "release=pathlib.Path('release-child')\n"
                "deadline=time.time()+20\n"
                "while not release.exists() and time.time()<deadline:\n"
                " time.sleep(0.05)\n"
            )],
            "cwd": str(self.root),
            "wait_seconds": 0.2,
            "env": {
                "ORDAX_TASK_TITLE": "Single active mission regression",
                "ORDAX_MISSION_ID": mission_id,
            },
        }
        job = AgentJob(id=REQUEST_ID, action="computer.process_start", payload=payload)
        with patch(
            "ordax_dev_agent.computer_filesystem_actions.load_computer_access_policy",
            return_value=SimpleNamespace(enabled=True, full_access=True),
        ):
            started = self.registry.execute("computer.process_start", job.action_payload())
            self.assertTrue(started.ok, started.summary)
            process_id = started.data["process_id"]

            duplicate = self.registry.execute("computer.process_start", job.action_payload())
            self.assertFalse(duplicate.ok)
            self.assertEqual(duplicate.data["mission_id"], mission_id)
            self.assertEqual(duplicate.data["process_id"], process_id)
            self.assertTrue(duplicate.data["recovery_required"])

            status = self.registry.execute(
                "computer.process_status", {"process_id": process_id},
            )
            self.assertTrue(status.ok, status.summary)
            self.assertTrue(status.data["running"])
            self.assertEqual(status.data["mission"]["id"], mission_id)

            (self.root / "release-child").write_text("go", encoding="utf-8")
            manager = getattr(self.registry, "_persistent_process_handles", {}).get(process_id)
            if manager is not None:
                manager.wait(timeout=15)

    def test_terminal_mission_resume_requires_matching_checkpoint_tokens(self):
        mission_id = "long-mission-resume-contract"
        spec = mission_spec()
        previous_id = "77777777-7777-4777-8777-777777777777"
        with patch(
            "ordax_dev_agent.computer_filesystem_actions.load_computer_access_policy",
            return_value=SimpleNamespace(enabled=True, full_access=True),
        ):
            scope = self.registry._device_process_scope()
        checkpoint = {
            "step": 1,
            "total": 1,
            "stage": "verify",
            "status": "failed",
            "step_id": "verify",
            "summary": "retryable step failed",
            "resume_ref": "resume:verify-v1",
            "idempotency_key": "verify-once",
        }
        previous = {
            "schema_version": 1,
            "process_id": previous_id,
            "scope_kind": "device",
            "device_id": DEVICE_ID,
            "state": "failed",
            "returncode": 1,
            "started_at_unix": time.time() - 5,
            "ended_at_unix": time.time(),
            "mission": {
                "id": mission_id,
                "project_label": "ordax-runtime",
                "definition": spec,
            },
        }
        previous_state_path = self.registry._process_state_path(scope, previous_id)
        previous_state_path.parent.mkdir(parents=True, exist_ok=True)
        previous_state_path.write_text(json.dumps(previous), encoding="utf-8")
        previous_log_path = self.registry._process_log_path(scope, previous_id)
        previous_log_path.write_text(
            "ORDAX_MISSION_CHECKPOINT|" + json.dumps(checkpoint) + "\n",
            encoding="utf-8",
        )

        base_env = {
            "ORDAX_TASK_TITLE": "Checkpoint-bound mission resume",
            "ORDAX_MISSION_ID": mission_id,
            "ORDAX_MISSION_PROJECT": "ordax-runtime",
            "ORDAX_MISSION_SPEC": json.dumps(spec),
        }
        payload = {
            "argv": [sys.executable, "-u", "-c", "print('resume child accepted')"],
            "cwd": str(self.root),
            "wait_seconds": 0.2,
            "env": dict(base_env),
        }
        with patch(
            "ordax_dev_agent.computer_filesystem_actions.load_computer_access_policy",
            return_value=SimpleNamespace(enabled=True, full_access=True),
        ):
            missing = self.registry.execute("computer.process_start", payload)
            self.assertFalse(missing.ok)

            wrong = {**payload, "env": {
                **base_env,
                "ORDAX_MISSION_RESUME_REF": "resume:wrong",
                "ORDAX_MISSION_IDEMPOTENCY_KEY": "verify-once",
            }}
            rejected = self.registry.execute("computer.process_start", wrong)
            self.assertFalse(rejected.ok)

            resumable = {**payload, "env": {
                **base_env,
                "ORDAX_MISSION_RESUME_REF": "resume:verify-v1",
                "ORDAX_MISSION_IDEMPOTENCY_KEY": "verify-once",
            }}
            started = self.registry.execute("computer.process_start", resumable)
            self.assertTrue(started.ok, started.summary)
            self.assertNotEqual(started.data["process_id"], previous_id)
            self.assertEqual(started.data["mission"]["resume"]["from_process_id"], previous_id)
            self.assertEqual(started.data["mission"]["resume"]["resume_ref"], "resume:verify-v1")
            self.assertEqual(started.data["mission"]["resume"]["idempotency_key"], "verify-once")

            manager = getattr(self.registry, "_persistent_process_handles", {}).get(
                started.data["process_id"],
            )
            if manager is not None:
                manager.wait(timeout=30)

    def test_completed_mission_cannot_be_replayed(self):
        mission_id = "long-mission-no-replay"
        spec = mission_spec()
        previous_id = "88888888-8888-4888-8888-888888888888"
        with patch(
            "ordax_dev_agent.computer_filesystem_actions.load_computer_access_policy",
            return_value=SimpleNamespace(enabled=True, full_access=True),
        ):
            scope = self.registry._device_process_scope()
        previous_state_path = self.registry._process_state_path(scope, previous_id)
        previous_state_path.parent.mkdir(parents=True, exist_ok=True)
        previous = {
            "schema_version": 1,
            "process_id": previous_id,
            "scope_kind": "device",
            "device_id": DEVICE_ID,
            "state": "exited",
            "returncode": 0,
            "started_at_unix": time.time() - 5,
            "ended_at_unix": time.time(),
            "mission": {
                "id": mission_id,
                "project_label": "ordax-runtime",
                "definition": spec,
            },
        }
        previous_state_path.write_text(json.dumps(previous), encoding="utf-8")
        checkpoint = {
            "step": 1, "total": 1, "stage": "final", "status": "completed",
            "step_id": "verify", "summary": "terminal validated",
            "resume_ref": "final:verify", "idempotency_key": "verify-final",
        }
        self.registry._process_log_path(scope, previous_id).write_text(
            "ORDAX_MISSION_CHECKPOINT|" + json.dumps(checkpoint) + "\n",
            encoding="utf-8",
        )
        payload = {
            "argv": [sys.executable, "-u", "-c", "print('must not replay')"],
            "cwd": str(self.root),
            "env": {
                "ORDAX_MISSION_ID": mission_id,
                "ORDAX_MISSION_SPEC": json.dumps(spec),
            },
        }
        with patch(
            "ordax_dev_agent.computer_filesystem_actions.load_computer_access_policy",
            return_value=SimpleNamespace(enabled=True, full_access=True),
        ):
            replay = self.registry.execute("computer.process_start", payload)
        self.assertFalse(replay.ok)
        self.assertEqual(replay.data["status"], "completed")
        self.assertEqual(replay.data["process_id"], previous_id)

    def test_mission_lifecycle_requires_terminal_receipt_and_checkpoint(self):
        lifecycle = ActionRegistry._mission_lifecycle
        self.assertEqual(lifecycle({"state": "starting"}, None), "queued")
        self.assertEqual(lifecycle({"state": "running"}, None), "running")
        self.assertEqual(lifecycle({"state": "running"}, {"status": "waiting"}), "waiting")
        self.assertEqual(lifecycle({"state": "stopped"}, None), "blocked")
        self.assertEqual(lifecycle({"state": "failed"}, None), "failed")
        self.assertEqual(
            lifecycle({"state": "exited", "returncode": 1}, {"status": "completed"}),
            "failed",
        )
        self.assertEqual(
            lifecycle({"state": "exited", "returncode": 0}, None),
            "waiting",
        )
        self.assertEqual(
            lifecycle({"state": "exited", "returncode": 0}, {"status": "completed"}),
            "completed",
        )
        self.assertEqual(
            lifecycle({"state": "exited", "returncode": 0}, {"status": "completed"}, manifest_complete=False),
            "waiting",
        )

    def test_supervisor_refreshes_existing_receipt_heartbeat(self):
        state_path = self.root / "process.json"
        log_path = self.root / "process.log"
        stdin_path = self.root / "process.stdin.jsonl"
        log_path.write_text("latest durable output\n", encoding="utf-8")
        state_path.write_text(json.dumps({
            "process_id": "77777777-7777-4777-8777-777777777777",
            "heartbeat_at_unix": 1,
            "last_activity_at_unix": 1,
        }), encoding="utf-8")
        runtime = ProcessRuntime(
            state_path=state_path,
            log_path=log_path,
            stdin_path=stdin_path,
            cwd=self.root,
            command=["fake-child"],
            env={},
        )

        class Child:
            calls = 0

            def wait(self, timeout):
                self.calls += 1
                if self.calls == 1:
                    raise subprocess.TimeoutExpired("fake-child", timeout)
                return 0

        child = Child()
        runtime.child = child
        with patch(
            "ordax_dev_agent.persistent_process_runtime.PERSISTENT_PROCESS_HEARTBEAT_INTERVAL_SECONDS",
            0.001,
        ), patch(
            "ordax_dev_agent.persistent_process_runtime.time.time",
            return_value=1234567890,
        ):
            self.assertEqual(runtime._wait_for_child(), 0)
        persisted = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(child.calls, 2)
        self.assertEqual(persisted["heartbeat_at_unix"], 1234567890)
        self.assertGreaterEqual(
            persisted["last_activity_at_unix"], log_path.stat().st_mtime,
        )


if __name__ == "__main__":
    unittest.main()
