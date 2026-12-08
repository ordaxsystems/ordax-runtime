from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from ordax_dev_agent.desktop_health_metadata import (
    canonical_desktop_heartbeat_metadata,
    read_desktop_health_metadata,
)

INSTANCE_ID = "123e4567-e89b-42d3-a456-426614174000"
CATALOG_DIGEST = "a" * 64
SUBJECT_FINGERPRINT = "b" * 64
NOW = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)


def snapshot(*, updated_at: datetime | None = None, instance=None, session=None, **extra):
    return {
        "schema": "ordax.desktop-health/1",
        "app": "OrdaX OS Desktop Dev",
        "version": "0.1.0-alpha.21",
        "pid": 1234,
        "activeSha": None,
        "sourceSha": None,
        "host": {"state": "ready"},
        "native": {"state": "ready"},
        "surface": {"state": "mounted"},
        "window": None,
        "instance": instance if instance is not None else {
            "instanceId": INSTANCE_ID,
            "catalogDigest": CATALOG_DIGEST,
            "createdAt": (NOW - timedelta(minutes=3)).isoformat().replace("+00:00", "Z"),
        },
        "session": session if session is not None else {
            "schema": "ordax.desktop-session/1",
            "accountAuthenticated": True,
            "pinUnlocked": True,
            "subjectFingerprint": SUBJECT_FINGERPRINT,
            "attestedAt": (NOW - timedelta(seconds=30)).isoformat().replace("+00:00", "Z"),
        },
        "stages": [],
        "updatedAt": (updated_at or (NOW - timedelta(seconds=10))).isoformat().replace("+00:00", "Z"),
        **extra,
    }


class DesktopHealthMetadataTests(unittest.TestCase):
    def write_snapshot(self, root: Path, value: dict) -> Path:
        directory = root / "OrdaX OS Desktop Dev"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "desktop-health.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def test_reads_instance_and_session_from_one_fresh_desktop_snapshot(self):
        with tempfile.TemporaryDirectory() as raw:
            self.write_snapshot(Path(raw), snapshot(extra_future_field={"safe": True}))
            result = read_desktop_health_metadata(raw, now=NOW)
        self.assertEqual(result, {
            "instance_id": INSTANCE_ID,
            "catalog_digest": CATALOG_DIGEST,
            "desktop_session": {
                "account_authenticated": True,
                "pin_unlocked": True,
                "subject_fingerprint": SUBJECT_FINGERPRINT,
                "attested_at": (NOW - timedelta(seconds=30)).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            },
        })
        self.assertEqual(set(result or {}), {"instance_id", "catalog_digest", "desktop_session"})

    def test_logout_is_forwarded_as_false_not_converted_to_unknown(self):
        logged_out = {
            "schema": "ordax.desktop-session/1",
            "accountAuthenticated": False,
            "pinUnlocked": True,
            "subjectFingerprint": None,
            "attestedAt": (NOW - timedelta(seconds=5)).isoformat().replace("+00:00", "Z"),
        }
        with tempfile.TemporaryDirectory() as raw:
            self.write_snapshot(Path(raw), snapshot(session=logged_out))
            result = read_desktop_health_metadata(raw, now=NOW)
        self.assertIsNotNone(result)
        self.assertEqual(result["desktop_session"]["account_authenticated"], False)
        self.assertEqual(result["desktop_session"]["pin_unlocked"], True)
        self.assertIsNone(result["desktop_session"]["subject_fingerprint"])

    def test_invalid_session_does_not_discard_a_valid_boot_instance(self):
        bad_session = {
            "schema": "ordax.desktop-session/1",
            "accountAuthenticated": "true",
            "pinUnlocked": True,
            "subjectFingerprint": SUBJECT_FINGERPRINT,
            "attestedAt": NOW.isoformat(),
        }
        with tempfile.TemporaryDirectory() as raw:
            self.write_snapshot(Path(raw), snapshot(session=bad_session))
            result = read_desktop_health_metadata(raw, now=NOW)
        self.assertEqual(result, {
            "instance_id": INSTANCE_ID,
            "catalog_digest": CATALOG_DIGEST,
            "desktop_session": None,
        })

    def test_invalid_instance_pair_does_not_discard_a_valid_session(self):
        bad_instance = {
            "instanceId": INSTANCE_ID,
            "catalogDigest": "A" * 64,
            "createdAt": NOW.isoformat(),
        }
        with tempfile.TemporaryDirectory() as raw:
            self.write_snapshot(Path(raw), snapshot(instance=bad_instance))
            result = read_desktop_health_metadata(raw, now=NOW)
        self.assertEqual(result["instance_id"], None)
        self.assertEqual(result["catalog_digest"], None)
        self.assertTrue(result["desktop_session"]["account_authenticated"])

    def test_stale_health_snapshot_is_not_forwarded(self):
        old = snapshot(updated_at=NOW - timedelta(minutes=4))
        with tempfile.TemporaryDirectory() as raw:
            self.write_snapshot(Path(raw), old)
            self.assertIsNone(read_desktop_health_metadata(raw, now=NOW))

    def test_stale_or_far_future_session_becomes_null_without_losing_instance(self):
        stale_session = snapshot()["session"]
        stale_session["attestedAt"] = (NOW - timedelta(minutes=11)).isoformat()
        with tempfile.TemporaryDirectory() as raw:
            self.write_snapshot(Path(raw), snapshot(session=stale_session))
            result = read_desktop_health_metadata(raw, now=NOW)
        self.assertEqual(result["instance_id"], INSTANCE_ID)
        self.assertIsNone(result["desktop_session"])

        future_session = snapshot()["session"]
        future_session["attestedAt"] = (NOW + timedelta(minutes=6)).isoformat()
        with tempfile.TemporaryDirectory() as raw:
            self.write_snapshot(Path(raw), snapshot(session=future_session))
            result = read_desktop_health_metadata(raw, now=NOW)
        self.assertIsNone(result["desktop_session"])
        self.assertEqual(result["instance_id"], INSTANCE_ID)

    def test_wrong_root_schema_or_missing_updated_at_fails_closed(self):
        for mutate in (
            lambda value: value.update(schema="ordax.desktop-health/2"),
            lambda value: value.pop("updatedAt"),
        ):
            with self.subTest(mutate=mutate), tempfile.TemporaryDirectory() as raw:
                value = snapshot()
                mutate(value)
                self.write_snapshot(Path(raw), value)
                self.assertIsNone(read_desktop_health_metadata(raw, now=NOW))

    def test_duplicate_json_keys_and_oversized_files_fail_closed(self):
        with tempfile.TemporaryDirectory() as raw:
            path = self.write_snapshot(Path(raw), snapshot())
            content = path.read_text(encoding="utf-8")
            path.write_text(content.replace('"schema": "ordax.desktop-health/1",',
                                            '"schema": "ordax.desktop-health/1", "schema": "forged",', 1),
                            encoding="utf-8")
            self.assertIsNone(read_desktop_health_metadata(raw, now=NOW))
            path.write_bytes(b" " * (64 * 1024 + 1))
            self.assertIsNone(read_desktop_health_metadata(raw, now=NOW))

    def test_missing_appdata_file_and_symlink_fail_closed(self):
        with patch.dict(os.environ, {"APPDATA": ""}):
            self.assertIsNone(read_desktop_health_metadata(now=NOW))
        with tempfile.TemporaryDirectory() as raw:
            self.assertIsNone(read_desktop_health_metadata(raw, now=NOW))
            directory = Path(raw) / "OrdaX OS Desktop Dev"
            directory.mkdir()
            target = Path(raw) / "health-target.json"
            target.write_text(json.dumps(snapshot()), encoding="utf-8")
            link = directory / "desktop-health.json"
            try:
                link.symlink_to(target)
            except (OSError, NotImplementedError):
                self.skipTest("symbolic links are unavailable in this Windows test environment")
            self.assertIsNone(read_desktop_health_metadata(raw, now=NOW))

    def test_canonical_payload_rejects_half_pairs_and_unknown_fields(self):
        good = {
            "instance_id": INSTANCE_ID,
            "catalog_digest": CATALOG_DIGEST,
            "desktop_session": None,
        }
        self.assertEqual(canonical_desktop_heartbeat_metadata(good, now=NOW), good)
        self.assertIsNone(canonical_desktop_heartbeat_metadata({
            "instance_id": INSTANCE_ID, "catalog_digest": None, "desktop_session": None,
        }, now=NOW))
        self.assertIsNone(canonical_desktop_heartbeat_metadata({
            **good, "email": "owner@example.invalid",
        }, now=NOW))


if __name__ == "__main__":
    unittest.main()
