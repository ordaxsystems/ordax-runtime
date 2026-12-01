"""Real stdio smoke for the existing device-only MCP, without Studio."""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


ROOT = Path(__file__).resolve().parents[1]


def tool_payload(result):
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict) and "ok" in structured:
        return structured
    return json.loads(result.content[0].text)


class DeviceMcpEntrypointTests(unittest.TestCase):
    def test_entrypoints_never_import_or_launch_studio(self) -> None:
        metadata = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        scripts = metadata["project"]["scripts"]
        self.assertEqual(
            "ordax_device_agent.mcp_server:main",
            scripts["ordax-device-mcp"],
        )
        self.assertNotIn("ordax-connector-mcp", scripts)
        source = (ROOT / "ordax_device_agent" / "mcp_server.py").read_text(encoding="utf-8")
        self.assertNotIn("ordax_studio", source)
        self.assertIn("from ordax_dev_agent.mcp_server import main, mcp, registry", source)


class DeviceMcpFileRoundTripTests(unittest.IsolatedAsyncioTestCase):
    async def test_stdio_mcp_requires_account_activation_and_ignores_legacy_local_policy(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / "state"
            state.mkdir()
            allowed = root / "allowed"
            allowed.mkdir()
            target = allowed / "notes.txt"
            settings_path = state / "agent-settings.json"
            settings_path.write_text(json.dumps({
                "projects": {},
                "computer_access": {
                    "enabled": True,
                    "full_access": True,
                    "full_filesystem": True,
                    "allowed_roots": [str(allowed)],
                    "allowed_applications": ["notepad.exe"],
                },
            }), encoding="utf-8")

            server = StdioServerParameters(
                command=sys.executable,
                args=["-m", "ordax_device_agent.mcp_server"],
                env={
                    **os.environ,
                    "ORDAX_AGENT_STATE_DIR": str(state),
                    "ORDAX_COMPUTER_ACCESS_ENABLED": "1",
                    "ORDAX_COMPUTER_FULL_ACCESS": "1",
                    "ORDAX_COMPUTER_FULL_FILESYSTEM": "1",
                },
                cwd=str(ROOT),
            )
            async with stdio_client(server) as (read, write):
                async with ClientSession(read, write) as session:
                    initialized = await session.initialize()
                    self.assertEqual("ordax-runtime", initialized.serverInfo.name)
                    advertised = {tool.name for tool in (await session.list_tools()).tools}
                    self.assertTrue({
                        "computer_access_status", "computer_directory_list",
                        "computer_text_read", "computer_text_write",
                        "computer_text_patch",
                    }.issubset(advertised))
                    self.assertNotIn("shell_execute", advertised)

                    status = tool_payload(await session.call_tool("computer_access_status", {}))
                    self.assertTrue(status["ok"])
                    self.assertFalse(status["data"]["enabled"])
                    self.assertFalse(status["data"]["full_access"])
                    self.assertFalse(status["data"]["full_filesystem"])
                    self.assertEqual([], status["data"]["allowed_roots"])
                    self.assertEqual("account_device_activation", status["data"]["authorization_source"])
                    self.assertTrue(status["data"]["activation_required"])

                    write_result = tool_payload(await session.call_tool("computer_text_write", {
                        "path": str(target), "content": "unauthorized", "create": True,
                    }))
                    self.assertFalse(write_result["ok"], write_result)
                    self.assertFalse(target.exists())

                    read_result = tool_payload(await session.call_tool("computer_text_read", {
                        "path": str(target),
                    }))
                    self.assertFalse(read_result["ok"], read_result)
                    self.assertIn("Account device grant", read_result["summary"])

            self.assertFalse(target.exists())



if __name__ == "__main__":
    unittest.main()
