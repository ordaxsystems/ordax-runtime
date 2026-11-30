"""No Studio ownership of the canonical OrdaX MCP console command."""
from pathlib import Path
import sys
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
# The packaged Windows Python excludes cwd from import paths: test the checkout.
sys.path.insert(0, str(ROOT))


class CanonicalMcpEntrypointTests(unittest.TestCase):
    def test_ordax_mcp_is_product_server_not_studio(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        scripts = project["project"]["scripts"]
        self.assertEqual(
            scripts["ordax-mcp"],
            "ordax_dev_agent.product_mcp_server:main",
        )
        self.assertNotIn("ordax_studio", scripts["ordax-mcp"])
        self.assertNotIn("ordax-product-mcp", scripts)
        self.assertNotIn("ordax-studio-remote-mcp", scripts)
        self.assertNotIn("ordax-project-mcp", scripts)
        self.assertEqual(
            scripts["ordax-studio-mcp"],
            "ordax_studio.mcp_server:main",
        )

    def test_windows_mcp_launcher_uses_canonical_product_server(self):
        launcher = (ROOT / "scripts" / "windows" / "mcp-start.ps1").read_text(encoding="utf-8")
        self.assertIn("ordax_dev_agent.product_mcp_server", launcher)
        self.assertNotIn("ordax_studio.mcp_server", launcher)

    def test_local_mcp_smoke_checks_canonical_device_scoped_tools(self):
        smoke = (ROOT / "scripts" / "mcp_smoke.py").read_text(encoding="utf-8")
        self.assertIn('"ordax_dev_agent.product_mcp_server"', smoke)
        self.assertIn('"product_session", "product_targets", "product_action_status"', smoke)
        self.assertNotIn("ordax_studio", smoke)
        self.assertNotIn("studio_status", smoke)

    def test_canonical_remote_server_identifies_as_ordax_mcp(self):
        from ordax_dev_agent.product_mcp_server import mcp
        self.assertEqual(mcp.name, "ordax-mcp")


if __name__ == "__main__":
    unittest.main()
