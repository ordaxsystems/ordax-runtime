from __future__ import annotations

import base64
import hashlib
import json
import os
import tempfile
import threading
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from ordax_dev_agent import __version__ as DEVICE_AGENT_VERSION
from ordax_dev_agent.actions import ActionRegistry
from ordax_dev_agent.config import AgentConfig
from ordax_dev_agent.models import ActionResult
from ordax_dev_agent.product_device_control_plane import ProductDeviceControlPlane
from ordax_dev_agent.product_remote import PRODUCT_REMOTE_CAPABILITY
from ordax_dev_agent.remote_protocol import DeviceAuthorizationError, TransientDeliveryError

DEVICE_ID = "22222222-2222-4222-8222-222222222222"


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


class Central:
    def __init__(self): self.ticks = 0
    def schedule_tick(self): self.ticks += 1


class ProductDeviceControlPlaneTests(unittest.TestCase):
    def test_close_releases_both_owned_clients_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            token(root)
            plane = ProductDeviceControlPlane(config(root))
            session_http = plane.product_central_session._http
            self.assertFalse(plane.http.is_closed)
            self.assertFalse(session_http.is_closed)
            plane.close()
            self.assertTrue(plane.http.is_closed)
            self.assertTrue(session_http.is_closed)
            plane.close()

    def test_rejected_session_configuration_closes_created_transport(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            token(root)
            with (
                patch("ordax_dev_agent.product_device_control_plane.httpx.Client") as http_factory,
                patch("ordax_dev_agent.product_device_control_plane.ProductCentralSessionClient",
                      side_effect=ValueError("invalid Product origin")),
            ):
                with self.assertRaisesRegex(ValueError, "invalid Product origin"):
                    ProductDeviceControlPlane(config(root))
                http_factory.return_value.close.assert_called_once_with()

    def test_remote_terminal_and_process_actions_require_canonical_project_attestation(self):
        project_id = "33333333-3333-4333-8333-333333333333"
        space_id = "44444444-4444-4444-8444-444444444444"
        repo = "ordaxsystems/demo-project"
        plane = ProductDeviceControlPlane.__new__(ProductDeviceControlPlane)
        plane._project_binding_provider = lambda: {
            "schema": "ordax.desktop-project-links/1",
            "host": "ordax-desktop",
            "persistence": "device",
            "links": [{
                "localProjectId": "project-7",
                "localProjectPath": "/Documentos/demo-project",
                "cloudProjectId": project_id,
                "spaceId": space_id,
            }],
        }
        local = SimpleNamespace(slug="project-7", root=Path("C:/verified/project-7"))
        actions = (
            "terminal.exec", "process.start", "process.status",
            "process.list", "process.logs", "process.write_stdin", "process.stop",
        )
        with patch(
            "ordax_dev_agent.product_device_control_plane.resolve_desktop_project_workspace",
            return_value=local,
        ) as resolve:
            for action in actions:
                with self.subTest(action=action):
                    bound, project = plane._bind_project_scope(
                        {"capability": action, "project_id": project_id},
                        {
                            "project": "untrusted-model-slug",
                            "argv": ["python", "--version"],
                            "_ordax_project_scope": {
                                "project_id": project_id,
                                "repository_full_name": repo,
                            },
                        },
                    )
                    self.assertEqual(bound["project"], "project-7")
                    self.assertEqual(bound["argv"], ["python", "--version"])
                    self.assertNotIn("_ordax_project_scope", bound)
                    self.assertIs(project, local)
            self.assertEqual(resolve.call_count, len(actions))
            resolve.assert_called_with(
                plane._project_binding_provider()["links"][0], repo,
            )

        for action in actions:
            with self.subTest(action=action):
                with self.assertRaisesRegex(RuntimeError, "attestation is missing"):
                    plane._bind_project_scope(
                        {"capability": action, "project_id": project_id},
                        {"project": "untrusted"},
                    )
                with self.assertRaisesRegex(RuntimeError, "scope is invalid"):
                    plane._bind_project_scope(
                        {"capability": action, "project_id": project_id},
                        {"_ordax_project_scope": {
                            "project_id": "44444444-4444-4444-8444-444444444444",
                            "repository_full_name": repo,
                        }},
                    )

        with self.assertRaisesRegex(RuntimeError, "unexpected"):
            plane._bind_project_scope(
                {"capability": "computer.click", "project_id": None},
                {"x": 1, "y": 2, "_ordax_project_scope": {
                    "project_id": project_id, "repository_full_name": repo,
                }},
            )

    def test_verified_project_execution_scope_is_thread_local_and_not_persisted(self):
        registry = ActionRegistry.__new__(ActionRegistry)
        registry._project_execution_local = threading.local()
        registry.projects = {}
        registry.config = SimpleNamespace(default_project=None)
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            with registry.verified_project_execution_scope("project-7", root):
                project = registry._project({"project": "project-7"})
                self.assertEqual(project.slug, "project-7")
                self.assertEqual(project.root, root.resolve())
                self.assertEqual(registry.projects, {})
                with self.assertRaisesRegex(ValueError, "does not match"):
                    registry._project({"project": "project-8"})
            with self.assertRaisesRegex(ValueError, "project not registered"):
                registry._project({"project": "project-7"})

    def plane(self, root: Path, handler, **kwargs):
        token(root)
        plane = ProductDeviceControlPlane(config(root), **kwargs)
        plane.http.close()
        plane.http = httpx.Client(
            transport=httpx.MockTransport(handler),
            base_url="https://product.example",
            headers={
                "X-Ordax-Device-Id": DEVICE_ID,
                "X-Ordax-Device-Token": "a" * 64,
            },
        )
        plane.product_central_session = Central()
        return plane

    def test_native_os_compatibility_manifest_does_not_authorize_execution(self):
        manifest = json.loads(
            (Path(__file__).resolve().parents[1]
             / "docs/contracts/ordax-os-runtime-compatibility.json").read_text(
                 encoding="utf-8"
             )
        )
        native = manifest["ordax_os"]
        self.assertTrue(native["native_device_credential_provider_supported"])
        self.assertEqual(
            native["native_device_credential_provider_owner"],
            "ProductDeviceIdentityStore.read_enrolled_credential",
        )
        self.assertTrue(native["native_provider_exact_device_id_required"])
        self.assertFalse(native["native_provider_duplicate_token_file_allowed"])
        self.assertFalse(native["native_provider_denial_file_fallback_allowed"])
        self.assertFalse(manifest["activation"]["runtime_dispatch_enabled"])
        self.assertEqual(native["native_runtime_kind"], "ordax-os")
        self.assertTrue(native["native_runtime_kind_requires_credential_provider"])
        self.assertTrue(native["native_heartbeat_uses_product_transport"])
        self.assertTrue(native["native_heartbeat_writes_no_action_grants"])
        self.assertTrue(native["single_presence_owner_required"])

    def test_native_identity_provider_uses_only_existing_device_credential(self):
        # The Native Host supplies the same private store as its discovery
        # worker; no second device token file or login is created.
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            called = []
            def provider():
                called.append(True)
                return {"device_id": DEVICE_ID, "device_token": "b" * 64}
            plane = ProductDeviceControlPlane(
                config(root), device_credential_provider=provider,
            )
            self.assertEqual(called, [True])
            self.assertEqual(plane.device_token, "b" * 64)
            self.assertEqual(plane.runtime_kind, "ordax-os")
            self.assertFalse(
                (root / "state" / "device-token.cloudflare-v3.txt").exists()
            )
            self.assertEqual(
                plane.http.headers["X-Ordax-Device-Id"], DEVICE_ID,
            )
            self.assertEqual(
                plane.http.headers["X-Ordax-Device-Token"], "b" * 64,
            )
            self.assertEqual(
                plane.product_central_session._credential_provider(), "b" * 64,
            )
            plane.product_central_session.close()
            plane.http.close()

    def test_native_provider_denial_never_falls_back_to_windows_token(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            token(root)
            for value in (
                None,
                {},
                {"device_id": str(uuid.uuid4()), "device_token": "b" * 64},
                {"device_id": DEVICE_ID, "device_token": ""},
                {"device_id": DEVICE_ID, "device_token": 12},
                {"device_id": DEVICE_ID, "device_token": "b" * 64, "extra": True},
                {"device_id": DEVICE_ID, "device_token": "X" * 64},
                {"device_id": DEVICE_ID, "device_token": "z" * 64},
            ):
                with self.subTest(value=value):
                    with self.assertRaises(RuntimeError):
                        ProductDeviceControlPlane(
                            config(root), device_credential_provider=lambda: value,
                        )
            with self.assertRaises(TypeError):
                ProductDeviceControlPlane(
                    config(root), device_credential_provider="not a callback",
                )

    def test_native_heartbeat_declares_actual_os_kind_without_extra_identity(self):
        seen = []
        def handler(request):
            seen.append((request.url.path, json.loads(request.content)))
            return httpx.Response(200, json={"ok": True, "recorded": True})
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            plane = ProductDeviceControlPlane(
                config(root),
                device_credential_provider=lambda: {
                    "device_id": DEVICE_ID, "device_token": "b" * 64,
                },
            )
            plane.http.close()
            plane.http = httpx.Client(
                transport=httpx.MockTransport(handler),
                base_url="https://product.example",
                headers={
                    "X-Ordax-Device-Id": DEVICE_ID,
                    "X-Ordax-Device-Token": "b" * 64,
                },
            )
            plane.product_central_session = Central()
            plane.heartbeat(["agent.status"], agent_version="0.4.7")
            self.assertEqual(seen[0][0], "/v3/device/transport/heartbeat")
            self.assertEqual(seen[0][1]["runtime_kind"], "ordax-os")
            self.assertEqual(seen[0][1]["capabilities_digest"],
                             hashlib.sha256(b'["agent.status"]').hexdigest())
            self.assertEqual(seen[0][1]["capabilities"], ["agent.status"])
            self.assertEqual(plane._runtime_provenance()["runtime_kind"], "ordax-os")
            self.assertFalse(
                (root / "state" / "device-token.cloudflare-v3.txt").exists()
            )
            plane.http.close()

    def test_device_transport_rejects_oversized_stream_before_reading_all_chunks(self):
        received_chunks = []

        class OversizedStream(httpx.SyncByteStream):
            def __iter__(self):
                for index in range(6):
                    received_chunks.append(index)
                    yield b"x" * (1024 * 1024)

        def handler(_request):
            return httpx.Response(
                200, stream=OversizedStream(),
                headers={"content-type": "application/json"},
            )

        with tempfile.TemporaryDirectory() as raw:
            plane = self.plane(Path(raw), handler)
            try:
                with self.assertRaisesRegex(RuntimeError, "response exceeds limit"):
                    plane._post("claim", {"lease_seconds": 120})
            finally:
                plane.http.close()
        self.assertEqual(received_chunks, list(range(5)),
                         "the sixth remote chunk must never be consumed")

    def test_device_transport_rejects_ambiguous_or_nonfinite_json(self):
        malformed_responses = (
            b'{"ok":true,"ok":false}',
            b'{"ok":true,"size":NaN}',
            b'{"ok":true,"size":Infinity}',
            b'{"ok":true,"size":1e9999}',
        )
        for raw_response in malformed_responses:
            with self.subTest(raw_response=raw_response), tempfile.TemporaryDirectory() as raw:
                plane = self.plane(
                    Path(raw),
                    lambda _request: httpx.Response(
                        200, content=raw_response,
                        headers={"content-type": "application/json"},
                    ),
                )
                try:
                    with self.assertRaisesRegex(RuntimeError, "returned invalid JSON"):
                        plane._post("claim", {"lease_seconds": 120})
                finally:
                    plane.http.close()

    def test_device_transport_retains_auth_and_retryable_status_precedence(self):
        class UnreadableStream(httpx.SyncByteStream):
            def __iter__(self):
                raise AssertionError("auth/retry response body must not be read")
                yield b"never"

        for status, expected_error in (
            (401, DeviceAuthorizationError),
            (403, DeviceAuthorizationError),
            (503, TransientDeliveryError),
        ):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as raw:
                plane = self.plane(
                    Path(raw),
                    lambda _request: httpx.Response(
                        status, stream=UnreadableStream(),
                    ),
                )
                try:
                    with self.assertRaises(expected_error):
                        plane._post("claim", {})
                finally:
                    plane.http.close()

    def test_untrusted_device_error_code_never_leaks_to_diagnostics(self):
        for untrusted in (
            "secret-token\ninjected-log",
            {"secret": "secret-token"},
            "a" * 300,
            [],
        ):
            for status in (200, 422):
                with self.subTest(untrusted=untrusted, status=status), tempfile.TemporaryDirectory() as raw:
                    plane = self.plane(
                        Path(raw),
                        lambda _request: httpx.Response(
                            status, json={"ok": False, "error": untrusted},
                        ),
                    )
                    try:
                        with self.assertRaises(RuntimeError) as caught:
                            plane._post("claim", {})
                        message = str(caught.exception)
                        self.assertIn("request_rejected", message)
                        self.assertNotIn("secret-token", message)
                        self.assertNotIn("injected-log", message)
                        self.assertNotIn("\n", message)
                        self.assertLess(len(message), 200)
                    finally:
                        plane.http.close()

    def test_device_known_error_code_remains_supported(self):
        code = "project_device_binding_confirmation_invalid"
        with tempfile.TemporaryDirectory() as raw:
            plane = self.plane(
                Path(raw),
                lambda _request: httpx.Response(
                    409, json={"ok": False, "error": code},
                ),
            )
            try:
                result = plane._post(
                    "project-binding-confirm", {},
                    accepted_errors=frozenset({code}),
                )
                self.assertEqual(result["error"], code)
            finally:
                plane.http.close()

    def test_device_transport_exception_omits_remote_error_detail(self):
        with tempfile.TemporaryDirectory() as raw:
            def handler(request):
                raise httpx.ReadError("secret-device-token\nprivate-host", request=request)
            plane = self.plane(Path(raw), handler)
            try:
                with self.assertRaises(TransientDeliveryError) as caught:
                    plane._post("claim", {})
                message = str(caught.exception)
                self.assertIn("ReadError", message)
                self.assertNotIn("secret-device-token", message)
                self.assertNotIn("private-host", message)
            finally:
                plane.http.close()


    def test_heartbeat_publishes_explicit_local_worker_capacity(self):
        seen = []
        def handler(request):
            seen.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True, "recorded": True})
        with tempfile.TemporaryDirectory() as raw:
            plane = self.plane(Path(raw), handler)
            plane.heartbeat(
                ["agent.status"], agent_version="1.2.3",
                metadata={"max_concurrent_jobs": 12},
            )
            self.assertEqual(seen[-1]["max_concurrent_jobs"], 12)
            with self.assertRaises(ValueError):
                plane.heartbeat(["agent.status"], agent_version="1.2.3",
                                metadata={"max_concurrent_jobs": True})
            plane.http.close()

    def test_heartbeat_forwards_fresh_desktop_instance_and_session_metadata(self):
        seen = []

        def handler(request):
            seen.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True, "recorded": True})

        attested_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        desktop_metadata = {
            "instance_id": "123e4567-e89b-42d3-a456-426614174000",
            "catalog_digest": "a" * 64,
            "desktop_session": {
                "account_authenticated": False,
                "pin_unlocked": True,
                "subject_fingerprint": None,
                "attested_at": attested_at,
            },
        }
        with tempfile.TemporaryDirectory() as raw:
            plane = self.plane(
                Path(raw), handler,
                desktop_health_provider=lambda: desktop_metadata,
            )
            try:
                plane.heartbeat(["agent.status"], agent_version="1.2.3")
                self.assertEqual(seen[-1]["instance_id"], desktop_metadata["instance_id"])
                self.assertEqual(seen[-1]["catalog_digest"], desktop_metadata["catalog_digest"])
                self.assertEqual(seen[-1]["desktop_session"], desktop_metadata["desktop_session"])
                self.assertEqual(seen[-1]["status"], "online")
                self.assertEqual(plane.product_central_session.ticks, 1)
            finally:
                plane.http.close()

    def test_desktop_health_failure_or_invalid_metadata_never_breaks_heartbeat(self):
        seen = []

        def handler(request):
            seen.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True, "recorded": True})

        def broken_provider():
            raise OSError("private Desktop health path must not leak")

        invalid_metadata = {
            "instance_id": "not-a-uuid",
            "catalog_digest": "A" * 64,
            "desktop_session": {
                "account_authenticated": "true",
                "pin_unlocked": True,
                "subject_fingerprint": "email@example.invalid",
                "attested_at": "not-a-date",
            },
        }
        with tempfile.TemporaryDirectory() as raw:
            plane = self.plane(Path(raw), handler, desktop_health_provider=broken_provider)
            try:
                plane.heartbeat(["agent.status"], agent_version="1.2.3")
                self.assertTrue(plane.is_paired)
                self.assertNotIn("instance_id", seen[-1])
                self.assertNotIn("catalog_digest", seen[-1])
                self.assertNotIn("desktop_session", seen[-1])
            finally:
                plane.http.close()

        with tempfile.TemporaryDirectory() as raw:
            plane = self.plane(
                Path(raw), handler,
                desktop_health_provider=lambda: invalid_metadata,
            )
            try:
                plane.heartbeat(["agent.status"], agent_version="1.2.3")
                self.assertTrue(plane.is_paired)
                self.assertNotIn("instance_id", seen[-1])
                self.assertNotIn("desktop_session", seen[-1])
            finally:
                plane.http.close()

    def test_desktop_health_provider_must_be_callable(self):
        with tempfile.TemporaryDirectory() as raw:
            with self.assertRaisesRegex(TypeError, "Desktop health provider"):
                ProductDeviceControlPlane(
                    config(Path(raw)), desktop_health_provider="not-a-callback",
                )

    def test_heartbeat_uses_product_transport_only(self):
        seen = []
        def handler(request):
            seen.append((request.url.path, json.loads(request.content)))
            return httpx.Response(200, json={"ok": True, "recorded": True})
        with tempfile.TemporaryDirectory() as raw:
            plane = self.plane(Path(raw), handler)
            self.assertFalse(plane.is_paired)
            self.assertFalse(plane.pair_if_needed(["agent.status"], agent_version="1.2.3"))
            self.assertFalse(plane.is_paired)
            plane.heartbeat(["agent.status"], agent_version="1.2.3")
            self.assertTrue(plane.is_paired)
            self.assertEqual(seen[0][0], "/v3/device/transport/heartbeat")
            expected = hashlib.sha256(b'["agent.status"]').hexdigest()
            self.assertEqual(seen[0][1]["capabilities_digest"], expected)
            self.assertEqual(seen[0][1]["capabilities"], ["agent.status"])
            self.assertNotIn("runtime_kind", seen[0][1])
            self.assertEqual(plane.runtime_kind, "desktop-agent")
            self.assertEqual(plane.product_central_session.ticks, 1)
            self.assertNotIn("legacy-control.invalid", str(seen))
            plane.http.close()

    def test_offline_heartbeat_clears_remote_pairing_proof(self):
        with tempfile.TemporaryDirectory() as raw:
            plane = self.plane(Path(raw),
                               lambda _: httpx.Response(200, json={"ok": True}))
            plane.heartbeat(["agent.status"], agent_version="1")
            self.assertTrue(plane.is_paired)
            plane.heartbeat(["agent.status"], agent_version="1", status="offline")
            self.assertFalse(plane.is_paired)
            plane.http.close()

    def test_heartbeat_digest_is_order_independent_and_cached(self):
        seen = []
        def handler(request):
            seen.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True, "recorded": True})
        with tempfile.TemporaryDirectory() as raw:
            plane = self.plane(Path(raw), handler)
            plane.heartbeat(["b", "a", "a"], agent_version="1")
            first = seen[-1]["capabilities_digest"]
            self.assertEqual(seen[-1]["capabilities"], ["a", "b"])
            plane.heartbeat(["a", "b"], agent_version="1")
            self.assertNotIn("capabilities", seen[-1],
                             "unchanged Runtime registry must not resend the manifest")
            self.assertEqual(seen[-1]["capabilities_digest"], first)
            self.assertEqual(first, hashlib.sha256(b'["a","b"]').hexdigest())
            self.assertEqual(plane._heartbeat_capabilities, ("a", "b"))
            plane.heartbeat(["a", "b", "c"], agent_version="1")
            self.assertEqual(seen[-1]["capabilities"], ["a", "b", "c"])
            plane.heartbeat(["a", "b", "c"], agent_version="1", status="offline")
            self.assertNotIn("capabilities", seen[-1])
            plane.heartbeat(["a", "b", "c"], agent_version="1", status="online")
            self.assertEqual(seen[-1]["capabilities"], ["a", "b", "c"],
                             "a new online epoch republishes the existing registry")
            plane.http.close()

    def test_claim_is_independent_from_pending_report_recovery(self):
        seen = []

        def handler(request):
            seen.append(request.url.path)
            return httpx.Response(200, json={"ok": True, "job": None})

        with tempfile.TemporaryDirectory() as raw_dir:
            plane = self.plane(Path(raw_dir), handler)
            with patch.object(
                plane,
                "recover_pending_reports",
                side_effect=RuntimeError("test-only stale terminal report"),
            ) as recovery:
                self.assertIsNone(plane.claim_next_job())
            recovery.assert_not_called()
            self.assertEqual(seen, ["/v3/device/transport/claim"])
            plane.http.close()

    def test_claim_starts_same_fenced_job_context_with_runtime_provenance(self):
        payload = {"request_id": "r", "action": "agent.status"}
        raw = json.dumps(payload, separators=(",", ":")).encode()
        job = {
            "job_id": "33333333-3333-4333-8333-333333333333",
            "device_id": DEVICE_ID,
            "project_id": None,
            "capability": PRODUCT_REMOTE_CAPABILITY,
            "payload_canonical_b64": base64.b64encode(raw).decode(),
            "payload_sha256": hashlib.sha256(raw).hexdigest(),
            "effect_id": "44444444-4444-4444-8444-444444444444",
            "attempt_id": "55555555-5555-4555-8555-555555555555",
            "lease_id": "66666666-6666-4666-8666-666666666666",
            "execution_epoch": 1,
        }
        seen = []
        def handler(request):
            body = json.loads(request.content)
            seen.append((request.url.path, body))
            if request.url.path.endswith("/claim"):
                job["agent_instance_id"] = body["agent_instance_id"]
                job["boot_id"] = body["boot_id"]
                return httpx.Response(200, json={"ok": True, "job": job})
            return httpx.Response(200, json={"ok": True})
        with tempfile.TemporaryDirectory() as raw_dir:
            plane = self.plane(Path(raw_dir), handler)
            claimed = plane.claim_next_job()
            self.assertIsNotNone(claimed)
            self.assertEqual([item[0] for item in seen], [
                "/v3/device/transport/claim", "/v3/device/transport/start",
            ])
            for _path, body in seen:
                self.assertEqual(body["agent_instance_id"], plane.agent_instance_id)
                self.assertEqual(body["boot_id"], plane.boot_id)
                self.assertEqual(body["runtime_kind"], "desktop-agent")
                self.assertEqual(body["agent_version"], DEVICE_AGENT_VERSION)
            plane.http.close()

    def test_complete_persists_canonical_b64_report_and_runtime_provenance(self):
        seen = []
        def handler(request):
            seen.append((request.url.path, json.loads(request.content)))
            return httpx.Response(200, json={"ok": True})
        with tempfile.TemporaryDirectory() as raw_dir:
            plane = self.plane(Path(raw_dir), handler)
            from ordax_dev_agent.models import AgentJob
            job = AgentJob(
                id="33333333-3333-4333-8333-333333333333",
                action=PRODUCT_REMOTE_CAPABILITY, payload={},
                lease_token="66666666-6666-4666-8666-666666666666",
                effect_id="44444444-4444-4444-8444-444444444444",
                attempt_id="55555555-5555-4555-8555-555555555555",
                execution_epoch=1, agent_instance_id=plane.agent_instance_id,
                boot_id=plane.boot_id,
            )
            plane._jobs[job.id] = job
            plane.complete(job, ActionResult(True, "ok", {"value": 1}))
            self.assertEqual(seen[-1][0], "/v3/device/transport/report")
            report = seen[-1][1]
            decoded = json.loads(base64.b64decode(report["result_canonical_b64"]))
            self.assertEqual(decoded, {"data": {"value": 1}, "ok": True, "summary": "ok"})
            self.assertNotIn("result", report)
            self.assertEqual(report["runtime_kind"], "desktop-agent")
            self.assertEqual(report["agent_version"], DEVICE_AGENT_VERSION)
            plane.http.close()

    def test_large_completed_action_reports_bounded_failure_and_no_duplicate_effect(self):
        seen = []
        def handler(request):
            seen.append((request.url.path, json.loads(request.content)))
            return httpx.Response(200, json={"ok": True})
        with tempfile.TemporaryDirectory() as raw_dir:
            plane = self.plane(Path(raw_dir), handler)
            from ordax_dev_agent.models import AgentJob
            job = AgentJob(
                id="33333333-3333-4333-8333-333333333333",
                action=PRODUCT_REMOTE_CAPABILITY, payload={},
                lease_token="66666666-6666-4666-8666-666666666666",
                effect_id="44444444-4444-4444-8444-444444444444",
                attempt_id="55555555-5555-4555-8555-555555555555",
                execution_epoch=1, agent_instance_id=plane.agent_instance_id,
                boot_id=plane.boot_id,
            )
            plane._jobs[job.id] = job
            plane.complete(job, ActionResult(True, "effect may exist", {
                "output": "SECRET_" + "x" * 300_000,
            }))
            self.assertEqual(len(seen), 1)
            self.assertEqual(seen[0][0], "/v3/device/transport/report")
            report = seen[0][1]
            self.assertEqual(report["status"], "failed")
            self.assertEqual(report["error_code"], "device_agent_action_failed")
            raw = base64.b64decode(report["result_canonical_b64"], validate=True)
            self.assertLess(len(raw), 1024)
            self.assertNotIn(b"SECRET_", raw)
            self.assertEqual(report["result_sha256"], hashlib.sha256(raw).hexdigest())
            body = json.loads(raw)
            self.assertFalse(body["ok"])
            self.assertEqual(body["data"]["reason"], "result_too_large")
            self.assertEqual(plane._terminal_outbox.pending(), [])
            self.assertNotIn(job.id, plane._jobs)
            plane.http.close()

    def test_recovery_replays_persisted_execution_version_not_current_process_version(self):
        seen = []
        def handler(request):
            seen.append((request.url.path, json.loads(request.content)))
            return httpx.Response(200, json={"ok": True})
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            plane = self.plane(root, handler)
            report = {
                "job_id": "33333333-3333-4333-8333-333333333333",
                "effect_id": "44444444-4444-4444-8444-444444444444",
                "attempt_id": "55555555-5555-4555-8555-555555555555",
                "lease_id": "66666666-6666-4666-8666-666666666666",
                "execution_epoch": 1,
                "agent_instance_id": "77777777-7777-4777-8777-777777777777",
                "boot_id": "88888888-8888-4888-8888-888888888888",
                "runtime_kind": "desktop-agent",
                "agent_version": "0.3.0-old",
                "report_id": "99999999-9999-4999-8999-999999999999",
                "status": "succeeded",
                "result": {"ok": True, "summary": "done", "data": {}},
                "error_code": None,
            }
            healthy = plane._terminal_outbox.persist(report)
            corrupt = healthy.with_name("11111111-1111-4111-8111-111111111111.json")
            corrupt.write_text("invalid receipt", encoding="utf-8")
            plane.http.close()
            plane = self.plane(root, handler)
            plane.agent_version = "0.4.0-new"
            from ordax_dev_agent.terminal_outbox import TerminalReportRecoveryError
            with self.assertRaises(TerminalReportRecoveryError) as failure:
                plane.recover_pending_reports()
            self.assertEqual(failure.exception.recovered, 1)
            self.assertEqual(failure.exception.failed, 1)
            self.assertFalse(healthy.exists())
            self.assertTrue(corrupt.exists())
            self.assertEqual(len(seen), 1)
            self.assertEqual(seen[-1][0], "/v3/device/transport/recover-report")
            self.assertEqual(seen[-1][1]["agent_version"], "0.3.0-old")
            self.assertEqual(seen[-1][1]["runtime_kind"], "desktop-agent")
            plane.http.close()

    def test_auth_failure_requires_device_recovery(self):
        def handler(_request):
            return httpx.Response(401, json={"ok": False, "error": "invalid_device_token"})
        with tempfile.TemporaryDirectory() as raw_dir:
            plane = self.plane(Path(raw_dir), handler)
            self.assertFalse(plane.is_paired)
            with self.assertRaises(DeviceAuthorizationError):
                plane.heartbeat(["agent.status"], agent_version="1")
            self.assertFalse(plane.is_paired)
            plane.http.close()

    def test_upload_artifact_registers_local_artifact_without_network(self):
        seen = []

        def handler(request):
            seen.append(request.url.path)
            return httpx.Response(200, json={"ok": True})

        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            source = root / "blender-startup.log"
            # Binary write: text mode would translate "\n" to "\r\n" on
            # Windows and change both the size and the hash under test.
            source.write_bytes(b"companion ready\n")
            plane = self.plane(root, handler)
            from ordax_dev_agent.models import AgentJob

            job = AgentJob(id="job-1", action="blender.live_start")
            result = plane.upload_artifact(job, source, kind="unity-log")
            self.assertEqual(result["delivery"], "local-only")
            self.assertEqual(result["kind"], "unity-log")
            self.assertEqual(result["size_bytes"], source.stat().st_size)
            self.assertEqual(
                result["sha256"],
                hashlib.sha256(b"companion ready\n").hexdigest(),
            )
            self.assertEqual(result["job_id"], "job-1")
            self.assertEqual(result["action"], "blender.live_start")
            self.assertEqual(
                Path(result["path"]).parent,
                (root / "state" / "artifacts" / "_device_blender").resolve(),
            )
            self.assertTrue(Path(result["path"]).is_file())
            self.assertEqual(seen, [])
            plane.http.close()

    def test_upload_artifact_keeps_files_already_under_managed_root(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            managed = root / "state" / "artifacts" / "_device_blender"
            managed.mkdir(parents=True)
            source = managed / "render.png"
            source.write_bytes(b"\x89PNG\r\n\x1a\n")
            plane = self.plane(root, lambda _: httpx.Response(200, json={"ok": True}))
            from ordax_dev_agent.models import AgentJob

            job = AgentJob(id="job-2", action="blender.live_start")
            result = plane.upload_artifact(job, source, kind="image")
            self.assertEqual(Path(result["path"]), source.resolve())
            self.assertEqual(result["delivery"], "local-only")
            self.assertEqual(
                result["sha256"],
                hashlib.sha256(b"\x89PNG\r\n\x1a\n").hexdigest(),
            )
            self.assertEqual(sorted(p.name for p in managed.iterdir()), ["render.png"])
            plane.http.close()

    def test_upload_artifact_rejects_unsafe_inputs(self):
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            plane = self.plane(root, lambda _: httpx.Response(200, json={"ok": True}))
            with self.assertRaises(ValueError):
                plane.upload_artifact(None, root / "missing.log", kind="log")
            target = root / "real.log"
            target.write_text("ok", encoding="utf-8")
            link = root / "link.log"
            try:
                link.symlink_to(target)
            except OSError:
                # Windows without Developer Mode / SeCreateSymbolicLinkPrivilege
                # cannot create symlinks at all; the rejection itself is
                # covered on platforms that can create them.
                link = None
            if link is not None:
                with self.assertRaises(ValueError):
                    plane.upload_artifact(None, link, kind="log")
            with self.assertRaises(ValueError):
                plane.upload_artifact(None, target, kind="log", metadata={"bad": object()})
            with self.assertRaises(ValueError):
                plane.upload_artifact(
                    None, target, kind="log",
                    metadata={f"key{i}": i for i in range(17)},
                )
            result = plane.upload_artifact(None, target, kind="weird kind!")
            self.assertEqual(result["kind"], "artifact")
            self.assertEqual(
                Path(result["path"]).parent,
                (root / "state" / "artifacts" / "device").resolve(),
            )
            plane.http.close()

    def test_artifact_upload_has_no_legacy_fallback_path(self):
        source = Path(__file__).resolve().parents[1] / "ordax_dev_agent" / "product_device_control_plane.py"
        text = source.read_text(encoding="utf-8")
        self.assertNotIn("Canonical Product artifact transport is not enabled", text)
        self.assertNotIn("refusing legacy D1 artifact fallback", text)
        self.assertNotIn("legacy D1 artifact", text)

    def test_runtime_transport_has_no_websocket_or_legacy_operator_dependency(self):
        source = Path(__file__).resolve().parents[1] / "ordax_dev_agent" / "product_device_control_plane.py"
        text = source.read_text(encoding="utf-8")
        self.assertNotIn("from websockets", text)
        self.assertNotIn("websockets.sync", text)
        self.assertNotIn("ORDAX_OPERATOR_TOKEN", text)
        self.assertNotIn("/v3/device/ws", text)


if __name__ == "__main__":
    unittest.main()
