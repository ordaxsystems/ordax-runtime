"""Compatibility import path for the single Forge MCP local stdio server.

The canonical server is local and login-free. The historical remote MCP remains a
separate legacy transport and is not the official entrypoint.
"""
from ordax_dev_agent.mcp_server import main, mcp, registry

__all__ = ["main", "mcp", "registry"]


if __name__ == "__main__":
    main()
