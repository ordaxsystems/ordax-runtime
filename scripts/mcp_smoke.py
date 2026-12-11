from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--launcher", type=Path)
    args = parser.parse_args()
    repo_root = Path(__file__).resolve().parents[1]
    python = repo_root / ".venv" / "Scripts" / "python.exe"
    if not args.launcher and not python.is_file():
        print(r"ERROR: .venv Python not found. Run scripts\\windows\\mcp-start.ps1 first.")
        return 2

    env = {k: v for k, v in os.environ.items() if k not in {
        "ORDAX_PRODUCT_ACCESS_TOKEN", "ORDAX_PRODUCT_MCP_URL",
        "ORDAX_CONTROL_PLANE_PROTOCOL", "ORDAX_PRODUCT_WAKE_MODE",
    }}
    server = StdioServerParameters(
        command=str(args.launcher.resolve()) if args.launcher else str(python),
        args=[] if args.launcher else ["-m", "ordax_dev_agent.mcp_server"],
        cwd=str(args.launcher.resolve().parent) if args.launcher else str(repo_root),
        env=env,
    )

    async with stdio_client(server) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            initialized = await session.initialize()
            if initialized.serverInfo.name != "Forge MCP":
                print(f"ERROR: unexpected MCP identity: {initialized.serverInfo.name}")
                return 3
            tools = await session.list_tools()
            tool_names = {tool.name for tool in tools.tools}
            required = {"projects_list", "repository_catalog", "agent_capabilities", "computer_access_status"}
            missing = sorted(required - tool_names)
            if missing:
                print("ERROR: missing canonical Forge MCP local tools:", ", ".join(missing))
                return 4
            forbidden = sorted(name for name in tool_names if name.startswith(("product_", "ordax_product_")))
            if forbidden:
                print("ERROR: remote-auth tools leaked into local Forge MCP:", ", ".join(forbidden))
                return 5
            print("FORGE MCP CONNECTED")
            print("Tools:", ", ".join(sorted(tool_names)))

    print("FORGE MCP SMOKE TEST OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))