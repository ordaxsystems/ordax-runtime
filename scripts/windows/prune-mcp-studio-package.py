from __future__ import annotations

import configparser
import sys
from pathlib import Path

REMOVED_ENTRY_POINTS = frozenset({
    "ordax-studio-mcp",
    "ordax-project-mcp",
    "ordax-studio",
    "ordax-dev",
})


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit("usage: prune-mcp-studio-package.py <site-packages>")
    site = Path(sys.argv[1]).resolve(strict=True)
    if not site.is_dir():
        raise SystemExit("MCP site-packages path is not a directory")

    studio = site / "ordax_studio"
    if studio.exists():
        if studio.is_symlink() or not studio.is_dir():
            raise SystemExit("Refusing to remove unexpected ordax_studio package path")
        import shutil
        shutil.rmtree(studio)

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
            raise SystemExit(f"MCP package retains Studio executable wrappers: {sorted(leaked)}")
    for metadata_file in metadata_files:
        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str
        parser.read(metadata_file, encoding="utf-8")
        if parser.has_section("console_scripts"):
            leaked = REMOVED_ENTRY_POINTS.intersection(dict(parser.items("console_scripts")))
            if leaked:
                raise SystemExit(f"MCP package retains Studio entry points: {sorted(leaked)}")
    print("ORDAX_MCP_STUDIO_PACKAGE_EXCLUDED=PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
