"""Canonical Product audit sink: append-only local JSONL, no network.

The Product gateway requires a ``ProductAuditSink`` and fails closed
(``audit_unavailable``) whenever the sink raises, so a missing sink used to
refuse every Product action. This module is the canonical sink: every
``ProductAuditEvent`` is persisted as one JSON object per line under
``state_dir/audit/audit.jsonl`` on this device, with rotation and a hard
bound on total size. There is no D1, Supabase, operator or any other network
upload path, by design: audit must survive without connectivity, and a cloud
copy (if the owner ever wants one) is a separate replicator that tails these
files, never a gate on execution.

Reading: the files are plain JSONL, readable through the existing
``computer_text_read`` / ``computer_text_read_batch`` device tools; no new
MCP tool is needed. Rotated files are named
``audit-<UTC YYYYMMDD-HHMMSS>-<pid>-<seq>.jsonl`` and the newest records are
always in ``audit.jsonl``.
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .product_gateway import ProductAuditEvent

AUDIT_SCHEMA = "ordax.product-audit/1"
AUDIT_DIRNAME = "audit"
AUDIT_FILENAME = "audit.jsonl"
AUDIT_MAX_BYTES = 5 * 1024 * 1024
AUDIT_MAX_FILES = 10
AUDIT_MAX_STRING = 512
AUDIT_MAX_PAYLOAD_FIELDS = 64
AUDIT_MAX_PAYLOAD_FIELD_LEN = 128


def audit_current_path(state_dir: Path | str) -> Path:
    """Path of the live audit file for a device state dir."""
    return Path(state_dir) / AUDIT_DIRNAME / AUDIT_FILENAME


def _require_str(value: object, field: str) -> str:
    if not isinstance(value, str) or not value or len(value) > AUDIT_MAX_STRING:
        raise ValueError(f"audit event {field} must be a non-empty string")
    return value


def _validate_event(event: Any) -> None:
    """Fail closed on a malformed event; the gateway maps any sink error to
    ``audit_unavailable`` and refuses the action instead of running it
    without a trail. A well-formed gateway event never fails validation."""
    occurred_at = getattr(event, "occurred_at_unix", None)
    if type(occurred_at) is not int or occurred_at < 0:
        raise ValueError("audit event occurred_at_unix must be a non-negative int")
    try:
        datetime.fromtimestamp(occurred_at, tz=timezone.utc)
    except (OverflowError, OSError, ValueError) as error:
        raise ValueError("audit event occurred_at_unix is out of range") from error
    _require_str(getattr(event, "request_id", None), "request_id")
    _require_str(getattr(event, "subject_id", None), "subject_id")
    grant_id = getattr(event, "grant_id", None)
    if grant_id is not None:
        _require_str(grant_id, "grant_id")
    _require_str(getattr(event, "action", None), "action")
    project = getattr(event, "project", None)
    if project is not None:
        _require_str(project, "project")
    _require_str(getattr(event, "phase", None), "phase")
    _require_str(getattr(event, "decision", None), "decision")
    _require_str(getattr(event, "reason", None), "reason")
    payload_fields = getattr(event, "payload_fields", None)
    if (
        not isinstance(payload_fields, tuple)
        or len(payload_fields) > AUDIT_MAX_PAYLOAD_FIELDS
        or not all(
            isinstance(field, str) and field and len(field) <= AUDIT_MAX_PAYLOAD_FIELD_LEN
            for field in payload_fields
        )
    ):
        raise ValueError("audit event payload_fields must be a tuple of bounded strings")
    result_ok = getattr(event, "result_ok", None)
    if result_ok is not None and type(result_ok) is not bool:
        raise ValueError("audit event result_ok must be a bool or None")


def _record_dict(event: Any, device_id: str) -> dict[str, Any]:
    occurred_at = datetime.fromtimestamp(event.occurred_at_unix, tz=timezone.utc)
    return {
        "v": 1,
        "schema": AUDIT_SCHEMA,
        "occurred_at_unix": event.occurred_at_unix,
        "occurred_at": occurred_at.isoformat().replace("+00:00", "Z"),
        "request_id": event.request_id,
        "subject_id": event.subject_id,
        "device_id": device_id,
        "grant_id": event.grant_id,
        "action": event.action,
        "project": event.project,
        "phase": event.phase,
        "decision": event.decision,
        "reason": event.reason,
        "payload_fields": list(event.payload_fields),
        "result_ok": event.result_ok,
    }


def _write_all(fd: int, data: bytes) -> None:
    while data:
        written = os.write(fd, data)
        data = data[written:]


class LocalJsonlAuditSink:
    """Append-only JSONL audit sink under a device state dir.

    Thread-safe within the process (one lock serializes append + rotate),
    symlink-safe (the audit directory and the live file must be real paths
    under the state dir), and durable per record (flush + fsync). The
    directory is created lazily on first record so constructing the sink
    never fails for audit reasons; a write failure raises and the gateway
    fails the action closed instead of running it without a trail.
    """

    def __init__(
        self,
        state_dir: Path | str,
        device_id: str,
        *,
        max_bytes: int = AUDIT_MAX_BYTES,
        max_files: int = AUDIT_MAX_FILES,
    ):
        self._state_dir = Path(state_dir)
        if str(uuid.UUID(device_id)) != device_id:
            raise ValueError("audit sink device_id must be a canonical UUID")
        self._device_id = device_id
        if type(max_bytes) is not int or max_bytes <= 0:
            raise ValueError("audit sink max_bytes must be a positive int")
        if type(max_files) is not int or max_files < 0:
            raise ValueError("audit sink max_files must be a non-negative int")
        self._max_bytes = max_bytes
        self._max_files = max_files
        self._lock = threading.Lock()
        self._rotation_seq = 0

    def record(self, event: ProductAuditEvent) -> None:
        _validate_event(event)
        line = (
            json.dumps(_record_dict(event, self._device_id), ensure_ascii=False, separators=(",", ":"))
            + "\n"
        ).encode("utf-8")
        with self._lock:
            directory = self._ensure_dir()
            current = directory / AUDIT_FILENAME
            if current.is_symlink():
                raise ValueError("audit file must not be a symlink")
            self._rotate_if_needed(directory, current)
            fd = os.open(current, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                _write_all(fd, line)
                os.fsync(fd)
            finally:
                os.close(fd)

    def _ensure_dir(self) -> Path:
        raw = self._state_dir / AUDIT_DIRNAME
        if raw.is_symlink():
            raise ValueError("audit directory must not be a symlink")
        raw.mkdir(parents=True, exist_ok=True)
        resolved = raw.resolve()
        if resolved.is_symlink() or not resolved.is_dir():
            raise ValueError("audit directory is not a directory")
        return resolved

    def _rotate_if_needed(self, directory: Path, current: Path) -> None:
        try:
            size = current.stat().st_size
        except FileNotFoundError:
            return
        if size < self._max_bytes:
            return
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        self._rotation_seq += 1
        rotated = directory / f"audit-{stamp}-{os.getpid()}-{self._rotation_seq:06d}.jsonl"
        os.replace(current, rotated)
        self._prune(directory)

    def _prune(self, directory: Path) -> None:
        rotated = sorted(directory.glob("audit-*.jsonl"))
        while len(rotated) > self._max_files:
            rotated.pop(0).unlink(missing_ok=True)
