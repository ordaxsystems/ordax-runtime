"""Fail-closed contract for child PIDs recycled to protected Windows images."""
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "scripts/windows/ordax-upgrade-quiesce.ps1"


class RecycledLegacyChildContract(unittest.TestCase):
    def _function(self):
        source = SOURCE.read_text(encoding="utf-8-sig")
        start = source.index("function Assert-NoLiveOrphanSupervisedChild")
        end = source.index("function Test-VerifiedDetachedWorker", start)
        return source[start:end]

    def test_different_kernel_image_is_checked_before_protected_path_metadata(self):
        function = self._function()
        mismatch = function.index(
            "if ($expectedName -and $actualName -and $actualName -ine $expectedName)"
        )
        self.assertLess(mismatch, function.index("$child.Path"))
        self.assertLess(mismatch, function.index("$child.StartTime"))
        self.assertIn("$actualName = [string]$child.ProcessName", function)
        self.assertIn("return", function[mismatch:])

    def test_only_concrete_executable_images_use_name_mismatch_as_rejection_proof(self):
        function = self._function()
        self.assertIn("$expectedExtension -in @('.exe', '.com')", function)
        self.assertIn(
            "@('node', 'python', 'pythonw', 'powershell', 'pwsh', 'cmd', 'git', 'gh', 'blender', 'cloudflared')",
            function,
        )
        self.assertIn("$expectedCommand = [string]$Record.child_executable_path", function)
        self.assertIn("$expectedCommand = [string]$command[0]", function)

    def test_matching_or_unknown_images_remain_fail_closed(self):
        function = self._function()
        self.assertIn("$actualStarted", function)
        self.assertIn("$actualPath -ine $expectedPath", function)
        self.assertIn("ORDAX_UPGRADE_BLOCKED_ORPHAN_SUPERVISED_CHILD", function)
        self.assertIn("ORDAX_UPGRADE_SUPERVISOR_CHILD_IDENTITY_UNVERIFIED", function)


if ( __name__ == "__main__" ):
    unittest.main()
