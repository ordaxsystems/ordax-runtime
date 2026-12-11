from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest.mock import patch

from ordax_dev_agent import mcp_server


class ForgeMcpLocalOnlyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(__file__).resolve().parents[1]

    def tearDown(self):
        mcp_server._registry = None

    def test_registry_disables_legacy_remote_transport(self):
        captured = {}

        class FakeRegistry:
            def __init__(self, config):
                captured["config"] = config

        legacy_env = {
            "ORDAX_PRODUCT_MCP_URL": "https://mcp.ordax.com.br/mcp",
            "ORDAX_PRODUCT_ACCESS_TOKEN": "must-not-be-consumed-by-local-stdio",
            "ORDAX_PRODUCT_WAKE_MODE": "enabled",
        }
        with patch.dict(os.environ, legacy_env):
            with patch.object(mcp_server, "ActionRegistry", FakeRegistry):
                mcp_server._registry = None
                mcp_server.registry()

        config = captured["config"]
        self.assertIsNone(config.product_mcp_url)
        self.assertFalse(config.product_wake_enabled)

    def test_legacy_ordax_distribution_builder_is_retired_and_fails_fast(self):
        builder = (self.root / "scripts/windows/build-ordax-mcp.ps1").read_text(encoding="utf-8")
        installer = (self.root / "packaging/windows/ordax-mcp.iss").read_text(encoding="utf-8")
        lifecycle = (self.root / "scripts/windows/ordax-mcp-lifecycle.ps1").read_text(encoding="utf-8")
        self.assertIn("RETIRED", builder)
        self.assertIn('throw "Retired OrdaX MCP distribution.', builder)
        self.assertIn("RETIRED", installer)
        self.assertIn("RETIRED PRODUCT", lifecycle)
        self.assertIn("build-forge-mcp.ps1", builder)
    def test_server_has_single_forge_identity(self):
        self.assertEqual(mcp_server.mcp.name, "Forge MCP")
        self.assertTrue(callable(mcp_server.forge_status))
        self.assertFalse(hasattr(mcp_server, "studio_status"))

    def test_pyproject_publishes_only_forge_mcp(self):
        import tomllib
        project = tomllib.loads((self.root / "pyproject.toml").read_text(encoding="utf-8"))
        scripts = project["project"]["scripts"]
        mcp_scripts = {name: target for name, target in scripts.items() if "mcp" in name.lower()}
        self.assertEqual(mcp_scripts, {"forge-mcp": "ordax_dev_agent.mcp_server:main"})

    def test_windows_builder_is_local_and_platform_independent(self):
        builder = (self.root / "scripts/windows/build-forge-mcp.ps1").read_text(encoding="utf-8")
        self.assertIn("prune-forge-mcp-package.py", builder)
        self.assertIn("forge_mcp_launcher.c", builder)
        self.assertIn("authentication = \"none\"", builder)
        self.assertIn("transport = \"stdio\"", builder)
        self.assertNotIn("PlatformSource", builder)
        self.assertNotIn("control-plane-source.lock.json", builder)
        self.assertNotIn("ordax-mcp.iss", builder)
        self.assertIn("/MT", builder)
        self.assertIn("Runtime imports above create bytecode caches", builder)
        self.assertIn("VsDevCmd.bat", builder)
        self.assertIn("Get-ChildItem -LiteralPath $packageSource", builder)
        self.assertIn('$_.Extension -in @(".pyc",".pyo")', builder)
        self.assertNotIn('-Include "*.pyc"', builder)
        lock = (self.root / "packaging/windows/forge-mcp-requirements.lock.txt").read_text(encoding="utf-8").splitlines()
        self.assertGreaterEqual(len(lock), 25)
        self.assertTrue(all("==" in line for line in lock if line and not line.startswith("#")))

    def test_installer_is_forge_and_has_no_background_task(self):
        installer = (self.root / "packaging/windows/forge-mcp.iss").read_text(encoding="utf-8")
        self.assertIn("AppName=Forge MCP", installer)
        self.assertIn("Programs\\Forge MCP", installer)
        self.assertIn("UsePreviousGroup=no", installer)
        self.assertIn("forge-mcp.exe", installer)
        self.assertIn("[Icons]", installer)
        self.assertIn("RunInstalledSmoke", installer)
        self.assertIn("mcp_smoke.py", installer)
        self.assertIn("CreateClientConfig", installer)
        self.assertIn("forge-mcp.client.json", installer)
        self.assertNotIn("RunMigration", installer)
        self.assertNotIn("Unregister-ScheduledTask", installer)
        self.assertNotIn("[Tasks]", installer)
        self.assertNotIn("Register-CanonicalTask", installer)

    def test_migration_is_verified_and_does_not_create_a_stdio_task(self):
        migration = (self.root / "scripts/windows/migrate-forge-mcp.ps1").read_text(encoding="utf-8")
        self.assertIn("https://mcp.ordax.com.br/mcp", migration)
        self.assertIn("account_authority -cne 'ordax-platform'", migration)
        self.assertIn("recovery-required", migration)
        self.assertIn("-PreserveVerifiedWorkers", migration)
        self.assertIn("scheduledTaskReplacement='none: stdio is launched by the MCP host", migration)
        self.assertNotIn("Register-ScheduledTask", migration)

    def test_remote_mcp_source_is_not_the_forge_identity(self):
        from ordax_dev_agent import product_mcp_server
        self.assertEqual(product_mcp_server.mcp.name, "OrdaX MCP Remote (legacy)")


if __name__ == "__main__":
    unittest.main()