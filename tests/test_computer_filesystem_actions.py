from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from ordax_dev_agent.actions import ActionRegistry
from ordax_dev_agent.config import AgentConfig
from ordax_dev_agent.computer_activity import bind_product_execution_provenance
from ordax_dev_agent.product_action_scope import (COMPUTER_DEVICE_ACTIONS, DEVICE_BLENDER_ACTIONS,
    REPOSITORY_CATALOG_DEVICE_ACTIONS)


class ComputerFilesystemActionsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.allowed = self.root / "allowed"
        self.allowed.mkdir()
        self.outside = self.root / "outside"
        self.outside.mkdir()
        self.state = self.root / "state"
        self.state.mkdir()
        (self.state / "agent-settings.json").write_text(
            json.dumps(
                {
                    "computer_access": {
                        "enabled": True,
                        "full_filesystem": False,
                        "allowed_roots": [str(self.allowed.resolve())],
                    }
                }
            ),
            encoding="utf-8",
        )
        self.registry = ActionRegistry(
            AgentConfig(
                agent_name="test",
                poll_seconds=0.25,
                state_dir=self.state,
                agent_repo_path=self.root / "agent",
                hordax_path=self.root / "hordax",
                bridge_path=self.root / "bridge",
                workspace_root=self.allowed,
                projects={},
                default_project="missing",
                device_id="device-filesystem-tests",
            )
        )
        self._activate_registry(self.registry)

    def _activate_registry(self, registry):
        original = registry.execute
        def execute(action, payload):
            with bind_product_execution_provenance(
                request_id="filesystem-test-"+action,
                subject_id="test-owner",
                device_id=registry.config.device_id,
                space_id=None,
                grant_id="full-computer-test-grant",
                action=action,
                actions=COMPUTER_DEVICE_ACTIONS | DEVICE_BLENDER_ACTIONS | REPOSITORY_CATALOG_DEVICE_ACTIONS,
            ):
                return original(action, payload)
        registry.execute = execute

    def test_policy_status_and_full_device_access(self):
        status = self.registry.execute("computer.access_status", {})
        self.assertTrue(status.ok)
        self.assertTrue(status.data["enabled"])
        self.assertTrue(status.data["full_access"])
        self.assertTrue(status.data["full_filesystem"])
        self.assertEqual([], status.data["allowed_roots"])
        self.assertEqual([], status.data["allowed_applications"])
        self.assertEqual("account_device_activation", status.data["authorization_source"])
        self.assertFalse(status.data["activation_required"])
        reported = status.data["runtime_capabilities"]
        self.assertEqual(reported["agent_version"], "1.31.0")
        expected_implemented = sorted(
            name for name in self.registry.names if name.startswith("computer.")
        )
        self.assertEqual(reported["implemented_actions"], expected_implemented)
        self.assertEqual(reported["implemented_action_count"], len(expected_implemented))
        self.assertEqual(set(reported["device_terminal_process_actions"]), {
            "computer.terminal_exec",
            "computer.process_start",
            "computer.process_status",
            "computer.process_list",
            "computer.process_logs",
            "computer.process_write_stdin",
            "computer.process_stop",
        })
        self.assertFalse(reported["remote_routing_evaluated"])
        self.assertEqual(reported["execution_mode_unclassified_actions"], [])
        self.assertEqual(
            reported["execution_modes"]["computer.terminal_exec"]["mode"],
            "headless",
        )
        self.assertEqual(
            reported["execution_modes"]["computer.type"],
            {
                "mode": "background",
                "target_scope": "verified_win32_edit",
                "fallback": "none",
            },
        )
        self.assertEqual(
            reported["execution_modes"]["computer.click"]["mode"],
            "foreground_only",
        )
        self.assertNotIn("requires_explicit_user_consent", reported["execution_modes"]["computer.click"])
        self.assertEqual(
            reported["execution_modes"]["computer.screenshot"],
            {"mode": "background", "input_scope": "observe_only"},
        )
        self.assertNotIn("terminal.exec", reported["implemented_actions"])
        self.assertNotIn("process.start", reported["implemented_actions"])
        self.assertEqual(
            reported["registered_computer_actions"],
            expected_implemented,
        )
        self.assertEqual(
            reported["registered_computer_action_count"],
            len(reported["registered_computer_actions"]),
        )
        self.assertIn("computer.screen_info", reported["registered_computer_actions"])
        self.assertNotIn("terminal.exec", reported["registered_computer_actions"])

        # No fake availability: the report reflects the live action registry.
        self.registry._actions.pop("computer.process_start")
        second = self.registry.execute("computer.access_status", {})
        self.assertNotIn(
            "computer.process_start",
            second.data["runtime_capabilities"]["implemented_actions"],
        )
        self.assertNotIn(
            "computer.process_start",
            second.data["runtime_capabilities"]["registered_computer_actions"],
        )
        self.assertNotIn(
            "computer.process_start",
            second.data["runtime_capabilities"]["execution_modes"],
        )

        outside = self.registry.execute(
            "computer.file_stat", {"path": str(self.outside)}
        )
        self.assertTrue(outside.ok, outside.summary)

    def test_registered_catalog_respects_native_graphics_and_host_allowlist(self):
        native = ActionRegistry(self.registry.config, computer_adapter={})
        reported = native.execute("computer.access_status", {}).data["runtime_capabilities"]
        self.assertNotIn("computer.click", reported["registered_computer_actions"])
        self.assertNotIn("computer.screen_info", reported["registered_computer_actions"])
        self.assertIn("computer.terminal_exec", reported["registered_computer_actions"])
        self.assertEqual(len(reported["registered_computer_actions"]), reported["registered_computer_action_count"])
        self.assertEqual(
            set(reported["execution_modes"]),
            set(reported["registered_computer_actions"]),
        )
        self.assertEqual(reported["execution_mode_unclassified_actions"], [])

        restricted = ActionRegistry(
            self.registry.config,
            computer_adapter={},
            allowed_action_names=frozenset({"computer.access_status", "computer.terminal_exec"}),
        )
        actual = restricted.execute("computer.access_status", {}).data["runtime_capabilities"]
        self.assertEqual(
            ["computer.access_status", "computer.terminal_exec"],
            actual["registered_computer_actions"],
        )
        self.assertEqual(2, actual["registered_computer_action_count"])
        self.assertEqual(actual["implemented_actions"], actual["registered_computer_actions"])
        self.assertEqual(2, actual["implemented_action_count"])
        self.assertEqual(
            ["computer.terminal_exec"],
            actual["device_terminal_process_actions"],
        )
        self.assertNotIn("computer.process_start", actual["implemented_actions"])
        self.assertEqual(
            actual["execution_modes"],
            {
                "computer.access_status": {"mode": "headless"},
                "computer.terminal_exec": {"mode": "headless"},
            },
        )
        self.assertEqual(actual["execution_mode_unclassified_actions"], [])

    def test_missing_allowed_paths_return_bounded_structured_errors(self):
        # A missing path must remain a normal negative result. No absolute
        # Windows path or raw FileNotFoundError escapes through remote MCP.
        missing = self.allowed / "file-that-never-existed.txt"
        for action in ("computer.file_stat", "computer.text_read", "computer.directory_list"):
            with self.subTest(action=action):
                result = self.registry.execute(action, {"path": str(missing)})
                self.assertFalse(result.ok)
                self.assertEqual(result.summary, "computer path not found")
                self.assertEqual(result.data.get("error_code"), "computer_path_not_found")
                self.assertNotIn(str(missing), result.summary)

    def test_read_write_patch_move_search_and_remove(self):
        file = self.allowed / "notes.txt"
        created = self.registry.execute(
            "computer.text_write",
            {"path": str(file), "content": "hello renderer\nsecond line\n", "create": True},
        )
        self.assertTrue(created.ok, created.summary)
        sha = created.data["sha256"]

        read = self.registry.execute(
            "computer.text_read",
            {"path": str(file), "start_line": 1, "end_line": 1},
        )
        self.assertTrue(read.ok)
        self.assertEqual("hello renderer\n", read.data["content"])
        self.assertEqual(sha, read.data["sha256"])

        patched = self.registry.execute(
            "computer.text_patch",
            {
                "path": str(file),
                "expected_sha256": sha,
                "replacements": [
                    {"old": "renderer", "new": "preview", "expected_count": 1}
                ],
            },
        )
        self.assertTrue(patched.ok, patched.summary)
        self.assertNotEqual(sha, patched.data["sha256"])

        search = self.registry.execute(
            "computer.search",
            {
                "root": str(self.allowed),
                "query": "preview",
                "mode": "content",
                "max_results": 20,
            },
        )
        self.assertTrue(search.ok)
        self.assertTrue(Path(search.data["results"][0]["path"]).samefile(file))

        moved = self.allowed / "archive" / "notes.txt"
        move = self.registry.execute(
            "computer.path_move",
            {"source": str(file), "destination": str(moved)},
        )
        self.assertTrue(move.ok, move.summary)
        self.assertTrue(moved.is_file())

        remove = self.registry.execute(
            "computer.path_remove", {"path": str(moved)}
        )
        self.assertTrue(remove.ok, remove.summary)
        self.assertFalse(moved.exists())

    def test_computer_search_filters_case_and_extension_without_new_engine(self):
        python_file = self.allowed / "notes.PY"
        python_file.write_text("Alpha value\\n", encoding="utf-8")
        text_file = self.allowed / "notes.txt"
        text_file.write_text("alpha value\\n", encoding="utf-8")

        filtered = self.registry.execute("computer.search", {
            "root": str(self.allowed),
            "query": "alpha",
            "mode": "content",
            "file_pattern": "*.py",
        })
        self.assertTrue(filtered.ok, filtered.summary)
        self.assertEqual([python_file.name], [Path(item["path"]).name for item in filtered.data["results"]])
        self.assertFalse(filtered.data["case_sensitive"])
        self.assertEqual(filtered.data["file_pattern"], "*.py")

        strict = self.registry.execute("computer.search", {
            "root": str(self.allowed),
            "query": "Alpha",
            "mode": "content",
            "file_pattern": "*.PY",
            "case_sensitive": True,
        })
        self.assertTrue(strict.ok, strict.summary)
        self.assertEqual(1, len(strict.data["results"]))
        strict_miss = self.registry.execute("computer.search", {
            "root": str(self.allowed),
            "query": "alpha",
            "mode": "content",
            "file_pattern": "*.PY",
            "case_sensitive": True,
        })
        self.assertTrue(strict_miss.ok, strict_miss.summary)
        self.assertEqual([], strict_miss.data["results"])

        for invalid in ({"case_sensitive": "false"}, {"file_pattern": ""}, {"file_pattern": 17}):
            with self.subTest(invalid=invalid):
                result = self.registry.execute("computer.search", {
                    "root": str(self.allowed), "query": "alpha", **invalid,
                })
                self.assertFalse(result.ok)

    def test_pdf_text_read_uses_same_local_access_and_line_contract(self):
        from tests.test_pdf_text import sample_pdf
        raw = sample_pdf(["First page", "Second page", "Third page"])
        path = self.allowed / "pages.pdf"
        path.write_bytes(raw)
        result = self.registry.execute("computer.text_read", {
            "path": str(path), "page_start": 2, "page_end": 2,
            "start_line": 1, "end_line": 2,
        })
        self.assertTrue(result.ok, result.summary)
        self.assertEqual("pdf", result.data["format"])
        self.assertEqual(3, result.data["page_count"])
        self.assertEqual(2, result.data["page_start"])
        self.assertEqual(2, result.data["page_end"])
        self.assertEqual("[Page 2]\nSecond page", result.data["content"])
        self.assertEqual(hashlib.sha256(raw).hexdigest(), result.data["sha256"])

        denied = self.registry.execute("computer.text_read", {
            "path": str(path), "sheet": "Sheet1",
        })
        self.assertFalse(denied.ok)
        self.assertIn("Excel", denied.summary)

        bad = self.allowed / "bad.pdf"
        bad.write_bytes(b"%PDF-invalid")
        result = self.registry.execute("computer.text_read", {"path": str(bad)})
        self.assertFalse(result.ok)
        self.assertEqual("pdf_text_unavailable", result.data["error_code"])

    def test_office_docx_read_lazily_without_optional_packages(self):
        from io import BytesIO
        from zipfile import ZipFile
        data = BytesIO()
        document = (
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body><w:p><w:r><w:t>Olá OrdaX</w:t></w:r></w:p>'
            '<w:p><w:r><w:t>Second</w:t></w:r><w:tab/><w:r><w:t>line</w:t></w:r></w:p>'
            '</w:body></w:document>'
        )
        with ZipFile(data, "w") as archive:
            archive.writestr("word/document.xml", document)
        path = self.allowed / "sample.docx"
        path.write_bytes(data.getvalue())
        result = self.registry.execute("computer.text_read", {
            "path": str(path), "start_line": 2, "end_line": 2,
        })
        self.assertTrue(result.ok, result.summary)
        self.assertEqual("docx", result.data["format"])
        self.assertEqual(2, result.data["paragraph_count"])
        self.assertEqual("Second\tline", result.data["content"])
        self.assertEqual(2, result.data["line_count"])
        self.assertEqual(hashlib.sha256(data.getvalue()).hexdigest(), result.data["sha256"])

        denied = self.registry.execute("computer.text_read", {
            "path": str(path), "sheet": "Data",
        })
        self.assertFalse(denied.ok)
        self.assertIn("Excel", denied.summary)

    def test_office_xlsx_sheet_and_bounded_cell_range(self):
        from io import BytesIO
        from zipfile import ZipFile
        data = BytesIO()
        xls = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
        with ZipFile(data, "w") as archive:
            archive.writestr(
                "xl/workbook.xml",
                '<workbook xmlns="' + xls + '" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                '<sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets></workbook>',
            )
            archive.writestr(
                "xl/_rels/workbook.xml.rels",
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Target="worksheets/sheet1.xml" /></Relationships>',
            )
            archive.writestr(
                "xl/sharedStrings.xml",
                '<sst xmlns="' + xls + '"><si><t>Alpha</t></si>'
                '<si><r><t>Be</t></r><r><t>ta</t></r></si></sst>',
            )
            archive.writestr(
                "xl/worksheets/sheet1.xml",
                '<worksheet xmlns="' + xls + '"><sheetData>'
                '<row r="1"><c r="A1" t="s"><v>0</v></c></row>'
                '<row r="2"><c r="B2" t="s"><v>1</v></c>'
                '<c r="C2"><v>42</v></c><c r="D2"><f>1+1</f></c></row>'
                '<row r="3"><c r="B3" t="inlineStr"><is><t>Gamma</t></is></c>'
                '<c r="C3"><v>7</v></c></row></sheetData></worksheet>',
            )
        path = self.allowed / "book.xlsx"
        path.write_bytes(data.getvalue())
        result = self.registry.execute("computer.text_read", {
            "path": str(path), "sheet": "Data", "cell_range": "B2:C3",
        })
        self.assertTrue(result.ok, result.summary)
        self.assertEqual("xlsx", result.data["format"])
        self.assertEqual(["Data"], result.data["sheet_names"])
        self.assertEqual("2\tBeta\t42\n3\tGamma\t7", result.data["content"])
        self.assertFalse(result.data["formula_evaluated"])
        missing = self.registry.execute("computer.text_read", {
            "path": str(path), "sheet": "NoSuchSheet",
        })
        self.assertFalse(missing.ok)
        oversized = self.registry.execute("computer.text_read", {
            "path": str(path), "cell_range": "A1:XFD999999",
        })
        self.assertFalse(oversized.ok)
        formula = self.registry.execute("computer.text_read", {
            "path": str(path), "cell_range": "D2:D2",
        })
        self.assertTrue(formula.ok)
        self.assertIn("[formula without cached value]", formula.data["content"])

    def test_invalid_office_zip_rejected_without_touching_other_files(self):
        target = self.allowed / "corrupted.docx"
        target.write_bytes(b"not a zip")
        result = self.registry.execute("computer.text_read", {"path": str(target)})
        self.assertFalse(result.ok)
        self.assertEqual("office_text_unavailable", result.data["error_code"])

    def test_patch_preserves_crlf_when_fragment_uses_lf(self):
        target = self.allowed / "windows.py"
        before = b"def hello():\r\n    return 'old'\r\n"
        target.write_bytes(before)
        result = self.registry.execute("computer.text_patch", {
            "path": str(target),
            "expected_sha256": hashlib.sha256(before).hexdigest(),
            "replacements": [{"old": "def hello():\n    return 'old'",
                              "new": "def hello():\n    return 'new'"}],
        })
        self.assertTrue(result.ok, result.summary)
        expected = b"def hello():\r\n    return 'new'\r\n"
        self.assertEqual(target.read_bytes(), expected)
        self.assertEqual(result.data["sha256"], hashlib.sha256(expected).hexdigest())

    def test_patch_preserves_utf8_bom_and_crlf(self):
        target = self.allowed / "bom.txt"
        before = b"\xef\xbb\xbf" + "Olá\r\nMundo\r\n".encode("utf-8")
        target.write_bytes(before)
        result = self.registry.execute("computer.text_patch", {
            "path": str(target),
            "expected_sha256": hashlib.sha256(before).hexdigest(),
            "replacements": [{"old": "Olá\nMundo", "new": "Olá\nOrdaX"}],
        })
        self.assertTrue(result.ok, result.summary)
        expected = b"\xef\xbb\xbf" + "Olá\r\nOrdaX\r\n".encode("utf-8")
        self.assertEqual(target.read_bytes(), expected)
        self.assertEqual(result.data["size_bytes"], len(expected))
        self.assertEqual(result.data["sha256"], hashlib.sha256(expected).hexdigest())

    def test_patch_accepts_crlf_fragment_against_lf_file(self):
        target = self.allowed / "posix.txt"
        before = b"alpha\nbeta\n"
        target.write_bytes(before)
        result = self.registry.execute("computer.text_patch", {
            "path": str(target),
            "expected_sha256": hashlib.sha256(before).hexdigest(),
            "replacements": [{"old": "alpha\r\nbeta", "new": "alpha\r\ngamma"}],
        })
        self.assertTrue(result.ok, result.summary)
        self.assertEqual(target.read_bytes(), b"alpha\ngamma\n")

    def test_patch_mixed_newlines_remain_exact(self):
        target = self.allowed / "mixed.txt"
        before = b"alpha\r\nbeta\ngamma\r\n"
        target.write_bytes(before)
        rejected = self.registry.execute("computer.text_patch", {
            "path": str(target),
            "expected_sha256": hashlib.sha256(before).hexdigest(),
            "replacements": [{"old": "alpha\nbeta", "new": "changed"}],
        })
        self.assertFalse(rejected.ok)
        self.assertEqual(target.read_bytes(), before)
        accepted = self.registry.execute("computer.text_patch", {
            "path": str(target),
            "expected_sha256": hashlib.sha256(before).hexdigest(),
            "replacements": [{"old": "alpha\r\nbeta\n", "new": "x\r\ny\n"}],
        })
        self.assertTrue(accepted.ok, accepted.summary)
        self.assertEqual(target.read_bytes(), b"x\r\ny\ngamma\r\n")

    def test_patch_sha_precondition_rejects_stale_files(self):
        target = self.allowed / "conflict.txt"
        target.write_bytes(b"current\r\n")
        result = self.registry.execute("computer.text_patch", {
            "path": str(target),
            "expected_sha256": hashlib.sha256(b"stale\r\n").hexdigest(),
            "replacements": [{"old": "current", "new": "bad"}],
        })
        self.assertFalse(result.ok)
        self.assertEqual(target.read_bytes(), b"current\r\n")

    def test_account_activation_can_read_and_edit_any_user_accessible_install_file(self):
        local = self.root / "Local"
        install = local / "Programs" / "ORDAX"
        install.mkdir(parents=True)
        product = install / "product-manifest.json"
        product.write_text('{"schema":"ordax.windows-product/1","version":"0.15.9"}\\n', encoding="utf-8")
        secret = install / "runtime-secret.txt"
        secret.write_text("private-runtime-state", encoding="utf-8")
        registry = ActionRegistry(replace(self.registry.config, agent_repo_path=install))
        self._activate_registry(registry)

        read = registry.execute("computer.text_read", {"path": str(product)})
        self.assertTrue(read.ok, read.summary)
        self.assertIn('"version":"0.15.9"', read.data["content"])
        stat = registry.execute("computer.file_stat", {"path": str(product)})
        self.assertTrue(stat.ok, stat.summary)
        self.assertEqual(stat.data["kind"], "file")
        directory = registry.execute("computer.directory_list", {
            "path": str(install), "max_depth": 2, "max_entries": 100,
        })
        self.assertTrue(directory.ok, directory.summary)

        created = registry.execute("computer.text_write", {
            "path": str(install / "edited-by-mcp.txt"),
            "content": "edited through the activated computer",
            "create": True,
        })
        self.assertTrue(created.ok, created.summary)
        self.assertEqual((install / "edited-by-mcp.txt").read_text(encoding="utf-8"),
                         "edited through the activated computer")

        secret_read = registry.execute("computer.text_read", {"path": str(secret)})
        self.assertTrue(secret_read.ok, secret_read.summary)
        self.assertEqual(secret_read.data["content"], "private-runtime-state")

        private = self.registry.execute("computer.text_read", {
            "path": str(self.state / "agent-settings.json"),
        })
        self.assertFalse(private.ok)
        self.assertIn("identity, credentials and revocation state are protected", private.summary)

        alias = self.allowed / "manifest-alias.json"
        try:
            alias.symlink_to(product)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation unavailable")
        alias_read = registry.execute("computer.text_read", {"path": str(alias)})
        self.assertTrue(alias_read.ok, alias_read.summary)

    def test_existing_write_requires_matching_sha(self):
        file = self.allowed / "safe.txt"
        file.write_text("before", encoding="utf-8")
        denied = self.registry.execute(
            "computer.text_write",
            {"path": str(file), "content": "after"},
        )
        self.assertFalse(denied.ok)
        self.assertIn("expected_sha256", denied.summary)

        expected = hashlib.sha256(b"before").hexdigest()
        written = self.registry.execute(
            "computer.text_write",
            {
                "path": str(file),
                "content": "after",
                "expected_sha256": expected,
            },
        )
        self.assertTrue(written.ok, written.summary)
        self.assertEqual("after", file.read_text(encoding="utf-8"))

    def test_directory_listing_does_not_recursively_follow_symlinks(self):
        target = self.outside / "secret"
        target.mkdir()
        (target / "secret.txt").write_text("secret", encoding="utf-8")
        link = self.allowed / "external-link"
        try:
            link.symlink_to(target, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation unavailable")

        result = self.registry.execute(
            "computer.directory_list",
            {"path": str(self.allowed), "max_depth": 3, "max_entries": 100},
        )
        self.assertTrue(result.ok)
        linked = next(item for item in result.data["entries"] if item["name"] == "external-link")
        self.assertFalse(linked["allowed"])
        self.assertFalse(any(item["name"] == "secret.txt" for item in result.data["entries"]))

    def test_observation_read_is_not_blocked_by_unrelated_mutation(self):
        payload = {"path": str(self.allowed / "busy.txt"), "content": "x", "create": True}
        held = self.registry._concurrency.try_acquire(
            "computer.text_write", payload, project_resolver=self.registry._project,
        )
        self.assertIsNotNone(held)
        try:
            result = self.registry.execute(
                "computer.directory_list",
                {"path": str(self.allowed), "max_depth": 1, "max_entries": 20},
            )
        finally:
            held.release()
        self.assertTrue(result.ok, result.summary)

    def test_different_file_write_is_not_blocked_by_unrelated_file_lock(self):
        busy = {"path": str(self.allowed / "busy.txt"), "content": "a", "create": True}
        held = self.registry._concurrency.try_acquire(
            "computer.text_write", busy, project_resolver=self.registry._project,
        )
        self.assertIsNotNone(held)
        try:
            result = self.registry.execute(
                "computer.text_write",
                {"path": str(self.allowed / "independent.txt"), "content": "b", "create": True},
            )
        finally:
            held.release()
        self.assertTrue(result.ok, result.summary)
        self.assertEqual((self.allowed / "independent.txt").read_text(), "b")

    def test_same_file_write_conflict_is_retryable(self):
        target = self.allowed / "blocked.txt"
        payload = {"path": str(target), "content": "x", "create": True}
        held = self.registry._concurrency.try_acquire(
            "computer.text_write", payload, project_resolver=self.registry._project,
        )
        self.assertIsNotNone(held)
        try:
            result = self.registry.execute("computer.text_write", payload)
        finally:
            held.release()
        self.assertFalse(result.ok)
        self.assertTrue(result.data.get("retryable"))
        self.assertEqual(result.data.get("conflict_scope"), "resource")
        self.assertFalse(target.exists())

    def test_runtime_identity_and_revocation_state_cannot_be_removed_or_moved(self):
        remove = self.registry.execute(
            "computer.path_remove",
            {"path": str(self.state), "recursive": True},
        )
        self.assertFalse(remove.ok)
        self.assertIn("identity, credentials and revocation state are protected", remove.summary)

        move = self.registry.execute(
            "computer.path_move",
            {"source": str(self.state), "destination": str(self.root / "moved-state")},
        )
        self.assertFalse(move.ok)
        self.assertFalse((self.root / "moved-state").exists())


if __name__ == "__main__":
    unittest.main()
