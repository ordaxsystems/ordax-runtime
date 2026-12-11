from __future__ import annotations

import configparser
import shutil
import sys
from pathlib import Path

REMOVED_ENTRY_POINTS = frozenset({
    "ordax-mcp", "ordax-product-mcp", "ordax-device-mcp",
    "ordax-studio-mcp", "ordax-project-mcp", "ordax-connector-mcp",
    "ordax-dev-agent", "ordax-device-agent", "ordax-owner-grants",
    "ordax-owner-device-connect", "ordax-studio", "ordax-dev",
})
REMOVED_MODULES = frozenset({
    "control_plane.py", "control_plane_provenance.py", "main.py",
    "desktop_host_main.py", "native_main.py", "device_setup.py",
    "owner_device_connect_cli.py", "owner_device_connect_gui.py",
    "owner_grants_cli.py", "owner_dev_update_preflight.py",
    "owner_project_scope_resolver.py", "product_central_session.py",
    "product_device_control_plane.py", "product_mcp.py",
    "product_mcp_handlers.py", "product_mcp_server.py",
    "product_remote.py", "product_wake_signal.py", "remote_protocol.py",
})


def remove_tree(path: Path) -> None:
    if path.is_symlink():
        raise SystemExit(f"Refusing to remove symlink: {path}")
    if path.exists():
        if not path.is_dir():
            raise SystemExit(f"Refusing to remove non-directory: {path}")
        shutil.rmtree(path)


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit("usage: prune-forge-mcp-package.py <site-packages>")
    site = Path(sys.argv[1]).resolve(strict=True)
    if not site.is_dir():
        raise SystemExit("Forge MCP site-packages path is not a directory")

    remove_tree(site / "ordax_studio")
    remove_tree(site / "ordax_device_agent")
    for name in REMOVED_MODULES:
        candidate = site / "ordax_dev_agent" / name
        if candidate.is_symlink():
            raise SystemExit(f"Refusing to remove symlink: {candidate}")
        if candidate.exists():
            if not candidate.is_file():
                raise SystemExit(f"Refusing to remove non-file: {candidate}")
            candidate.unlink()

    metadata_files = sorted(site.glob("*.dist-info/entry_points.txt"))
    for metadata in metadata_files:
        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str
        parser.read(metadata, encoding="utf-8")
        if parser.has_section("console_scripts"):
            for name in list(parser["console_scripts"]):
                if name != "forge-mcp":
                    parser.remove_option("console_scripts", name)
            if not parser.items("console_scripts"):
                parser.remove_section("console_scripts")
            with metadata.open("w", encoding="utf-8", newline="\n") as stream:
                parser.write(stream)

    for scripts in (site / "Scripts", site / "scripts", site / "bin"):
        if scripts.exists():
            remove_tree(scripts)

    if (site / "ordax_studio").exists() or (site / "ordax_device_agent").exists():
        raise SystemExit("Legacy app/daemon package leaked into Forge MCP")
    for name in REMOVED_MODULES:
        if (site / "ordax_dev_agent" / name).exists():
            raise SystemExit(f"Legacy remote/auth module leaked into Forge MCP: {name}")
    for metadata in metadata_files:
        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str
        parser.read(metadata, encoding="utf-8")
        if parser.has_section("console_scripts") and set(parser["console_scripts"]) != {"forge-mcp"}:
            raise SystemExit("Forge MCP package exposes a second console entrypoint")

    required = (
        "mcp_server.py", "actions.py", "config.py",
        "persistent_worker_generation.py", "product_action_scope.py",
    )
    if not all((site / "ordax_dev_agent" / name).is_file() for name in required):
        raise SystemExit("Forge MCP local Runtime capability modules are incomplete")
    print("FORGE_MCP_LOCAL_ONLY_PACKAGE=PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())