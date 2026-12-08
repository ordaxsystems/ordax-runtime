"""Read the canonical OrdaX Desktop health snapshot for Product heartbeats.

The Desktop owns the file and its schemas. Runtime reads only the fixed
%APPDATA%\\OrdaX OS Desktop Dev\\desktop-health.json location, extracts a
small allowlist, and never treats either field family as an authorization
grant. Missing, stale or malformed metadata is an observation gap, not a
heartbeat transport failure.
"""
from __future__ import annotations

import json
import os
import re
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

DESKTOP_HEALTH_SCHEMA = "ordax.desktop-health/1"
DESKTOP_SESSION_SCHEMA = "ordax.desktop-session/1"
MAX_HEALTH_BYTES = 64 * 1024
MAX_HEALTH_AGE = timedelta(seconds=180)
MAX_FUTURE_SKEW = timedelta(minutes=5)
MAX_SESSION_AGE = timedelta(minutes=10)

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_INSTANCE_ID = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)


def _parse_iso_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str) or not value or len(value) > 64:
        return None
    candidate = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(candidate)
    except (TypeError, ValueError, OverflowError):
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_json_constant(_value: str) -> None:
    raise ValueError("non-finite JSON value")


def _is_reparse_point(info: os.stat_result) -> bool:
    # Windows marks symlinks/junctions/reparse points in st_file_attributes.
    attributes = getattr(info, "st_file_attributes", 0)
    return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _read_bounded_regular_file(path: Path) -> bytes | None:
    try:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or _is_reparse_point(before):
            return None
        if before.st_size <= 0 or before.st_size > MAX_HEALTH_BYTES:
            return None

        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags)
        try:
            opened = os.fstat(descriptor)
            if not stat.S_ISREG(opened.st_mode) or _is_reparse_point(opened):
                return None
            if opened.st_size <= 0 or opened.st_size > MAX_HEALTH_BYTES:
                return None
            with os.fdopen(descriptor, "rb", closefd=False) as stream:
                payload = stream.read(MAX_HEALTH_BYTES + 1)
            if len(payload) > MAX_HEALTH_BYTES:
                return None
            return payload
        finally:
            os.close(descriptor)
    except (OSError, ValueError):
        return None


def _instance_metadata(snapshot: Mapping[str, Any]) -> tuple[str | None, str | None]:
    instance = snapshot.get("instance")
    if not isinstance(instance, dict):
        return None, None
    if set(instance) != {"instanceId", "catalogDigest", "createdAt"}:
        return None, None

    instance_id = instance.get("instanceId")
    catalog_digest = instance.get("catalogDigest")
    created_at = _parse_iso_timestamp(instance.get("createdAt"))
    if (
        not isinstance(instance_id, str)
        or _INSTANCE_ID.fullmatch(instance_id) is None
        or not isinstance(catalog_digest, str)
        or _SHA256.fullmatch(catalog_digest) is None
        or created_at is None
    ):
        return None, None
    return instance_id, catalog_digest


def _session_metadata(
    snapshot: Mapping[str, Any],
    *,
    now: datetime,
) -> dict[str, Any] | None:
    session = snapshot.get("session")
    if not isinstance(session, dict):
        return None
    if set(session) != {
        "schema", "accountAuthenticated", "pinUnlocked",
        "subjectFingerprint", "attestedAt",
    }:
        return None

    account_authenticated = session.get("accountAuthenticated")
    pin_unlocked = session.get("pinUnlocked")
    fingerprint = session.get("subjectFingerprint")
    attested_at = _parse_iso_timestamp(session.get("attestedAt"))
    if (
        session.get("schema") != DESKTOP_SESSION_SCHEMA
        or type(account_authenticated) is not bool
        or type(pin_unlocked) is not bool
        or not (
            fingerprint is None
            or (isinstance(fingerprint, str) and _SHA256.fullmatch(fingerprint))
        )
        or (not account_authenticated and fingerprint is not None)
        or attested_at is None
        or attested_at > now + MAX_FUTURE_SKEW
        or now - attested_at > MAX_SESSION_AGE
    ):
        return None

    return {
        "account_authenticated": account_authenticated,
        "pin_unlocked": pin_unlocked,
        "subject_fingerprint": fingerprint,
        "attested_at": attested_at.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
    }


def canonical_desktop_heartbeat_metadata(
    value: object,
    *,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Validate a provider snapshot and return only the three wire fields."""
    if not isinstance(value, dict) or set(value) != {
        "instance_id", "catalog_digest", "desktop_session",
    }:
        return None

    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        return None
    current = current.astimezone(timezone.utc)

    instance_id = value.get("instance_id")
    catalog_digest = value.get("catalog_digest")
    if instance_id is None and catalog_digest is None:
        normalized_instance = (None, None)
    elif (
        isinstance(instance_id, str)
        and _INSTANCE_ID.fullmatch(instance_id)
        and isinstance(catalog_digest, str)
        and _SHA256.fullmatch(catalog_digest)
    ):
        normalized_instance = (instance_id, catalog_digest)
    else:
        return None

    session = value.get("desktop_session")
    if session is not None:
        if not isinstance(session, dict) or set(session) != {
            "account_authenticated", "pin_unlocked", "subject_fingerprint", "attested_at",
        }:
            return None
        account_authenticated = session.get("account_authenticated")
        pin_unlocked = session.get("pin_unlocked")
        fingerprint = session.get("subject_fingerprint")
        attested_at = _parse_iso_timestamp(session.get("attested_at"))
        if (
            type(account_authenticated) is not bool
            or type(pin_unlocked) is not bool
            or not (
                fingerprint is None
                or (isinstance(fingerprint, str) and _SHA256.fullmatch(fingerprint))
            )
            or (not account_authenticated and fingerprint is not None)
            or attested_at is None
            or attested_at > current + MAX_FUTURE_SKEW
            or current - attested_at > MAX_SESSION_AGE
        ):
            return None
        session = {
            "account_authenticated": account_authenticated,
            "pin_unlocked": pin_unlocked,
            "subject_fingerprint": fingerprint,
            "attested_at": attested_at.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        }

    return {
        "instance_id": normalized_instance[0],
        "catalog_digest": normalized_instance[1],
        "desktop_session": session,
    }


def read_desktop_health_metadata(
    appdata_dir: str | os.PathLike[str] | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Read fresh, canonical Desktop metadata from the fixed APPDATA location.

    The optional directory argument exists for deterministic tests only; the
    production caller omits it and therefore cannot select an arbitrary file.
    """
    root_value = appdata_dir if appdata_dir is not None else os.environ.get("APPDATA")
    if not isinstance(root_value, (str, os.PathLike)) or not str(root_value):
        return None

    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        return None
    current = current.astimezone(timezone.utc)

    try:
        directory = Path(root_value) / "OrdaX OS Desktop Dev"
        directory_info = directory.lstat()
        if not stat.S_ISDIR(directory_info.st_mode) or _is_reparse_point(directory_info):
            return None
        path = directory / "desktop-health.json"
        payload = _read_bounded_regular_file(path)
        if payload is None:
            return None
        snapshot = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_json_constant,
        )
        if not isinstance(snapshot, dict) or snapshot.get("schema") != DESKTOP_HEALTH_SCHEMA:
            return None
        updated_at = _parse_iso_timestamp(snapshot.get("updatedAt"))
        if (
            updated_at is None
            or updated_at > current + MAX_FUTURE_SKEW
            or current - updated_at > MAX_HEALTH_AGE
        ):
            return None

        instance_id, catalog_digest = _instance_metadata(snapshot)
        session = _session_metadata(snapshot, now=current)
        return canonical_desktop_heartbeat_metadata({
            "instance_id": instance_id,
            "catalog_digest": catalog_digest,
            "desktop_session": session,
        }, now=current)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError, OverflowError):
        return None
