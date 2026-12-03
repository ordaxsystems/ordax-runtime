"""Canonical persistent process supervisor for both project and device scopes."""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from dataclasses import dataclass
from typing import Any

from .models import ActionResult
from .execution_lock import ExecutionLock
from .persistent_process_runtime import WINDOWS_CHILD_TREE_STOP_TIMEOUT_SECONDS, windows_pid_created_at_unix
from .process_environment import native_private_worker_command
from .persistent_worker_generation import installed_worker, installed_worker_launch_guard, WorkerLaunchGuardError


_MISSION_LABEL_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
_MISSION_SPEC_SCHEMA = "ordax.long-mission/1"


def _mission_text(value: Any, maximum: int) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value.strip()) <= maximum
        and not any(ord(character) < 32 or ord(character) == 127
                       or 0xD800 <= ord(character) <= 0xDFFF for character in value)
    )


def _parse_mission_spec(raw: str, mission_id: str) -> dict[str, Any] | None:
    """Validate the descriptive mission manifest without creating a second store."""
    if not raw:
        return None
    if not mission_id:
        raise ValueError("ORDAX_MISSION_SPEC requires ORDAX_MISSION_ID")
    if len(raw.encode("utf-8")) > 8192:
        raise ValueError("ORDAX_MISSION_SPEC exceeds 8192 UTF-8 bytes")
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ValueError("ORDAX_MISSION_SPEC must be valid JSON") from error
    if not isinstance(value, dict) or set(value) != {
        "schema", "objective", "scope", "completion_criteria", "steps",
    }:
        raise ValueError("ORDAX_MISSION_SPEC has an invalid object shape")
    if value.get("schema") != _MISSION_SPEC_SCHEMA:
        raise ValueError(f"ORDAX_MISSION_SPEC schema must be {_MISSION_SPEC_SCHEMA}")
    if not _mission_text(value.get("objective"), 1000):
        raise ValueError("mission objective must be 1..1000 characters")
    if not _mission_text(value.get("scope"), 1000):
        raise ValueError("mission scope must be 1..1000 characters")
    criteria = value.get("completion_criteria")
    if (not isinstance(criteria, list) or not 1 <= len(criteria) <= 20
        or not all(_mission_text(item, 320) for item in criteria)):
        raise ValueError("mission completion_criteria must contain 1..20 bounded strings")
    steps = value.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 40:
        raise ValueError("mission steps must contain 1..40 entries")
    normalized_steps: list[dict[str, Any]] = []
    seen: set[str] = set()
    for step in steps:
        if not isinstance(step, dict) or set(step) != {"id", "title", "completion_criteria"}:
            raise ValueError("each mission step requires id, title and completion_criteria")
        step_id = step.get("id")
        title = step.get("title")
        step_criteria = step.get("completion_criteria")
        if (not isinstance(step_id, str) or _MISSION_LABEL_PATTERN.fullmatch(step_id) is None
            or step_id in seen):
            raise ValueError("mission step ids must be unique safe labels")
        if not _mission_text(title, 160):
            raise ValueError("mission step title must be 1..160 characters")
        if (not isinstance(step_criteria, list) or not 1 <= len(step_criteria) <= 8
            or not all(_mission_text(item, 320) for item in step_criteria)):
            raise ValueError("each mission step must have 1..8 bounded completion criteria")
        seen.add(step_id)
        normalized_steps.append({
            "id": step_id,
            "title": title.strip(),
            "completion_criteria": [item.strip() for item in step_criteria],
        })
    return {
        "schema": _MISSION_SPEC_SCHEMA,
        "objective": value["objective"].strip(),
        "scope": value["scope"].strip(),
        "completion_criteria": [item.strip() for item in criteria],
        "steps": normalized_steps,
    }


@dataclass(frozen=True)
class _DeviceProcessScope:
    """Device namespace; never masquerades as a GitHub project or Space."""
    device_id: str
    root: Path

    def path(self, value: str, *, must_exist: bool = True) -> Path:
        if value == ".":
            target = self.root
        else:
            candidate = Path(value).expanduser()
            if not candidate.is_absolute():
                raise ValueError("device process cwd must be absolute")
            if "\x00" in value or len(value) > 4096:
                raise ValueError("invalid device process cwd")
            target = candidate.resolve()
        if must_exist and not target.exists():
            raise ValueError("device process cwd does not exist")
        return target


class PersistentProcessActions:
    def _device_process_scope(self) -> _DeviceProcessScope:
        from .computer_filesystem_actions import load_computer_access_policy

        policy = load_computer_access_policy(self.config)
        if not (policy.enabled and policy.full_access):
            raise PermissionError("local_full_access_required")
        raw_device_id = str(self.config.device_id or "")
        try:
            device_id = str(uuid.UUID(raw_device_id))
        except ValueError as error:
            raise ValueError("device identity must be configured") from error
        if raw_device_id != device_id:
            raise ValueError("device identity must be canonical UUID")
        return _DeviceProcessScope(device_id=device_id, root=Path.home().resolve())

    @staticmethod
    def _scope_identity_matches(scope: Any, state: dict[str, Any]) -> bool:
        if isinstance(scope, _DeviceProcessScope):
            return (
                state.get("scope_kind") == "device"
                and state.get("device_id") == scope.device_id
                and "project" not in state
            )
        return state.get("project") == scope.slug and state.get("scope_kind") in (None, "project")

    def _process_root(self, project) -> Path:
        if isinstance(project, _DeviceProcessScope):
            return (self.config.state_dir / "device-processes" / project.device_id).resolve()
        return (self.config.state_dir / "processes" / project.slug).resolve()

    def _process_state_path(self, project, process_id: str) -> Path:
        try:
            uuid.UUID(process_id)
        except ValueError as error:
            raise ValueError("process_id must be a UUID") from error
        return self._process_root(project) / f"{process_id}.json"

    def _process_log_path(self, project, process_id: str) -> Path:
        return self._process_root(project) / f"{process_id}.log"

    def _process_stdin_path(self, project, process_id: str) -> Path:
        return self._process_root(project) / f"{process_id}.stdin.jsonl"

    @staticmethod
    def _pid_running(pid: int) -> bool:
        if pid <= 0:
            return False
        if os.name == "nt":
            try:
                import ctypes

                PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
                SYNCHRONIZE = 0x00100000
                kernel32 = ctypes.windll.kernel32
                kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
                kernel32.OpenProcess.restype = ctypes.c_void_p
                kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
                kernel32.WaitForSingleObject.restype = ctypes.c_ulong
                kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
                kernel32.CloseHandle.restype = ctypes.c_int
                handle = kernel32.OpenProcess(
                    PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE,
                    False,
                    pid,
                )
                if not handle:
                    return False
                try:
                    WAIT_TIMEOUT = 0x00000102
                    return kernel32.WaitForSingleObject(handle, 0) == WAIT_TIMEOUT
                finally:
                    kernel32.CloseHandle(handle)
            except (AttributeError, OSError):
                return False
        proc_stat = Path(f"/proc/{pid}/stat")
        try:
            raw = proc_stat.read_text(encoding="utf-8", errors="replace")
            parts = raw.split()
            if len(parts) >= 3 and parts[2] == "Z":
                return False
        except OSError:
            pass
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

    _pid_created_at_unix = staticmethod(windows_pid_created_at_unix)

    @staticmethod
    def _commandlines_for_pids(pids: set[int]) -> dict[int, str] | None:
        """Read Windows process command lines in one bounded CIM query.

        A process listing can contain legacy receipts without a recorded
        manager birth time. Querying once per PID made the read scale with
        the number of stale receipts. A single WMI filter preserves the same
        command-line ownership evidence without spawning N shells.
        """
        normalized = sorted({pid for pid in pids if type(pid) is int and pid > 0})
        if not normalized:
            return {}
        if os.name != "nt":
            return None
        process_filter = " OR ".join(f"ProcessId = {pid}" for pid in normalized)
        script = (
            "$ErrorActionPreference='Stop';"
            f"$filter='{process_filter}';"
            "$rows=@(Get-CimInstance -ClassName Win32_Process -Filter $filter | "
            "Select-Object -Property ProcessId,CommandLine);"
            "ConvertTo-Json -InputObject $rows -Compress"
        )
        try:
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-Command", script],
                capture_output=True,
                text=True,
                timeout=15,
                shell=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if result.returncode != 0:
            return None
        try:
            rows = json.loads(result.stdout or "[]")
        except (TypeError, json.JSONDecodeError):
            return None
        if isinstance(rows, dict):
            rows = [rows]
        if not isinstance(rows, list):
            return None
        commandlines: dict[int, str] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                pid = int(row.get("ProcessId") or 0)
            except (TypeError, ValueError):
                continue
            if pid > 0:
                commandlines[pid] = str(row.get("CommandLine") or "")
        return commandlines

    @staticmethod
    def _commandline(pid: int) -> str:
        if pid <= 0:
            return ""
        if os.name == "nt":
            script = (
                "$ErrorActionPreference='SilentlyContinue';"
                f"(Get-CimInstance Win32_Process -Filter \"ProcessId = {pid}\").CommandLine"
            )
            try:
                result = subprocess.run(
                    ["powershell.exe", "-NoProfile", "-Command", script],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    shell=False,
                )
                return (result.stdout or "").strip()
            except (OSError, subprocess.TimeoutExpired):
                return ""
        path = Path(f"/proc/{pid}/cmdline")
        try:
            return path.read_bytes().replace(b"\x00", b" ").decode("utf-8", "replace")
        except OSError:
            return ""

    def _wait_process_files_released(
        self,
        project,
        process_id: str,
        *,
        timeout_seconds: float = 2.0,
    ) -> bool:
        """Wait until Windows has released runtime-owned files for safe cleanup."""
        root = self._process_root(project)
        log_path = self._process_log_path(project, process_id)
        probe_path = log_path.with_name(f".{log_path.name}.release-probe")
        deadline = time.monotonic() + max(0.1, timeout_seconds)
        quiet_since: float | None = None

        while time.monotonic() < deadline:
            files_released = False
            try:
                if probe_path.exists() and not log_path.exists():
                    os.replace(probe_path, log_path)
                if log_path.exists():
                    os.replace(log_path, probe_path)
                    os.replace(probe_path, log_path)
                runtime_temps = list(root.glob(f".{process_id}.json.*.tmp"))
                files_released = not runtime_temps
            except OSError:
                try:
                    if probe_path.exists() and not log_path.exists():
                        os.replace(probe_path, log_path)
                except OSError:
                    pass

            now = time.monotonic()
            if files_released:
                if quiet_since is None:
                    quiet_since = now
                elif now - quiet_since >= 0.25:
                    return True
            else:
                quiet_since = None
            time.sleep(0.05)
        return False

    def _load_process_state(self, project, process_id: str) -> dict[str, Any]:
        path = self._process_state_path(project, process_id)
        if not path.is_file():
            raise ValueError(f"persistent process not found: {process_id}")

        last_error: OSError | json.JSONDecodeError | None = None
        for attempt in range(40):
            try:
                state = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as error:
                last_error = error
                if attempt < 39:
                    time.sleep(0.025)
                    continue
                break
            if not isinstance(state, dict) or state.get("process_id") != process_id or not self._scope_identity_matches(project, state):
                raise ValueError("persistent process state identity mismatch")
            return state

        raise ValueError(f"persistent process state is invalid: {process_id}") from last_error

    def _owned(
        self, state: dict[str, Any], *, commandlines_by_pid: dict[int, str] | None = None,
    ) -> bool:
        pid = int(state.get("manager_pid") or 0)
        token = str(state.get("token") or "")
        process_id = str(state.get("process_id") or "")
        if not token or not process_id:
            return False

        # A live Popen handle created by this ActionRegistry is stronger and much
        # cheaper ownership evidence than spawning tasklist/PowerShell during the
        # startup hot path. On Windows, a venv launcher and the supervised Python
        # runtime may legitimately have different PIDs, so a local ephemeral
        # launch token completes the ownership proof for that case.
        handles = getattr(self, "_persistent_process_handles", {})
        handle = handles.get(process_id)
        handle_running = False
        launch_tokens = getattr(self, "_persistent_process_launch_tokens", {})
        local_token = str(launch_tokens.get(process_id) or "")
        if handle is not None:
            handle_running = handle.poll() is None
            if handle_running and (not pid or handle.pid == pid):
                return True
            if not handle_running:
                # A virtual-environment python.exe may be only a launcher. Once
                # that local handle exits, remove it; the current ORDAX process
                # can still prove ownership with its ephemeral launch token.
                handles.pop(process_id, None)

        if not pid or not self._pid_running(pid):
            # A launch token is not a liveness proof. A dead manager must not
            # remain owned merely because its last handshake is still on disk.
            if not handle_running:
                launch_tokens.pop(process_id, None)
            return False
        created_at = self._pid_created_at_unix(pid)
        try:
            started_at = float(state.get("started_at_unix") or 0)
            ready_at = float(state.get("manager_ready_at_unix") or 0)
        except (ValueError, TypeError):
            started_at, ready_at = 0.0, 0.0
        if created_at is not None and started_at > 0:
            # A live manager is born shortly after its receipt is written and
            # no later than its ready handshake. Generous margins tolerate a
            # slow Windows bootstrap without accepting a much newer recycled
            # PID as the original detached manager.
            if created_at < started_at - 10 or created_at > max(started_at + 60, ready_at + 10):
                return False
        recorded_birth = state.get("manager_created_at_unix")
        if recorded_birth is not None:
            if type(recorded_birth) not in (int, float) or recorded_birth <= 0:
                return False
            if created_at is not None and abs(created_at - recorded_birth) > 0.01:
                return False
        if (
            local_token
            and local_token == token
            and ready_at > 0
            and created_at is not None
            and type(recorded_birth) in (int, float)
            and abs(created_at - recorded_birth) <= 0.01
        ):
            # A receipt-bound exact kernel birth time, not an approximate
            # startup window or an unrelated launcher handle, proves this
            # local handshake. Historical receipts use the command-line proof.
            return True
        commandline = (
            self._commandline(pid)
            if commandlines_by_pid is None
            else commandlines_by_pid.get(pid, "")
        )
        return token in commandline and (
            "persistent_process_runtime.py" in commandline
            or "--persistent-process-worker" in commandline
        )

    def _public_process_state(
        self, state: dict[str, Any], *, commandlines_by_pid: dict[int, str] | None = None,
    ) -> dict[str, Any]:
        lifecycle = str(state.get("state") or "unknown")
        if lifecycle in {"exited", "failed", "stopped"}:
            # A terminal receipt is the authority, not the historical PID.
            # Never inspect a recycled PID or run CIM to read completed work.
            process_id = str(state.get("process_id") or "")
            handles = getattr(self, "_persistent_process_handles", {})
            handle = handles.get(process_id)
            if handle is not None and handle.poll() is not None:
                handles.pop(process_id, None)
            getattr(self, "_persistent_process_launch_tokens", {}).pop(process_id, None)
            result = {**state, "running": False, "ownership_valid": False}
            result.pop("token", None)
            return result
        manager_pid = int(state.get("manager_pid") or 0)
        owned = self._owned(state, commandlines_by_pid=commandlines_by_pid)
        # A live managed Popen handle is authoritative for processes launched by
        # this ActionRegistry. OS process enumeration is only needed for
        # recovered state after the ORDAX Runtime itself restarts.
        running = bool(owned or self._pid_running(manager_pid))
        if running and owned and lifecycle in {"starting", "running"}:
            lifecycle = "running"
        elif running and not owned:
            lifecycle = "stale"
        elif not running and lifecycle in {"starting", "running", "stopping"}:
            lifecycle = "stopped"
        result = dict(state)
        # This is a local supervisor ownership proof, not public process metadata.
        result.pop("token", None)
        result.update({
            "state": lifecycle,
            "running": bool(running and owned and lifecycle == "running"),
            "ownership_valid": owned,
        })
        if not manager_pid and owned:
            handle = getattr(self, "_persistent_process_handles", {}).get(
                str(state.get("process_id") or "")
            )
            if handle is not None and handle.poll() is None:
                # Surface the authoritative local manager PID immediately without
                # racing the detached runtime's atomic state writer. The runtime
                # will persist the same PID as part of its normal startup handshake.
                result["manager_pid"] = handle.pid
        return result

    def process_start(self, payload: dict[str, Any]) -> ActionResult:
        return self._process_start_scoped(payload, self._project(payload))

    def computer_process_start(self, payload: dict[str, Any]) -> ActionResult:
        return self._process_start_scoped(payload, self._device_process_scope())

    def _mission_active_start_conflict(
        self, project: Any, mission_id: str,
    ) -> ActionResult | None:
        """Fail closed when a mission already has a live or unreconciled process."""
        root = self._process_root(project)
        if not root.is_dir():
            return None
        active_states = {"starting", "running", "stopping"}
        for path in root.glob("*.json"):
            try:
                state = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(state, dict):
                    continue
                process_id = str(state.get("process_id") or "")
                mission = state.get("mission")
                if (
                    path.stem != process_id
                    or not self._scope_identity_matches(project, state)
                    or not isinstance(mission, dict)
                    or mission.get("id") != mission_id
                    or state.get("state") not in active_states
                ):
                    continue
                public = self._public_process_state(state)
                # A dead/stale supervisor is not proof that its child effects
                # stopped. Require recovery/readback instead of starting a twin.
                return ActionResult(False, "mission already has an active or unreconciled process", {
                    "mission_id": mission_id,
                    "process_id": process_id,
                    **({"request_id": state["request_id"]} if isinstance(state.get("request_id"), str) else {}),
                    "state": public.get("state"),
                    "running": bool(public.get("running")),
                    "ownership_valid": bool(public.get("ownership_valid")),
                    "recovery_required": True,
                })
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                continue
        return None

    def _mission_resume_preflight(
        self, project: Any, mission_id: str, env: dict[str, str],
    ) -> tuple[dict[str, Any] | None, ActionResult | None]:
        """Require exact checkpoint and idempotency tokens before mission replay."""
        root = self._process_root(project)
        terminal: list[dict[str, Any]] = []
        for path in root.glob("*.json") if root.is_dir() else ():
            try:
                state = json.loads(path.read_text(encoding="utf-8"))
                mission = state.get("mission") if isinstance(state, dict) else None
                process_id = str(state.get("process_id") or "") if isinstance(state, dict) else ""
                if (
                    path.stem == process_id
                    and self._scope_identity_matches(project, state)
                    and isinstance(mission, dict)
                    and mission.get("id") == mission_id
                    and state.get("state") in {"exited", "failed", "stopped"}
                ):
                    terminal.append(state)
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                continue
        resume_ref = env.get("ORDAX_MISSION_RESUME_REF", "")
        idempotency_key = env.get("ORDAX_MISSION_IDEMPOTENCY_KEY", "")
        if bool(resume_ref) != bool(idempotency_key):
            return None, ActionResult(False, "mission resume requires both checkpoint resume_ref and idempotency_key")
        if not terminal:
            if resume_ref:
                return None, ActionResult(False, "mission resume checkpoint was not found in existing receipts")
            return None, None

        previous = max(
            terminal,
            key=lambda value: (float(value.get("started_at_unix") or 0), str(value.get("process_id") or "")),
        )
        previous_id = str(previous.get("process_id") or "")
        previous_mission = previous.get("mission") or {}
        definition = previous_mission.get("definition")
        checkpoint = self._latest_mission_checkpoint(project, previous_id)
        previous_view = self._mission_view(project, previous, checkpoint)
        if previous_view and previous_view.get("status") == "completed":
            return None, ActionResult(False, "mission already completed; refusing replay", {
                "mission_id": mission_id, "process_id": previous_id, "status": "completed",
            })
        if not isinstance(definition, dict):
            return None, ActionResult(False, "mission resume requires the original validated manifest")
        try:
            current = _parse_mission_spec(env.get("ORDAX_MISSION_SPEC", ""), mission_id)
        except ValueError as error:
            return None, ActionResult(False, str(error))
        if current != definition:
            return None, ActionResult(False, "mission resume manifest differs from the original")
        if not isinstance(checkpoint, dict) or checkpoint.get("status") == "completed":
            return None, ActionResult(False, "mission has no pending checkpoint to resume")
        if previous_view and previous_view.get("progress", {}).get("manifest_match") is not True:
            return None, ActionResult(False, "mission checkpoint does not match its ordered step manifest")
        expected_ref = checkpoint.get("resume_ref")
        expected_key = checkpoint.get("idempotency_key")
        if (
            not isinstance(expected_ref, str) or not expected_ref
            or not isinstance(expected_key, str)
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", expected_key) is None
        ):
            return None, ActionResult(False, "mission checkpoint lacks safe resume_ref/idempotency_key")
        if resume_ref != expected_ref or idempotency_key != expected_key:
            return None, ActionResult(False, "mission resume tokens do not match the latest valid checkpoint")
        return {
            "from_process_id": previous_id,
            "resume_ref": expected_ref,
            "idempotency_key": expected_key,
            "step": checkpoint.get("step"),
            "step_id": checkpoint.get("step_id"),
        }, None

    def _process_start_scoped(self, payload: dict[str, Any], project: Any) -> ActionResult:
        # A named mission is serialized with the existing OS-released resource
        # lock. The lock is held through receipt discovery and spawn handshake,
        # preventing concurrent duplicate starts across Runtime processes.
        env = payload.get("env")
        mission_id = env.get("ORDAX_MISSION_ID", "") if isinstance(env, dict) else ""
        mission_lock = None
        if isinstance(mission_id, str) and re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", mission_id,
        ):
            scope_key = (
                f"device:{project.device_id}"
                if isinstance(project, _DeviceProcessScope)
                else f"project:{project.slug}"
            )
            mission_lock = ExecutionLock(
                Path(self.config.state_dir),
                f"mission-start:{scope_key}:{mission_id}",
            )
            if not mission_lock.acquire():
                return ActionResult(False, "mission start is being reconciled; inspect the same mission before retry")
        try:
            mission_resume = None
            if mission_lock is not None:
                conflict = self._mission_active_start_conflict(project, mission_id)
                if conflict is not None:
                    return conflict
                mission_resume, resume_error = self._mission_resume_preflight(project, mission_id, env)
                if resume_error is not None:
                    return resume_error
            # Only installation switching is exclusive; independent starts hold
            # compatible shared handles through the existing launch handshake.
            with installed_worker_launch_guard():
                return self._process_start_under_guard(
                    payload, project, mission_resume=mission_resume,
                )
        except WorkerLaunchGuardError as error:
            return ActionResult(False, str(error))
        finally:
            if mission_lock is not None:
                mission_lock.release()

    def _process_start_under_guard(self, payload: dict[str, Any], project: Any, *, mission_resume: dict[str, Any] | None = None) -> ActionResult:
        argv = payload.get("argv")
        if (
            not isinstance(argv, list)
            or not argv
            or len(argv) > 128
            or not all(isinstance(item, str) and item and "\x00" not in item and len(item) <= 8192 for item in argv)
        ):
            return ActionResult(False, "argv must contain 1..128 valid strings")

        cwd_raw = str(payload.get("cwd") or ".")
        cwd = project.path(cwd_raw, must_exist=True)
        if not cwd.is_dir():
            return ActionResult(False, "cwd is not a directory")

        env_raw = payload.get("env")
        env: dict[str, str] = {}
        if env_raw is not None:
            if not isinstance(env_raw, dict) or len(env_raw) > 64:
                return ActionResult(False, "env must be an object with at most 64 entries")
            for key, value in env_raw.items():
                if not isinstance(key, str) or not key or "\x00" in key or not isinstance(value, str) or "\x00" in value:
                    return ActionResult(False, "env contains an invalid key or value")
                env[key] = value

        # Optional human-readable label in the existing process receipt.
        # Metadata does not grant permission or impersonate a GPT instance.
        task_title = env.get("ORDAX_TASK_TITLE", "").strip()
        if len(task_title) > 160 or any(ord(char) < 32 for char in task_title):
            return ActionResult(False, "ORDAX_TASK_TITLE must be a single line of at most 160 characters")

        # Labels for correlation only; never substitute for authenticated scope.
        mission_id = env.get("ORDAX_MISSION_ID", "")
        mission_project = env.get("ORDAX_MISSION_PROJECT", "")
        label_pattern = r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}"
        if mission_id and re.fullmatch(label_pattern, mission_id) is None:
            return ActionResult(False, "ORDAX_MISSION_ID must be a safe label of 1..80 characters")
        if mission_project and re.fullmatch(label_pattern, mission_project) is None:
            return ActionResult(False, "ORDAX_MISSION_PROJECT must be a safe label of 1..80 characters")
        if mission_project and not mission_id:
            return ActionResult(False, "ORDAX_MISSION_PROJECT requires ORDAX_MISSION_ID")
        try:
            mission_definition = _parse_mission_spec(env.get("ORDAX_MISSION_SPEC", ""), mission_id)
        except ValueError as error:
            return ActionResult(False, str(error))
        if not mission_id and (
            env.get("ORDAX_MISSION_RESUME_REF") or env.get("ORDAX_MISSION_IDEMPOTENCY_KEY")
        ):
            return ActionResult(False, "mission resume metadata requires ORDAX_MISSION_ID")

        # Product AgentJob injects this from the authenticated queue envelope;
        # it is not an MCP argument and cannot be chosen by the model.
        raw_request_id = payload.get("_ordax_product_request_id")
        request_id = ""
        if raw_request_id is not None:
            try:
                request_id = str(uuid.UUID(raw_request_id))
            except (AttributeError, TypeError, ValueError) as error:
                return ActionResult(False, "Product request id must be a canonical UUID")
            if request_id != raw_request_id:
                return ActionResult(False, "Product request id must be a canonical UUID")

        command = list(argv)
        resolved = shutil.which(command[0])
        if resolved:
            command[0] = resolved

        process_id = str(uuid.uuid4())
        token = uuid.uuid4().hex
        root = self._process_root(project)
        root.mkdir(parents=True, exist_ok=True)
        state_path = self._process_state_path(project, process_id)
        log_path = self._process_log_path(project, process_id)
        stdin_path = self._process_stdin_path(project, process_id)
        stdin_path.touch(exist_ok=True)
        runtime = Path(__file__).with_name("persistent_process_runtime.py").resolve()
        # A frozen Desktop Product component is not a Python interpreter.
        # Re-enter the same verified executable through its private manager
        # entrypoint, just as the Linux Native Product component already does.
        native_frozen = bool(getattr(sys, "_ordax_native_runtime", False)
                             and getattr(sys, "frozen", False))
        desktop_frozen = bool(getattr(sys, "frozen", False)
                              and sys.platform == "win32"
                              and self.config.computer_access_source == "native-windows-dev"
                              and os.environ.get("ORDAX_RUNTIME_HOST_PROFILE") == "ordax-desktop")
        worker_generation = None
        worker_executable = sys.executable
        try:
            worker = installed_worker()
            if worker is not None:
                worker_executable, runtime, worker_generation = worker
        except (OSError, ValueError) as error:
            return ActionResult(False, f"persistent worker generation unavailable: {error}")
        manager_command = native_private_worker_command(str(worker_executable), [
            *(["-B"] if worker_generation else []),
            *(["--persistent-process-worker"] if native_frozen or desktop_frozen
              else [str(runtime)]),
            "--state", str(state_path),
            "--log", str(log_path),
            "--stdin-file", str(stdin_path),
            "--cwd", str(cwd),
            "--env-json", json.dumps(env, ensure_ascii=False, separators=(",", ":")),
            "--token", token,
            "--",
            *command,
        ])

        creationflags = 0
        start_new_session = False
        if os.name == "nt":
            creationflags = (
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
            if os.environ.get("ORDAX_PERSISTENT_BREAKAWAY_ALLOWED") == "1":
                creationflags |= getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
        else:
            start_new_session = True

        state = {
            "schema_version": 1,
            "process_id": process_id,
            **(
                {"scope_kind": "device", "device_id": project.device_id}
                if isinstance(project, _DeviceProcessScope)
                else {"project": project.slug}
            ),
            "token": token,
            **({
                "worker_generation": worker_generation,
                "worker_manager_cwd": str(project.root.resolve()),
                "worker_child_cwd": str(cwd.resolve()),
            } if worker_generation else {}),
            "state": "starting",
            "cwd": (
                str(cwd) if isinstance(project, _DeviceProcessScope)
                else cwd.relative_to(project.root.resolve()).as_posix() if cwd != project.root.resolve() else "."
            ),
            "argv": argv,
            **({"task_title": task_title} if task_title else {}),
            **({
                "mission": {
                    "id": mission_id,
                    "project_label": mission_project,
                    **({"definition": mission_definition} if mission_definition else {}),
                    **({"resume": mission_resume} if mission_resume else {}),
                }
            } if mission_id else {}),
            **({"request_id": request_id} if request_id else {}),
            "log_path": str(log_path),
            "started_at_unix": time.time(),
            "heartbeat_at_unix": time.time(),
            "last_activity_at_unix": time.time(),
        }
        temp = state_path.with_suffix(".tmp")
        temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(state_path)

        try:
            manager_environment = None
            if native_frozen or desktop_frozen:
                manager_environment = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
            # The detached manager must report failures occurring *before* it
            # writes manager_ready_at_unix. Discarding stderr produced silent
            # 'ownership_valid=false' with no cause on Windows devices.
            # Reuse the one private process log, not another diagnostics store.
            with log_path.open("a", encoding="utf-8", errors="replace") as bootstrap_log:
                manager = subprocess.Popen(
                    manager_command,
                    cwd=str(project.root),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=bootstrap_log,
                    shell=False,
                    creationflags=creationflags,
                    start_new_session=start_new_session,
                    env=manager_environment,
                )
            handles = getattr(self, "_persistent_process_handles", None)
            if handles is None:
                handles = {}
                self._persistent_process_handles = handles
            handles[process_id] = manager
            launch_tokens = getattr(self, "_persistent_process_launch_tokens", None)
            if launch_tokens is None:
                launch_tokens = {}
                self._persistent_process_launch_tokens = launch_tokens
            launch_tokens[process_id] = token
        except OSError as error:
            state.update({"state": "failed", "error": str(error), "ended_at_unix": time.time()})
            state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
            return ActionResult(
                False,
                f"cannot start persistent process: {error}",
                self._public_process_state(state),
            )

        requested_wait = min(max(float(payload.get("wait_seconds", 0.5)), 0.1), 5.0)
        # The caller's wait preference must not shorten the supervisor's own
        # startup handshake. A small fixed floor prevents Windows launcher/runtime
        # PID transitions and antivirus/process-enumeration latency from turning a
        # healthy process into a false startup failure.
        # Windows may delay the private Python bootstrap (AV/DLL scanning)
        # after Popen succeeds. Observe the actual authenticated journal and
        # manager exit, rather than killing a live owned manager after 3s.
        # This remains bounded and never grants execution before child proof.
        handshake_deadline = time.monotonic() + max(
            10.0 if os.name == "nt" else 3.0, requested_wait,
        )
        while time.monotonic() < handshake_deadline:
            current_raw = self._load_process_state(project, process_id)
            lifecycle = str(current_raw.get("state") or "")
            if lifecycle in {"running", "failed", "exited", "stopped"}:
                break
            if manager.poll() is not None:
                break
            time.sleep(0.05)

        # After the initial state file is created, the detached runtime is the
        # sole writer of manager_pid/lifecycle. Do not patch those fields from
        # the caller process: doing so can overwrite a concurrent atomic runtime
        # update and reintroduce a startup race.
        current_raw = self._load_process_state(project, process_id)
        current = self._public_process_state(current_raw)
        # The detached supervisor can execute and finish a short command
        # before the startup handshake reads its state. A finished child is
        # not a launch failure: honor only the supervisor's durable exit
        # receipt, bound to this exact local launch token and child PID.
        launched = bool(
            current_raw.get("token") == token
            and current_raw.get("manager_ready_at_unix")
            and current_raw.get("child_pid")
            and current_raw.get("running_at_unix")
        )
        finished = bool(
            launched
            and current_raw.get("state") in {"exited", "failed"}
            and type(current_raw.get("returncode")) is int
        )
        completed_ok = bool(
            finished
            and current_raw.get("state") == "exited"
            and current_raw["returncode"] == 0
        )
        started_ok = bool(
            (current_raw.get("state") == "running"
             and current_raw.get("child_pid")
             and current_raw.get("running_at_unix")
             and current.get("ownership_valid")
             and current.get("running"))
            or completed_ok
        )
        # Do not terminate a worker that has already durably reported its
        # terminal state. This also preserves its exit code and log file.
        if not started_ok and current_raw.get("state") not in {"exited", "failed", "stopped"} and manager.poll() is None:
            try:
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/PID", str(manager.pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=WINDOWS_CHILD_TREE_STOP_TIMEOUT_SECONDS,
                        shell=False,
                    )
                else:
                    try:
                        os.killpg(manager.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                manager.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                pass
            getattr(self, "_persistent_process_handles", {}).pop(process_id, None)
            getattr(self, "_persistent_process_launch_tokens", {}).pop(process_id, None)
            current = self._public_process_state(self._load_process_state(project, process_id))
        if not started_ok and not finished:
            # Only a confirmed child launch may be reported ready. Preserve
            # the exact supervised process ID for local diagnostics, without
            # leaking argv, token or internal Runtime paths in error messages.
            current["startup_failure"] = (
                "manager_exited_before_handshake"
                if manager.poll() is not None and not current_raw.get("manager_ready_at_unix")
                else "manager_handshake_not_confirmed"
            )
        return ActionResult(
            started_ok,
            ("persistent process completed" if completed_ok
             else "persistent process started" if started_ok
             else "persistent process exited with failure" if finished
             else "persistent process failed to start"),
            current,
        )

    def _latest_mission_checkpoint(self, project: Any, process_id: str) -> dict[str, Any] | None:
        """Read bounded, *unverified* child stdout; do not create another state store."""
        path = self._process_log_path(project, process_id)
        try:
            with path.open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                end = handle.tell()
                start = max(0, end - 32768)
                handle.seek(start)
                data = handle.read(32768).decode("utf-8", "replace")
        except OSError:
            return None
        if start:
            data = data.partition("\n")[2]
        # An unfinished line is not a durable checkpoint, even if it has valid JSON.
        if not data.endswith("\n"):
            data = data.rpartition("\n")[0]
        prefix = "ORDAX_MISSION_CHECKPOINT|"
        latest = None
        for line in data.splitlines():
            if not line.startswith(prefix) or len(line) > 1200:
                continue
            try:
                item = json.loads(line[len(prefix):])
                if not isinstance(item, dict):
                    continue
                step, total = item.get("step"), item.get("total")
                stage, status = item.get("stage"), item.get("status")
                summary, resume_ref = item.get("summary", ""), item.get("resume_ref", "")
                step_id = item.get("step_id", "")
                idempotency_key = item.get("idempotency_key", "")
                if (
                    type(step) is not int or type(total) is not int
                    or not 0 <= step <= total <= 100000 or total == 0
                    or status not in ("running", "waiting", "blocked", "failed", "completed")
                    or not isinstance(stage, str) or not 1 <= len(stage) <= 80
                    or any(ord(ch) < 32 for ch in stage)
                    or not isinstance(summary, str) or len(summary) > 160
                    or any(ord(ch) < 32 for ch in summary)
                    or not isinstance(resume_ref, str) or len(resume_ref) > 160
                    or any(ord(ch) < 32 for ch in resume_ref)
                    or not isinstance(step_id, str) or len(step_id) > 80
                    or (step_id and _MISSION_LABEL_PATTERN.fullmatch(step_id) is None)
                    or not isinstance(idempotency_key, str) or len(idempotency_key) > 80
                    or (idempotency_key and _MISSION_LABEL_PATTERN.fullmatch(idempotency_key) is None)
                ):
                    continue
            except (ValueError, TypeError):
                continue
            latest = {
                "step": step, "total": total, "stage": stage, "status": status,
                "summary": summary, "resume_ref": resume_ref,
                **({"step_id": step_id} if step_id else {}),
                **({"idempotency_key": idempotency_key} if idempotency_key else {}),
                "source": "unverified_child_stdout",
            }
        return latest

    @staticmethod
    def _mission_lifecycle(
        state: dict[str, Any], checkpoint: dict[str, Any] | None,
        *, manifest_complete: bool | None = None,
    ) -> str:
        process_state = str(state.get("state") or "unknown")
        checkpoint_state = checkpoint.get("status") if isinstance(checkpoint, dict) else None
        if process_state == "starting":
            return "queued"
        if process_state == "failed" or checkpoint_state == "failed":
            return "failed"
        if process_state in {"stopped", "stale"} or checkpoint_state == "blocked":
            return "blocked"
        if checkpoint_state == "waiting":
            return "waiting"
        if process_state in {"running", "stopping"}:
            return "waiting" if checkpoint_state == "completed" else "running"
        if process_state == "exited":
            if state.get("returncode") != 0:
                return "failed"
            return "completed" if checkpoint_state == "completed" and manifest_complete is not False else "waiting"
        return "waiting"

    def _mission_view(
        self, project: Any, state: dict[str, Any], checkpoint: dict[str, Any] | None,
        *, compact: bool = False,
    ) -> dict[str, Any] | None:
        raw = state.get("mission")
        if not isinstance(raw, dict) or not isinstance(raw.get("id"), str):
            return None
        process_id = str(state.get("process_id") or "")
        scope = ({"kind": "device", "device_id": state.get("device_id")}
                 if state.get("scope_kind") == "device"
                 else {"kind": "project", "project": state.get("project")})
        try:
            activity = float(state.get("last_activity_at_unix") or self._process_log_path(
                project, process_id,
            ).stat().st_mtime)
        except (OSError, TypeError, ValueError):
            activity = state.get("started_at_unix")
        heartbeat = (state.get("heartbeat_at_unix") or state.get("running_at_unix")
                     or state.get("manager_ready_at_unix") or state.get("started_at_unix"))
        definition = raw.get("definition")
        manifest_match: bool | None = None
        manifest_complete: bool | None = None
        if isinstance(definition, dict) and checkpoint is not None:
            steps = definition.get("steps", [])
            step = checkpoint.get("step")
            step_id = checkpoint.get("step_id")
            manifest_match = (
                isinstance(steps, list)
                and type(step) is int and 1 <= step <= len(steps)
                and checkpoint.get("total") == len(steps)
                and isinstance(step_id, str)
                and isinstance(steps[step - 1], dict)
                and steps[step - 1].get("id") == step_id
            )
            manifest_complete = (
                manifest_match is True
                and step == len(steps)
                and checkpoint.get("status") == "completed"
            )
        status = self._mission_lifecycle(
            state, checkpoint, manifest_complete=manifest_complete,
        )
        view: dict[str, Any] = {
            "id": raw["id"], "project_label": raw.get("project_label", ""),
            "status": status, "scope": scope, "process_id": process_id,
            "heartbeat_at_unix": heartbeat, "last_activity_at_unix": activity,
            "verification_required": status == "completed",
        }
        if isinstance(state.get("request_id"), str):
            view["request_id"] = state["request_id"]
        if isinstance(definition, dict):
            view["objective"] = definition.get("objective")
            view["scope_description"] = definition.get("scope")
            if compact:
                view["step_count"] = len(definition.get("steps", []))
            else:
                view["definition"] = definition
        resume = raw.get("resume")
        if isinstance(resume, dict):
            view["resume"] = dict(resume)
        if checkpoint is not None:
            progress = dict(checkpoint)
            if isinstance(definition, dict):
                progress["manifest_match"] = manifest_match is True
                progress["terminal_checkpoint_valid"] = manifest_complete is True
            view["progress"] = progress
        return view

    def process_status(self, payload: dict[str, Any]) -> ActionResult:
        return self._process_status_scoped(payload, self._project(payload))

    def computer_process_status(self, payload: dict[str, Any]) -> ActionResult:
        return self._process_status_scoped(payload, self._device_process_scope())

    def _process_status_scoped(self, payload: dict[str, Any], project: Any) -> ActionResult:
        process_id = str(payload.get("process_id") or "")
        raw_state = self._load_process_state(project, process_id)
        state = self._public_process_state(raw_state)
        if isinstance(state.get("mission"), dict):
            checkpoint = self._latest_mission_checkpoint(project, process_id)
            if checkpoint is not None:
                state["latest_checkpoint"] = checkpoint
            state["mission"] = self._mission_view(project, state, checkpoint)
        return ActionResult(True, "persistent process status ready", state)

    def process_list(self, payload: dict[str, Any]) -> ActionResult:
        return self._process_list_scoped(payload, self._project(payload))

    def computer_process_list(self, payload: dict[str, Any]) -> ActionResult:
        return self._process_list_scoped(payload, self._device_process_scope())

    def _process_list_scoped(self, payload: dict[str, Any], project: Any) -> ActionResult:
        # Historical receipts are kept for cross-chat continuity, not returned
        # wholesale: hundreds of full argv records exceed the MCP gateway limit.
        # Returned listings are bounded for the Product MCP transport.
        limit = 24
        mission_id = payload.get("mission_id")
        mission_project = payload.get("mission_project")
        offset = payload.get("offset", 0)
        label_pattern = r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}"
        if mission_id is not None and (not isinstance(mission_id, str) or re.fullmatch(label_pattern, mission_id) is None):
            return ActionResult(False, "mission_id must be a safe label of 1..80 characters")
        if mission_project is not None and (not isinstance(mission_project, str) or re.fullmatch(label_pattern, mission_project) is None):
            return ActionResult(False, "mission_project must be a safe label of 1..80 characters")
        if mission_project is not None and mission_id is None:
            return ActionResult(False, "mission_project requires mission_id")
        if type(offset) is not int or not 0 <= offset <= 1000000:
            return ActionResult(False, "offset must be an integer between 0 and 1000000")
        root = self._process_root(project)
        candidates: list[dict[str, Any]] = []
        if root.is_dir():
            paths = tuple(root.glob("*.json"))

            def read_receipt(path: Path) -> tuple[Path, Any] | None:
                try:
                    return path, json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError, TypeError, json.JSONDecodeError):
                    return None

            # Windows filesystem filters/antivirus can make serial historical
            # receipt reads dominate mission recovery. Bound parallel I/O so a
            # large history remains responsive without adding a second index/store.
            if paths:
                with ThreadPoolExecutor(
                    max_workers=min(16, len(paths)),
                    thread_name_prefix="ordax-process-list",
                ) as executor:
                    for item in executor.map(read_receipt, paths):
                        if item is None:
                            continue
                        path, state = item
                        if not isinstance(state, dict):
                            continue
                        try:
                            process_id = str(state.get("process_id") or "")
                            started = float(state.get("started_at_unix") or 0)
                            if not 0 <= started < 1e12:
                                continue
                            if path.stem == process_id and self._scope_identity_matches(project, state):
                                uuid.UUID(process_id)
                                candidates.append(state)
                        except (OSError, ValueError, TypeError, json.JSONDecodeError):
                            continue
        total_registered = len(candidates)
        if mission_id is not None:
            candidates = [
                state for state in candidates
                if isinstance(state.get("mission"), dict)
                and state["mission"].get("id") == mission_id
                and (mission_project is None or state["mission"].get("project_label") == mission_project)
            ]
        candidates.sort(key=lambda value: (float(value.get("started_at_unix") or 0), value["process_id"]), reverse=True)
        live_pids: set[int] = set()
        for state in candidates:
            if state.get("state") not in {"starting", "running", "stopping"}:
                continue
            try:
                pid = int(state.get("manager_pid") or 0)
            except (TypeError, ValueError):
                continue
            if pid > 0:
                live_pids.add(pid)
        commandlines_by_pid = self._commandlines_for_pids(live_pids)

        def brief(state: dict[str, Any]) -> dict[str, Any]:
            argv = state.get("argv") or []
            command = Path(argv[0]).name if isinstance(argv, list) and argv and isinstance(argv[0], str) else "Process"
            result = {
                "process_id": state["process_id"],
                "title": state.get("task_title") or command,
                "state": state["state"],
                "running": state.get("running", False),
                "started_at_unix": state.get("started_at_unix"),
                "ended_at_unix": state.get("ended_at_unix"),
                "ownership_valid": state.get("ownership_valid", False),
            }
            if isinstance(state.get("request_id"), str):
                result["request_id"] = state["request_id"]
            mission = state.get("mission")
            if isinstance(mission, dict) and isinstance(mission.get("id"), str):
                checkpoint = self._latest_mission_checkpoint(project, state["process_id"])
                result["mission"] = self._mission_view(project, state, checkpoint, compact=True)
                if checkpoint is not None:
                    result["latest_checkpoint"] = checkpoint
            return result

        active: list[dict[str, Any]] = []
        active_ids: set[str] = set()
        checked_current: dict[str, dict[str, Any]] = {}
        for raw in candidates:
            if raw.get("state") not in {"starting", "running", "stopping"}:
                continue
            try:
                pid = int(raw.get("manager_pid") or 0)
            except (ValueError, TypeError):
                continue
            if pid and not self._pid_running(pid):
                continue
            if not pid and time.time() - float(raw.get("started_at_unix") or 0) > 10:
                continue
            try:
                state = self._public_process_state(
                    self._load_process_state(project, raw["process_id"]),
                    commandlines_by_pid=commandlines_by_pid,
                )
                checked_current[raw["process_id"]] = state
                if state["running"]:
                    active.append(state)
                    active_ids.add(raw["process_id"])
            except (OSError, ValueError, KeyError):
                continue
        # Active receipts precede history; only the requested page reads old logs.
        ordered = active + [raw for raw in candidates if raw["process_id"] not in active_ids]
        selected = ordered[offset:offset + limit]
        items: list[dict[str, Any]] = []
        for raw in selected:
            try:
                process_id = raw["process_id"]
                if process_id in checked_current:
                    # Active/stale candidates were already reconciled above.
                    # Avoid repeating expensive Windows ownership probes.
                    state = checked_current[process_id]
                elif raw.get("state") in {"exited", "failed", "stopped"}:
                    # Terminal receipts are historical records, not live claims.
                    # Checking their old PIDs can hit unrelated reused Windows
                    # processes and launch one costly CIM probe per receipt.
                    state = {**raw, "running": False, "ownership_valid": False}
                else:
                    # Keep live/starting transitions authoritative and checked.
                    state = self._public_process_state(
                        self._load_process_state(project, process_id),
                        commandlines_by_pid=commandlines_by_pid,
                    )
                items.append(brief(state))
            except (OSError, ValueError, KeyError):
                continue
        next_offset = offset + len(selected) if offset + len(selected) < len(ordered) else None
        return ActionResult(True, "persistent process list ready", {
            **({"device_id": project.device_id} if isinstance(project, _DeviceProcessScope) else {"project": project.slug}),
            "processes": items,
            "total_registered": total_registered,
            "total_matching": len(candidates),
            "offset": offset,
            "next_offset": next_offset,
            "returned": len(items),
            "truncated": next_offset is not None,
        })

    def process_logs(self, payload: dict[str, Any]) -> ActionResult:
        return self._process_logs_scoped(payload, self._project(payload))

    def computer_process_logs(self, payload: dict[str, Any]) -> ActionResult:
        return self._process_logs_scoped(payload, self._device_process_scope())

    def _process_logs_scoped(self, payload: dict[str, Any], project: Any) -> ActionResult:
        process_id = str(payload.get("process_id") or "")
        state = self._public_process_state(self._load_process_state(project, process_id))
        max_bytes = int(payload.get("max_bytes", 65536))
        if not 1024 <= max_bytes <= 262144:
            return ActionResult(False, "max_bytes must be between 1024 and 262144")
        cursor = payload.get("offset")
        if cursor is not None and (type(cursor) is not int or not 0 <= cursor <= 9007199254740991):
            return ActionResult(False, "offset must be a non-negative JSON-safe byte integer")
        path = self._process_log_path(project, process_id)
        if not path.is_file():
            if cursor is not None:
                return ActionResult(True, "persistent process has no logs yet", {
                    "process": state, "tail": "", "size_bytes": 0,
                    "truncated": False, "start_offset": 0, "next_offset": 0,
                    "has_more": False, "read_mode": "cursor",
                })
            return ActionResult(True, "persistent process has no logs yet", {"process": state, "tail": ""})
        size = path.stat().st_size
        if cursor is not None and cursor > size:
            # A rotated/truncated log cannot silently reuse an old cursor.
            return ActionResult(False, "log cursor is beyond current file size", {
                "error_code": "process_log_cursor_stale", "size_bytes": size,
            })
        start_offset = cursor if cursor is not None else max(0, size - max_bytes)
        with path.open("rb") as handle:
            handle.seek(start_offset)
            chunk = handle.read(max_bytes)
        if cursor is None:
            # Backward-compatible tail mode: drop the possibly partial first line.
            text = chunk.decode("utf-8", "replace")
            if start_offset and "\n" in text:
                text = text.split("\n", 1)[1]
            return ActionResult(True, "persistent process logs ready", {
                "process": state, "tail": text, "size_bytes": size,
                "truncated": start_offset > 0,
            })
        # Cursor mode must not lose a UTF-8 codepoint when read() cuts through
        # a multibyte sequence. Revisit only the trailing 1..3 pending bytes.
        import codecs
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        # A completed log may end in malformed/incomplete UTF-8. Finalize at
        # EOF only for non-running processes; a live writer may finish the
        # codepoint in a later write and must keep the original byte cursor.
        finalized = (start_offset + len(chunk) >= size and not state.get("running", False))
        text = decoder.decode(chunk, final=finalized)
        pending_bytes = decoder.getstate()[0]
        next_offset = start_offset + len(chunk) - len(pending_bytes)
        return ActionResult(True, "persistent process logs ready", {
            "process": state, "tail": text, "size_bytes": size,
            "truncated": start_offset > 0,
            "start_offset": start_offset, "next_offset": next_offset,
            "has_more": next_offset < size, "read_mode": "cursor",
        })

    def process_write_stdin(self, payload: dict[str, Any]) -> ActionResult:
        return self._process_write_stdin_scoped(payload, self._project(payload))

    def computer_process_write_stdin(self, payload: dict[str, Any]) -> ActionResult:
        return self._process_write_stdin_scoped(payload, self._device_process_scope())

    def _process_write_stdin_scoped(self, payload: dict[str, Any], project: Any) -> ActionResult:
        process_id = str(payload.get("process_id") or "")
        state = self._public_process_state(self._load_process_state(project, process_id))
        if not state.get("running") or not state.get("ownership_valid"):
            return ActionResult(False, "persistent process is not running or not owned by ORDAX", state)

        text = payload.get("text")
        if not isinstance(text, str):
            return ActionResult(False, "text must be a string")
        encoded = text.encode("utf-8")
        if len(encoded) > 64 * 1024:
            return ActionResult(False, "stdin payload exceeds 65536 bytes")
        newline = bool(payload.get("newline", True))

        path = self._process_stdin_path(project, process_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        entry = json.dumps(
            {"text": text, "newline": newline, "created_at_unix": time.time()},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        try:
            with path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(entry + "\n")
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as error:
            return ActionResult(False, f"persistent process stdin write failed: {error}", state)

        return ActionResult(
            True,
            "persistent process stdin queued",
            {
                "process_id": process_id,
                "queued_bytes": len(encoded),
                "newline": newline,
            },
        )

    def process_stop(self, payload: dict[str, Any]) -> ActionResult:
        return self._process_stop_scoped(payload, self._project(payload))

    def computer_process_stop(self, payload: dict[str, Any]) -> ActionResult:
        return self._process_stop_scoped(payload, self._device_process_scope())

    def _process_stop_scoped(self, payload: dict[str, Any], project: Any) -> ActionResult:
        process_id = str(payload.get("process_id") or "")
        state = self._public_process_state(self._load_process_state(project, process_id))
        pid = int(state.get("manager_pid") or 0)
        if not state.get("running"):
            if state.get("state") == "stale":
                return ActionResult(False, "refusing to stop a process not owned by ORDAX", state)
            return ActionResult(True, "persistent process is already stopped", state)
        if not state.get("ownership_valid"):
            return ActionResult(False, "refusing to stop a process not owned by ORDAX", state)

        handles = getattr(self, "_persistent_process_handles", {})
        handle = handles.get(process_id)
        termination_pid = pid
        if handle is not None and handle.poll() is None:
            # A Windows venv launcher can differ from the supervised runtime PID.
            # Keep its root PID available only for the forced fallback path.
            termination_pid = int(handle.pid)

        # Normal shutdown is cooperative. The runtime already owns a durable
        # stdin/control queue, so ask the supervisor to stop its child, flush its
        # final state/log writes, and exit cleanly before considering force.
        control_error = ""
        try:
            stdin_path = self._process_stdin_path(project, process_id)
            control_entry = json.dumps(
                {"control": "stop", "created_at_unix": time.time()},
                ensure_ascii=False,
                separators=(",", ":"),
            )
            with stdin_path.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(control_entry + "\n")
                stream.flush()
                os.fsync(stream.fileno())
        except OSError as error:
            control_error = str(error)

        # On Windows the supervisor's child-tree shutdown may itself wait up to
        # 15 seconds for taskkill. Killing its manager after only three seconds
        # races that cleanup and can leave an orphaned child or stale journal.
        # Retain the shorter grace on POSIX.
        graceful_deadline = time.monotonic() + (WINDOWS_CHILD_TREE_STOP_TIMEOUT_SECONDS + 3.0 if os.name == "nt" else 3.0)
        while time.monotonic() < graceful_deadline:
            manager_running = self._pid_running(pid)
            root_running = bool(
                handle is not None
                and handle.poll() is None
            ) or self._pid_running(termination_pid)
            if not manager_running and not root_running:
                break
            time.sleep(0.05)

        manager_running = self._pid_running(pid)
        root_running = bool(
            handle is not None
            and handle.poll() is None
        ) or self._pid_running(termination_pid)

        if manager_running or root_running:
            try:
                if os.name == "nt":
                    completed = subprocess.run(
                        ["taskkill", "/PID", str(termination_pid), "/T", "/F"],
                        capture_output=True,
                        text=True,
                        timeout=WINDOWS_CHILD_TREE_STOP_TIMEOUT_SECONDS,
                        shell=False,
                    )
                    # A nonzero taskkill exit can race the manager's own
                    # successful cooperative exit (Windows launcher handoff).
                    # Wait for actual observed termination before returning a
                    # failure; the command's exit code is not ownership proof.
                    if completed.returncode != 0:
                        control_error = control_error or "windows_process_tree_fallback_unconfirmed"
                else:
                    os.kill(pid, signal.SIGTERM)
            except (OSError, subprocess.TimeoutExpired) as error:
                return ActionResult(False, f"persistent process stop failed: {error}", state)

            forced_deadline = time.monotonic() + 5.0
            while time.monotonic() < forced_deadline:
                root_running = self._pid_running(termination_pid)
                manager_running = self._pid_running(pid)
                if not root_running and not manager_running:
                    break
                time.sleep(0.05)

            # A venv python launcher may no longer own the real supervisor
            # process. Only target that manager PID if a fresh command-line
            # probe still proves the exact launch token and script identity.
            # Without that proof, fail closed rather than killing a reused PID.
            if os.name == "nt" and self._pid_running(pid) and pid != termination_pid:
                fresh = self._load_process_state(project, process_id)
                token = str(fresh.get("token") or "")
                commandline = self._commandline(pid)
                if token and "persistent_process_runtime.py" in commandline and token in commandline:
                    try:
                        subprocess.run(
                            ["taskkill", "/PID", str(pid), "/T", "/F"],
                            capture_output=True, text=True,
                            timeout=WINDOWS_CHILD_TREE_STOP_TIMEOUT_SECONDS, shell=False,
                        )
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                    retry_deadline = time.monotonic() + 5.0
                    while time.monotonic() < retry_deadline and self._pid_running(pid):
                        time.sleep(0.05)

        handle = handles.pop(process_id, None)
        getattr(self, "_persistent_process_launch_tokens", {}).pop(process_id, None)
        if handle is not None:
            try:
                handle.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        elif os.name != "nt":
            try:
                os.waitpid(pid, os.WNOHANG)
            except (ChildProcessError, OSError):
                pass
        files_released = True
        if os.name == "nt":
            files_released = self._wait_process_files_released(
                project,
                process_id,
                timeout_seconds=2.0,
            )

        final = self._public_process_state(self._load_process_state(project, process_id))
        final["running"] = False
        final["ownership_valid"] = False
        final["files_released"] = files_released
        if final.get("state") in {"starting", "running", "stopping"}:
            final["state"] = "stopped"

        stopped = bool(not self._pid_running(pid) and files_released)
        return ActionResult(
            stopped,
            "persistent process stopped" if stopped else "persistent process stop incomplete",
            final,
        )
