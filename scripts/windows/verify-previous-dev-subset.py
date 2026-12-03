#!/usr/bin/env python3
"""Verify that a surviving previous OrdaX MCP DEV tree is a ZIP subset.

This helper is read-only. The canonical PowerShell lifecycle retains sole
ownership of the upgrade journal, scheduler, directory moves and rollback.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import os
import re
import stat
import sys
import threading
import zipfile

_CHUNK_SIZE = 1024 * 1024
_MAX_WORKERS = 8
_REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
_PYCACHE = re.compile(
    r"^(.*)\\__pycache__\\(.+)\.cpython-[0-9]+\.pyc$",
    re.IGNORECASE,
)


class ProofError(RuntimeError):
    """Stable proof failure without leaking local paths."""


def _regular_path(path: str) -> os.stat_result:
    metadata = os.stat(path, follow_symlinks=False)
    if stat.S_ISLNK(metadata.st_mode) or (
        getattr(metadata, "st_file_attributes", 0) & _REPARSE
    ):
        raise ProofError("ORDAX_PREVIOUS_DEV_REPARSE_ENTRY")
    return metadata


def _archive_name(name: str) -> str:
    if "\\" in name or name.startswith("/") or ":" in name:
        raise ProofError("ORDAX_PREVIOUS_DEV_ARCHIVE_PATH_INVALID")
    parts = name.split("/")
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise ProofError("ORDAX_PREVIOUS_DEV_ARCHIVE_PATH_INVALID")
    return "\\".join(parts)


def _collect(previous_root: str, archive: zipfile.ZipFile):
    expected: dict[str, zipfile.ZipInfo] = {}
    expected_directories: set[str] = set()

    for info in archive.infolist():
        if info.is_dir():
            continue
        mode = info.external_attr >> 16
        if stat.S_ISLNK(mode):
            raise ProofError("ORDAX_PREVIOUS_DEV_ARCHIVE_SYMLINK")
        relative = _archive_name(info.filename)
        key = relative.casefold()
        if key in expected:
            raise ProofError("ORDAX_PREVIOUS_DEV_ARCHIVE_DUPLICATE_PATH")
        expected[key] = info
        parts = relative.split("\\")
        for index in range(1, len(parts)):
            expected_directories.add(
                ("\\".join(parts[:index]) + "\\").casefold()
            )

    if not os.path.isdir(previous_root):
        raise ProofError("ORDAX_PREVIOUS_DEV_ROOT_IDENTITY_UNVERIFIED")
    _regular_path(previous_root)

    pairs: list[tuple[str, zipfile.ZipInfo, int]] = []
    has_runtime_python = False

    for base, directories, filenames in os.walk(
        previous_root, topdown=True, followlinks=False
    ):
        for directory in directories:
            full_path = os.path.join(base, directory)
            _regular_path(full_path)
            if directory.casefold() == "__pycache__":
                continue
            relative = os.path.relpath(
                full_path, previous_root
            ).replace(os.sep, "\\")
            if (relative.rstrip("\\") + "\\").casefold() not in expected_directories:
                raise ProofError("ORDAX_PREVIOUS_DEV_FOREIGN_DIRECTORY")

        for filename in filenames:
            full_path = os.path.join(base, filename)
            metadata = _regular_path(full_path)
            relative = os.path.relpath(
                full_path, previous_root
            ).replace(os.sep, "\\")
            cache = _PYCACHE.fullmatch(relative)
            if cache:
                source = (
                    cache.group(1) + "\\" + cache.group(2) + ".py"
                ).casefold()
                if source not in expected:
                    raise ProofError(
                        "ORDAX_PREVIOUS_DEV_PYTHON_CACHE_SOURCE_MISSING"
                    )
                continue

            info = expected.get(relative.casefold())
            if info is None:
                raise ProofError("ORDAX_PREVIOUS_DEV_FOREIGN_FILE")
            if metadata.st_size != info.file_size:
                raise ProofError("ORDAX_PREVIOUS_DEV_FILE_SIZE_MISMATCH")
            if relative.casefold() == "runtime\\python.exe":
                has_runtime_python = True
            pairs.append((full_path, info, metadata.st_size))

    if len(pairs) < 10 or not has_runtime_python:
        raise ProofError("ORDAX_PREVIOUS_DEV_ARCHIVE_SUBSET_INCOMPLETE")
    return pairs, has_runtime_python


def _hash_file(path: str) -> bytes:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.digest()


def verify(previous_root: str, archive_path: str) -> dict[str, object]:
    root = os.path.abspath(previous_root)
    archive = zipfile.ZipFile(archive_path, "r")
    try:
        pairs, has_runtime_python = _collect(root, archive)
        archive_lock = threading.Lock()

        def compare(item: tuple[str, zipfile.ZipInfo, int]) -> int:
            path, info, expected_size = item
            if _regular_path(path).st_size != expected_size:
                raise ProofError("ORDAX_PREVIOUS_DEV_FILE_SIZE_MISMATCH")
            local_digest = _hash_file(path)
            zip_digest = hashlib.sha256()
            # ZipFile serializes access to its shared central-directory handle;
            # the actual local and decompression hashing stays parallel.
            with archive_lock:
                member = archive.open(info, "r")
            with member:
                for chunk in iter(lambda: member.read(_CHUNK_SIZE), b""):
                    zip_digest.update(chunk)
            if local_digest != zip_digest.digest():
                raise ProofError("ORDAX_PREVIOUS_DEV_FILE_HASH_MISMATCH")
            return expected_size

        total_bytes = 0
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=_MAX_WORKERS
        ) as executor:
            for size in executor.map(compare, pairs):
                total_bytes += size

        return {
            "matchedFiles": len(pairs),
            "totalBytes": total_bytes,
            "runtimePython": has_runtime_python,
        }
    finally:
        archive.close()


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("USAGE: verify-previous-dev-subset.py ROOT ARCHIVE", file=sys.stderr)
        return 64
    try:
        result = verify(argv[1], argv[2])
    except ProofError as error:
        print(str(error), file=sys.stderr)
        return 3
    except (OSError, RuntimeError, zipfile.BadZipFile) as error:
        print(
            "ORDAX_PREVIOUS_DEV_PROOF_IO_ERROR=" + type(error).__name__,
            file=sys.stderr,
        )
        return 4
    print(__import__("json").dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
