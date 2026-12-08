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
from ordax_dev_agent import __version__ as DEVICE_AGENT_VERSION
from ordax_dev_agent.config import AgentConfig
from ordax_dev_agent.computer_filesystem_actions import load_computer_access_policy, _readable_installed_product_manifest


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
            )
        )

    def test_policy_status_and_escape_rejection(self):
        status = self.registry.execute("computer.access_status", {})
        self.assertTrue(status.ok)
        self.assertFalse(status.data["full_filesystem"])
        self.assertEqual([str(self.allowed.resolve())], status.data["allowed_roots"])
        self.assertEqual([], status.data["allowed_applications"])
        reported = status.data["runtime_capabilities"]
        self.assertEqual(reported["agent_version"], DEVICE_AGENT_VERSION)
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
        self.assertTrue(
            reported["execution_modes"]["computer.click"]["requires_explicit_user_consent"]
        )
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

        blocked = self.registry.execute(
            "computer.file_stat", {"path": str(self.outside)}
        )
        self.assertFalse(blocked.ok)
        self.assertIn("outside local ORDAX computer access roots", blocked.summary)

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

    def test_text_read_batch_reads_several_files_with_same_access_policy(self):
        first = self.allowed / "one.txt"
        first.write_bytes(b"first\n")
        second = self.allowed / "two.txt"
        second.write_bytes(b"second\n")
        outside = self.outside / "blocked.txt"
        outside.write_text("private\n", encoding="utf-8")
        result = self.registry.execute("computer.text_read_batch", {
            "paths": [str(first), str(second), str(outside)],
        })
        self.assertTrue(result.ok, result.summary)
        self.assertEqual(2, result.data["file_count"])
        self.assertEqual(2, len(result.data["files"]))
        self.assertEqual("first\n", result.data["files"][0]["content"])
        self.assertEqual("second\n", result.data["files"][1]["content"])
        self.assertEqual(1, len(result.data["errors"]))
        self.assertEqual(str(outside), result.data["errors"][0]["path"])

    def test_text_read_batch_missing_file_is_an_error_not_a_failure(self):
        good = self.allowed / "good.txt"
        good.write_text("good\n", encoding="utf-8")
        result = self.registry.execute("computer.text_read_batch", {
            "paths": [str(good), str(self.allowed / "missing.txt")],
        })
        self.assertTrue(result.ok, result.summary)
        self.assertEqual(1, result.data["file_count"])
        self.assertEqual(1, len(result.data["errors"]))
        self.assertIn("missing.txt", result.data["errors"][0]["path"])

    def test_text_read_batch_validates_paths_and_byte_limit(self):
        for bad_paths in ([], ["a.txt"] * 17, "not-a-list"):
            result = self.registry.execute("computer.text_read_batch", {
                "paths": bad_paths,
            })
            self.assertFalse(result.ok, bad_paths)
        # A bad entry inside an otherwise valid list is a per-file error,
        # not a batch failure (same contract as project_text_read_batch).
        bad_entry = self.registry.execute("computer.text_read_batch", {
            "paths": [None],
        })
        self.assertTrue(bad_entry.ok)
        self.assertEqual(0, bad_entry.data["file_count"])
        self.assertEqual(1, len(bad_entry.data["errors"]))
        first = self.allowed / "big1.txt"
        first.write_text("x" * 40000, encoding="utf-8")
        second = self.allowed / "big2.txt"
        second.write_text("y" * 40000, encoding="utf-8")
        result = self.registry.execute("computer.text_read_batch", {
            "paths": [str(first), str(second)],
            "max_total_bytes": 65536,
        })
        self.assertTrue(result.ok, result.summary)
        self.assertEqual(1, result.data["file_count"])
        self.assertEqual(1, len(result.data["errors"]))
        self.assertIn("byte limit", result.data["errors"][0]["error"])
        small = self.registry.execute("computer.text_read_batch", {
            "paths": [str(first)],
            "max_total_bytes": 1024,
        })
        self.assertFalse(small.ok)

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

    def test_owner_full_access_can_read_only_canonical_installed_product_manifest(self):
        local = self.root / "Local"
        install = local / "Programs" / "ORDAX"
        install.mkdir(parents=True)
        product = install / "product-manifest.json"
        product.write_text('{"schema":"ordax.windows-product/1","version":"0.15.9"}\n', encoding="utf-8")
        secret = install / "runtime-secret.txt"
        secret.write_text("private-runtime-state", encoding="utf-8")
        (self.state / "agent-settings.json").write_text(json.dumps({
            "computer_access": {"enabled": True, "full_access": True,
                                "full_filesystem": True, "allowed_roots": []}
        }), encoding="utf-8")
        registry = ActionRegistry(replace(self.registry.config, agent_repo_path=install))
        fixture = {"version": "0.15.9", "installLocation": str(install)}
        with patch.dict(os.environ, {"LOCALAPPDATA": str(local)}), patch(
            "ordax_dev_agent.computer_filesystem_actions.installed_windows_product",
            return_value=fixture,
        ):
            policy = load_computer_access_policy(registry.config)
            self.assertTrue(policy.full_access and policy.full_filesystem, policy.public())
            self.assertTrue(
                _readable_installed_product_manifest(product, product.resolve(), policy),
                f"candidate={str(product.absolute())!r}, resolved={str(product.resolve())!r}, "
                f"canonical={str((local / 'Programs' / 'ORDAX').resolve())!r}, "
                f"registered={str(install.resolve())!r}, file={product.is_file()}",
            )
            read = registry.execute("computer.text_read", {"path": str(product)})
            self.assertTrue(read.ok, read.summary)
            self.assertIn('"version":"0.15.9"', read.data["content"])
            stat = registry.execute("computer.file_stat", {"path": str(product)})
            self.assertTrue(stat.ok, stat.summary)
            self.assertEqual(stat.data["kind"], "file")

            # Full Access cannot read arbitrary Runtime state or modify the manifest.
            for operation, payload in (
                ("computer.text_read", {"path": str(secret)}),
                ("computer.file_stat", {"path": str(secret)}),
                ("computer.directory_list", {"path": str(install)}),
                ("computer.text_write", {"path": str(product), "content": "tampered"}),
                ("computer.text_patch", {"path": str(product), "expected_sha256": "a" * 64,
                                         "replacements": []}),
                ("computer.path_move", {"source": str(product),
                                        "destination": str(self.allowed / "stolen.json")}),
                ("computer.path_remove", {"path": str(product)}),
            ):
                with self.subTest(operation=operation):
                    denied = registry.execute(operation, payload)
                    self.assertFalse(denied.ok)
                    self.assertIn("protected", denied.summary)
            self.assertEqual(json.loads(product.read_text(encoding="utf-8"))["version"], "0.15.9")
            denied = registry.execute("computer.text_read", {"path": str(install / "other.json")})
            self.assertFalse(denied.ok)
            self.assertIn("protected", denied.summary)
            with patch(
                "ordax_dev_agent.computer_filesystem_actions.installed_windows_product",
                return_value={"version": "0.15.9", "installLocation": str(self.outside)},
            ):
                denied = registry.execute("computer.text_read", {"path": str(product)})
                self.assertFalse(denied.ok)
                self.assertIn("protected", denied.summary)

            # A path alias is not the manifest at the expected canonical spelling.
            alias = self.allowed / "manifest-alias.json"
            try:
                alias.symlink_to(product)
            except (OSError, NotImplementedError):
                pass
            else:
                denied = registry.execute("computer.text_read", {"path": str(alias)})
                self.assertFalse(denied.ok)
            # Removing the opt-in Full Access status closes the special read.
            (self.state / "agent-settings.json").write_text(json.dumps({
                "computer_access": {"enabled": True, "full_access": False,
                                    "full_filesystem": False, "allowed_roots": [str(self.allowed)]}
            }), encoding="utf-8")
            denied = registry.execute("computer.text_read", {"path": str(product)})
            self.assertFalse(denied.ok)
            self.assertIn("protected", denied.summary)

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

    def test_directory_list_does_not_follow_symlink_outside_policy(self):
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

    def test_configured_root_cannot_be_removed_or_moved(self):
        remove = self.registry.execute(
            "computer.path_remove",
            {"path": str(self.allowed), "recursive": True},
        )
        self.assertFalse(remove.ok)
        self.assertIn("configured computer access root", remove.summary)

        move = self.registry.execute(
            "computer.path_move",
            {
                "source": str(self.allowed),
                "destination": str(self.root / "moved-root"),
            },
        )
        self.assertFalse(move.ok)


if __name__ == "__main__":
    unittest.main()
