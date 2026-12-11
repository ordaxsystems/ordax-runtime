"""Canonical Forge MCP entrypoint: local stdio, no login or remote auth."""
from pathlib import Path
import sys
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
# The packaged Windows Python excludes cwd from import paths: test the checkout.
sys.path.insert(0, str(ROOT))


class CanonicalMcpEntrypointTests(unittest.TestCase):
    def test_forge_mcp_is_the_only_official_mcp_console_entrypoint(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        scripts = project["project"]["scripts"]
        self.assertEqual(scripts["forge-mcp"], "ordax_dev_agent.mcp_server:main")
        mcp_scripts = {name for name in scripts if name.endswith("-mcp")}
        self.assertEqual(mcp_scripts, {"forge-mcp"})

    def test_local_server_has_forge_identity_and_no_login_dependency(self):
        from ordax_dev_agent.mcp_server import mcp
        self.assertEqual(mcp.name, "Forge MCP")
        source = (ROOT / "ordax_dev_agent" / "mcp_server.py").read_text(encoding="utf-8")
        self.assertIn("AgentConfig.from_env()", source)
        self.assertNotIn("ORDAX_PRODUCT_ACCESS_TOKEN", source)
        self.assertNotIn("product_mcp_server", source)

    def test_windows_mcp_launcher_starts_local_stdio_server(self):
        launcher = (ROOT / "scripts" / "windows" / "mcp-start.ps1").read_text(encoding="utf-8")
        self.assertIn("ordax_dev_agent.mcp_server", launcher)
        self.assertIn("Forge MCP", launcher)
        self.assertIn("local stdio, no login", launcher)
        self.assertNotIn("product_mcp_server", launcher)

    def test_smoke_checks_local_forge_tools(self):
        smoke = (ROOT / "scripts" / "mcp_smoke.py").read_text(encoding="utf-8")
        self.assertIn('"ordax_dev_agent.mcp_server"', smoke)
        self.assertIn('"Forge MCP"', smoke)
        self.assertIn('"projects_list", "repository_catalog", "agent_capabilities", "computer_access_status"', smoke)
        self.assertNotIn("product_mcp_server", smoke)


if __name__ == "__main__":
    unittest.main()
