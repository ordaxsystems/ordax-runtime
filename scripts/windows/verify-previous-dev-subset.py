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
_MAX_METADATA_BATCH = 128
_REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
_PYCACHE = re.compile(
    r"^(.*)\\__pycache__\\(.+)\\.cpython-[0-9]+\\.pyc$",
    re.IGNORECASE,
)


class ProofError(RuntimeError):
    """Stable proof failure without leaking local paths."""


def _path_metadata(path: str) -> os.stat_result:
    metadata = os.stat(path, follow_symlinks=False)
    if stat.S_ISLNK(metadata.st_mode) or (
        getattr(metadata, "st_file_attributes", 0) & _REPARSE
    ):
        raise ProofError("ORDAX_PREVIOUS_DEV_REPARSE_ENTRY")
    return metadata


def _regular_path(path: str) -> os.stat_result:
    metadata = _path_metadata(path)
    if not stat.S_ISREG(metadata.st_mode):
        raise ProofError("ORDAX_PREVIOUS_DEV_NON_REGULAR_ENTRY")
    return metadata


def _inspect_entry(entry) -> tuple[str, str, os.stat_result]:
    """Stat one scandir entry without following links or reparse points."""
    metadata = entry.stat(follow_symlinks=False)
    if stat.S_ISLNK(metadata.st_mode) or (
        getattr(metadata, "st_file_attributes", 0) & _REPARSE
    ):
        raise ProofError("ORDAX_PREVIOUS_DEV_REPARSE_ENTRY")
    if stat.S_ISDIR(metadata.st_mode):
        kind = "directory"
    elif stat.S_ISREG(metadata.st_mode):
        kind = "file"
    else:
        raise ProofError("ORDAX_PREVIOUS_DEV_NON_REGULAR_ENTRY")
    return entry.path, kind, metadata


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

    root_metadata = _path_metadata(previous_root)
    if not stat.S_ISDIR(root_metadata.st_mode):
        raise ProofError("ORDAX_PREVIOUS_DEV_ROOT_IDENTITY_UNVERIFIED")

    pairs: list[tuple[str, zipfile.ZipInfo, int]] = []
    has_runtime_python = False
    pending_directories = [os.path.abspath(previous_root)]

    # The prior verifier bounded hashing but still performed every metadata
    # lookup serially in os.walk. On the target Windows host, that serial stat
    # loop stalled on site-packages before hashing could even begin. Enumerate
    # one directory at a time and stat its entries with a strict worker/batch
    # ceiling; directory membership and all fail-closed checks remain exact.
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=_MAX_WORKERS
    ) as metadata_executor:
        while pending_directories:
            base = pending_directories.pop()
            with os.scandir(base) as iterator:
                entries = list(iterator)
                for offset in range(0, len(entries), _MAX_METADATA_BATCH):
                    batch = entries[offset : offset + _MAX_METADATA_BATCH]
                    futures = [
                        metadata_executor.submit(_inspect_entry, entry)
                        for entry in batch
                    ]
                    for future in concurrent.futures.as_completed(futures):
                        full_path, kind, metadata = future.result()
                        relative = os.path.relpath(
                            full_path, previous_root
                        ).replace(os.sep, "\\")
                        if (
                            not relative
                            or relative.startswith("..\\")
                            or ":" in relative
                        ):
                            raise ProofError(
                                "ORDAX_PREVIOUS_DEV_INVALID_LOCAL_PATH"
                            )

                        if kind == "directory":
                            if os.path.basename(full_path).casefold() != "__pycache__":
                                directory_key = (
                                    relative.rstrip("\\") + "\\"
                                ).casefold()
                                if directory_key not in expected_directories:
                                    raise ProofError(
                                        "ORDAX_PREVIOUS_DEV_FOREIGN_DIRECTORY"
                                    )
                            pending_directories.append(full_path)
                            continue

                        cache = _PYCACHE.fullmatch(relative)
                        if cache:
                            source = (
                                cache.group(1)
                                + "\\"
                                + cache.group(2)
                                + ".py"
                            ).casefold()
                            if source not in expected:
                                raise ProofError(
                                    "ORDAX_PREVIOUS_DEV_PYTHON_CACHE_SOURCE_MISSING"
                                )
                            continue

                        info = expected.get(relative.casefold())
                        if info is None:
                            raise ProofError(
                                "ORDAX_PREVIOUS_DEV_FOREIGN_FILE"
                            )
                        if metadata.st_size != info.file_size:
                            raise ProofError(
                                "ORDAX_PREVIOUS_DEV_FILE_SIZE_MISMATCH"
                            )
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
