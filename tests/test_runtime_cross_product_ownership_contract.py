"""Validate Runtime documentation references current canonical owners.

Read-only source assertions, not deployment/E2E proofs.
"""
from pathlib import Path
import json
import unittest

ROOT = Path(__file__).resolve().parents[1]

class RuntimeCrossProductOwnershipTest(unittest.TestCase):
    def test_one_owner_for_each_product_component(self):
        doc = (ROOT / "docs/ORDAX_STUDIO_MCP_ARCHITECTURE.md").read_text(encoding="utf-8")
        for repo in ("ordaxsystems/ordax-platform", "ordaxsystems/ordax-runtime",
                     "ordaxsystems/ordax-apps", "ordaxsystems/forge", "ordaxsystems/ordax-os"):
            with self.subTest(repo=repo):
                self.assertIn(repo, doc)
        self.assertNotIn("ordaxsystems/ordax-control-plane` (futuro", doc)
        self.assertNotIn("washingtonmsdj/prototipo-ordax-os", doc)

    def test_forge_app_contract_pin_uses_the_canonical_forge_owner(self):
        pin = json.loads((ROOT / "contracts/forge-app.lock.json").read_text(encoding="utf-8"))
        self.assertEqual(pin["repository"], "ordaxsystems/forge")
        self.assertEqual(pin["sourcePath"], "apps/forge/product/src/forge-contract.mjs")
        self.assertRegex(pin["sourceCommit"], r"^[0-9a-f]{40}$")
        self.assertRegex(pin["sourceBlob"], r"^[0-9a-f]{40}$")
        self.assertEqual(pin["contract"], "ordax.forge/1")
        self.assertEqual(pin["authority"], "none")
        self.assertEqual(
            pin["projectionSha256"],
            "f6e0888e5ce0e3ccdfaabc6a3dda9deedea734ddeee313d2e2b5cf33591cd617",
        )

    def test_forge_app_contract_pin_uses_the_canonical_forge_owner(self):
        pin = json.loads((ROOT / "contracts/forge-app.lock.json").read_text(encoding="utf-8"))
        self.assertEqual(pin["repository"], "ordaxsystems/forge")
        self.assertEqual(pin["sourcePath"], "apps/forge/product/src/forge-contract.mjs")
        self.assertRegex(pin["sourceCommit"], r"^[0-9a-f]{40}$")
        self.assertRegex(pin["sourceBlob"], r"^[0-9a-f]{40}$")
        self.assertEqual(pin["contract"], "ordax.forge/1")
        self.assertEqual(pin["authority"], "none")
        self.assertEqual(
            pin["projectionSha256"],
            "f6e0888e5ce0e3ccdfaabc6a3dda9deedea734ddeee313d2e2b5cf33591cd617",
        )
        architecture = (ROOT / "docs/ORDAX_STUDIO_MCP_ARCHITECTURE.md").read_text(encoding="utf-8")
        forge_rows = [line for line in architecture.splitlines() if "Forge App/Core" in line]
        self.assertEqual(len(forge_rows), 1)
        self.assertIn("`ordaxsystems/forge`", forge_rows[0])
        self.assertIn("authority `none`", forge_rows[0])

    def test_distinct_space_project_and_local_workspace(self):
        doc = (ROOT / "docs/ORDAX_STUDIO_MCP_ARCHITECTURE.md").read_text(encoding="utf-8")
        for marker in ("ordax_spaces.space_id", "ordax_projects.project_id",
                       "computer_processes", "process_list", "terminal_exec",
                       "Workspace", "ordax_profile"):
            with self.subTest(marker=marker):
                self.assertIn(marker, doc)

if __name__ == "__main__":
    unittest.main()
