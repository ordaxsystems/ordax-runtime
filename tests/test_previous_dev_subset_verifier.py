from __future__ import annotations

import importlib.util
import tempfile
import unittest
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
VERIFIER_PATH = ROOT / "scripts" / "windows" / "verify-previous-dev-subset.py"
SPEC = importlib.util.spec_from_file_location("verify_previous_dev_subset", VERIFIER_PATH)
assert SPEC is not None and SPEC.loader is not None
VERIFIER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(VERIFIER)


class PreviousDevSubsetVerifierTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.previous = self.base / "previous-dev"
        self.previous.mkdir()
        self.archive_path = self.base / "prior.zip"

    def _populate(self, *, foreign: bool = False) -> tuple[int, int]:
        files = {
            "runtime/python.exe": b"python-runtime",
            "runtime/python312.dll": b"python-dll",
            "runtime/pythonw.exe": b"pythonw",
            "runtime/python312.zip": b"stdlib",
            "runtime/vcruntime140.dll": b"runtime",
            "runtime/Lib/encodings/__init__.py": b"encoding-source",
            "runtime/Lib/collections/__init__.py": b"collections-source",
            "runtime/Lib/json/__init__.py": b"json-source",
            "runtime/Lib/asyncio/__init__.py": b"async-source",
            "ordax-mcp-lifecycle.ps1": b"lifecycle",
            "ordax-upgrade-quiesce.ps1": b"quiesce",
        }
        if foreign:
            files["foreign/extra.bin"] = b"foreign"
        total = 0
        for relative, data in files.items():
            local = self.previous.joinpath(*relative.split("/"))
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_bytes(data)
            total += len(data)
        with zipfile.ZipFile(self.archive_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for relative, data in files.items():
                archive.writestr(relative, data)
        return len(files), total

    def test_accepts_exact_subset_and_cache_with_matching_source(self) -> None:
        count, total = self._populate()
        source = self.previous / "runtime" / "Lib" / "json" / "__init__.py"
        cache = source.parent / "__pycache__" / "__init__.cpython-312.pyc"
        cache.parent.mkdir(parents=True)
        cache.write_bytes(b"discardable bytecode")
        result = VERIFIER.verify(str(self.previous), str(self.archive_path))
        self.assertEqual(result["matchedFiles"], count)
        self.assertEqual(result["totalBytes"], total)
        self.assertTrue(result["runtimePython"])

    def test_rejects_foreign_file(self) -> None:
        self._populate()
        (self.previous / "unexpected.dll").write_bytes(b"not in archive")
        with self.assertRaisesRegex(VERIFIER.ProofError, "FOREIGN_FILE"):
            VERIFIER.verify(str(self.previous), str(self.archive_path))

    def test_rejects_hash_mismatch(self) -> None:
        self._populate()
        (self.previous / "runtime" / "python.exe").write_bytes(b"tampered")
        with self.assertRaisesRegex(VERIFIER.ProofError, "FILE_SIZE_MISMATCH|FILE_HASH_MISMATCH"):
            VERIFIER.verify(str(self.previous), str(self.archive_path))

    def test_rejects_python_cache_without_matching_source(self) -> None:
        self._populate()
        cache = self.previous / "runtime" / "Lib" / "json" / "__pycache__" / "x.cpython-312.pyc"
        cache.parent.mkdir(parents=True)
        cache.write_bytes(b"orphan")
        with self.assertRaisesRegex(
            VERIFIER.ProofError, "PYTHON_CACHE_SOURCE_MISSING"
        ):
            VERIFIER.verify(str(self.previous), str(self.archive_path))

    def test_rejects_case_insensitive_duplicate_archive_paths(self) -> None:
        self._populate()
        with zipfile.ZipFile(self.archive_path, "a") as archive:
            archive.writestr("RUNTIME/PYTHON.EXE", b"duplicate")
        with self.assertRaisesRegex(VERIFIER.ProofError, "ARCHIVE_DUPLICATE_PATH"):
            VERIFIER.verify(str(self.previous), str(self.archive_path))

    def test_parallel_metadata_scan_handles_many_entries(self) -> None:
        count, total = self._populate()
        extras = []
        for number in range(160):
            relative = f"runtime/Lib/parallel/entry-{number:03d}.py"
            data = f"payload-{number}".encode("utf-8")
            local = self.previous.joinpath(*relative.split("/"))
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_bytes(data)
            extras.append((relative, data))
            total += len(data)
        with zipfile.ZipFile(self.archive_path, "a", zipfile.ZIP_DEFLATED) as archive:
            for relative, data in extras:
                archive.writestr(relative, data)
        result = VERIFIER.verify(str(self.previous), str(self.archive_path))
        self.assertEqual(result["matchedFiles"], count + len(extras))
        self.assertEqual(result["totalBytes"], total)
        self.assertTrue(result["runtimePython"])

    def test_rejects_foreign_directory_before_hashing(self) -> None:
        self._populate()
        foreign = self.previous / "unlisted-directory"
        foreign.mkdir()
        (foreign / "extra.bin").write_bytes(b"unlisted")
        with self.assertRaisesRegex(VERIFIER.ProofError, "FOREIGN_DIRECTORY"):
            VERIFIER.verify(str(self.previous), str(self.archive_path))

    def test_rejects_symlink_in_previous_tree_when_supported(self) -> None:
        self._populate()
        link = self.previous / "runtime" / "link"
        target = self.previous / "runtime" / "python.exe"
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("Windows symlink creation is not permitted on this host")
        with self.assertRaisesRegex(VERIFIER.ProofError, "REPARSE_ENTRY"):
            VERIFIER.verify(str(self.previous), str(self.archive_path))


class PreviousDevSubsetIntegrationContractTests(unittest.TestCase):
    def test_lifecycle_uses_bounded_verifier_and_candidate_packages_it(self) -> None:
        lifecycle = (
            ROOT / "scripts" / "windows" / "ordax-mcp-lifecycle.ps1"
        ).read_text(encoding="utf-8")
        builder = (
            ROOT / "scripts" / "windows" / "build-ordax-mcp.ps1"
        ).read_text(encoding="utf-8")
        verifier = VERIFIER_PATH.read_text(encoding="utf-8")
        self.assertIn("verify-previous-dev-subset.py", lifecycle)
        self.assertIn("WaitForExit(480000)", lifecycle)
        self.assertIn("ORDAX_PREVIOUS_DEV_PROOF_HARD_DEADLINE", lifecycle)
        self.assertIn("verify-previous-dev-subset.py", builder)
        self.assertIn("max_workers=_MAX_WORKERS", verifier)
        self.assertIn("_MAX_WORKERS = 8", verifier)
        self.assertIn("os.scandir(base)", verifier)
        self.assertIn("follow_symlinks=False", verifier)
        self.assertIn("as_completed(futures)", verifier)
        self.assertIn("_MAX_METADATA_BATCH = 128", verifier)


    def test_reconcile_marks_only_pre_activation_and_preserves_residual_directory(self) -> None:
        lifecycle = (
            ROOT / "scripts" / "windows" / "ordax-mcp-lifecycle.ps1"
        ).read_text(encoding="utf-8")
        start = lifecycle.index("    'ReconcileUpgrade' {")
        end = lifecycle.index("    'ApplyUpgrade' {", start)
        reconcile = lifecycle[start:end]
        for marker in (
            "$installedController",
            "Assert-VerifiedUpgradeBootstrap",
            "$BootstrapPackagePath",
            "$BootstrapPackageSha256",
            "^[0-9A-Fa-f]{64}$",
            "$BootstrapCommit",
            "Get-OwnerArchiveSha256 -Path $BootstrapPackagePath",
            "Assert-DevArchive -ArchivePath $BootstrapPackagePath -Commit $BootstrapCommit",
            "Get-OwnerArchiveSha256 -Path $candidatePackage",
            "$superseded = Join-Path $tx 'superseded-previous-dev'",
            "$failed = Join-Path $tx 'failed-candidate'",
            "Get-PreviousCommittedUpgrade -CurrentCommit",
            "activationState",
            "'not-started'",
            "preservedPreviousDevResidue",
            "'recovery-required'",
        ):
            self.assertIn(marker, reconcile)
        self.assertIn("Assert-VerifiedUpgradeBootstrap -ArchivePath $BootstrapPackagePath -Commit $BootstrapCommit", reconcile)
        self.assertNotIn("Assert-VerifiedUpgradeBootstrap -ArchivePath $candidatePackage", reconcile)
        self.assertIn("Get-OwnerArchiveSha256 -Path $candidatePackage", reconcile)
        self.assertNotIn("[IO.Directory]::Move", reconcile)
        self.assertNotIn("Remove-Item", reconcile)


if __name__ == "__main__":
    unittest.main()
