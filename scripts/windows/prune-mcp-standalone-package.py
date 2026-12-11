from __future__ import annotations

import configparser
import sys
from pathlib import Path

REMOVED_ENTRY_POINTS = frozenset({
    "ordax-mcp",
    "ordax-product-mcp",
    "ordax-device-mcp",
    "ordax-studio-mcp",
    "ordax-project-mcp",
    "ordax-connector-mcp",
    "ordax-studio",
    "ordax-dev",
})


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit("usage: prune-mcp-standalone-package.py <site-packages>")
    site = Path(sys.argv[1]).resolve(strict=True)
    if not site.is_dir():
        raise SystemExit("MCP site-packages path is not a directory")

    studio = site / "ordax_studio"
    if studio.exists():
        if studio.is_symlink() or not studio.is_dir():
            raise SystemExit("Refusing to remove unexpected ordax_studio package path")
        import shutil
        shutil.rmtree(studio)

    # The standalone Product MCP uses Blender/Unity discovery and process
    # helpers from this package, but its canonical actions are registered by
    # ordax_dev_agent. Keep the developer-only Unity utility server out of
    # this product profile; its source scripts remain available in DEV.
    bridge = site / "mcp_blender_unity"
    if bridge.is_symlink() or not bridge.is_dir():
        raise SystemExit("Required mcp_blender_unity helper package is missing or unsafe")
    legacy_server = bridge / "server.py"
    if legacy_server.exists() or legacy_server.is_symlink():
        if legacy_server.is_symlink() or not legacy_server.is_file():
            raise SystemExit("Refusing to remove unexpected mcp_blender_unity/server.py path")
        legacy_server.unlink()
    pycache = bridge / "__pycache__"
    if pycache.exists() or pycache.is_symlink():
        if pycache.is_symlink() or not pycache.is_dir():
            raise SystemExit("Refusing to inspect unexpected Blender/Unity bytecode directory")
        for cached_server in pycache.glob("server.*.pyc"):
            if cached_server.is_symlink() or not cached_server.is_file():
                raise SystemExit("Refusing to remove unexpected cached Blender/Unity server path")
            cached_server.unlink()
        try:
            pycache.rmdir()
        except OSError:
            pass

    metadata_files = sorted(site.glob("*.dist-info/entry_points.txt"))
    for metadata_file in metadata_files:
        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str
        parser.read(metadata_file, encoding="utf-8")
        if parser.has_section("console_scripts"):
            for name in REMOVED_ENTRY_POINTS:
                if parser.has_option("console_scripts", name):
                    parser.remove_option("console_scripts", name)
            if not parser.items("console_scripts"):
                parser.remove_section("console_scripts")
            with metadata_file.open("w", encoding="utf-8", newline="\n") as stream:
                parser.write(stream)

    for scripts_dir in (site / "Scripts", site / "scripts", site / "bin"):
        if not scripts_dir.is_dir():
            continue
        for name in REMOVED_ENTRY_POINTS:
            for candidate in scripts_dir.glob(name + "*"):
                if candidate.is_file() and not candidate.is_symlink():
                    candidate.unlink()

    if (site / "ordax_studio").exists():
        raise SystemExit("MCP package still contains ordax_studio")
    if (bridge / "server.py").exists() or (bridge / "server.py").is_symlink():
        raise SystemExit("MCP package still contains the retired Blender/Unity MCP server")
    if not all((bridge / name).is_file() for name in ("config.py", "process.py")):
        raise SystemExit("MCP package lost required shared Blender/Unity runtime helpers")
    for scripts_dir in (site / "Scripts", site / "scripts", site / "bin"):
        if not scripts_dir.is_dir():
            continue
        leaked = [
            candidate.name
            for name in REMOVED_ENTRY_POINTS
            for candidate in scripts_dir.glob(name + "*")
            if candidate.exists()
        ]
        if leaked:
            raise SystemExit(f"MCP package retains excluded executable wrappers: {sorted(leaked)}")
    for metadata_file in metadata_files:
        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str
        parser.read(metadata_file, encoding="utf-8")
        if parser.has_section("console_scripts"):
            leaked = REMOVED_ENTRY_POINTS.intersection(dict(parser.items("console_scripts")))
            if leaked:
                raise SystemExit(f"MCP package retains excluded entry points: {sorted(leaked)}")
    print("ORDAX_MCP_STANDALONE_PROFILE=PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
