"""Device-scoped filesystem capabilities with local computer-access policy.

These actions intentionally complement project-scoped workspace tools. Remote callers
still require per-action Product grants, while the local policy decides which parts of
this computer can ever be reached through the device boundary.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
from collections import deque
from fnmatch import fnmatchcase
import shutil
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import ActionResult
from .product_action_scope import DEVICE_BLENDER_ACTIONS
from .product_update import installed_windows_product
from .computer_activity import current_product_execution_provenance


_MAX_TEXT_BYTES = 8 * 1024 * 1024
_MAX_INLINE_BYTES = 512 * 1024
_MAX_WRITE_BYTES = 8 * 1024 * 1024
_MAX_LIST_ENTRIES = 5000
_MAX_SEARCH_RESULTS = 500

_SKIP_SEARCH_DIRS = frozenset(
    {
        ".git",
        ".svn",
        ".hg",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".venv",
        "venv",
        "node_modules",
        "site-packages",
        "AppData",
        "$Recycle.Bin",
        "System Volume Information",
    }
)


@dataclass(frozen=True)
class ComputerAccessPolicy:
    enabled: bool
    full_access: bool
    full_filesystem: bool
    allowed_roots: tuple[Path, ...]
    allowed_applications: tuple[str, ...]
    # Runtime-owned authority is independent of user folder/app allowlists.
    protected_roots: tuple[Path, ...] = ()
    relative_paths_base: str | None = None

    def application_allowed(self, executable: Path) -> bool:
        if self.full_access:
            return True
        full_key = os.path.normcase(str(executable.resolve()))
        return full_key in self.allowed_applications

    def public(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "full_access": self.full_access,
            "full_filesystem": self.full_filesystem,
            "allowed_roots": [str(root) for root in self.allowed_roots],
            "allowed_applications": list(self.allowed_applications),
            "relative_paths_base": (self.relative_paths_base if self.relative_paths_base is not None
                                    else str(Path.home().resolve())),
            # Non-secret effective boundary flags, safe for authenticated status.
            "screen_content_redaction": False,
            "clipboard_content_redaction": False,
        }


def _bool_env(name: str) -> bool | None:
    raw = os.environ.get(name)
    if raw is None:
        return None
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean")


def _settings_revision(path: Path) -> str:
    if not path.is_file():
        return "missing"
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_agent_settings(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    loaded = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(loaded, dict):
        raise ValueError("agent settings must be a JSON object")
    return loaded


def _atomic_agent_settings_write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    encoded = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        with temp.open("wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass


def _agent_settings_lock(path: Path, *, timeout_seconds: float = 3.0) -> tuple[int, Path]:
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(f".{path.name}.lock")
    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"{os.getpid()}\n".encode("ascii"))
            return fd, lock_path
        except FileExistsError:
            if time.monotonic() >= deadline:
                raise TimeoutError("computer access settings are busy; retry")
            time.sleep(0.05)


def _release_agent_settings_lock(fd: int, lock_path: Path) -> None:
    try:
        os.close(fd)
    finally:
        try:
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass


def _normalize_allowed_roots(raw_roots: Any) -> list[Path]:
    if (
        not isinstance(raw_roots, list)
        or len(raw_roots) > 32
        or not all(isinstance(item, str) and item.strip() for item in raw_roots)
    ):
        raise ValueError("computer_access.allowed_roots must be a list of at most 32 paths")

    roots: list[Path] = []
    seen: set[str] = set()
    for raw in raw_roots:
        root = Path(raw).expanduser()
        if not root.is_absolute():
            raise ValueError(f"computer access root must be absolute: {raw}")
        resolved = root.resolve()
        key = os.path.normcase(str(resolved))
        if key not in seen:
            seen.add(key)
            roots.append(resolved)
    return roots


def _normalize_allowed_applications(raw_applications: Any) -> list[str]:
    if (
        not isinstance(raw_applications, list)
        or len(raw_applications) > 64
        or not all(
            isinstance(item, str) and item.strip() and len(item.strip()) <= 512
            for item in raw_applications
        )
    ):
        raise ValueError(
            "computer_access.allowed_applications must be a list of at most 64 non-empty strings up to 512 characters"
        )

    applications: list[str] = []
    seen_applications: set[str] = set()
    for raw in raw_applications:
        value = raw.strip()
        candidate = Path(value).expanduser()
        if candidate.is_absolute():
            key = os.path.normcase(str(candidate.resolve()))
        else:
            if Path(value).name != value or Path(value).suffix.lower() != ".exe":
                raise ValueError(
                    "computer access applications must be absolute executable paths or .exe basenames"
                )
            resolved_application = shutil.which(value)
            if not resolved_application:
                raise ValueError(f"allowlisted application was not found on PATH: {value}")
            key = os.path.normcase(str(Path(resolved_application).resolve()))
        if key not in seen_applications:
            seen_applications.add(key)
            applications.append(key)
    return applications


def _environment_management() -> dict[str, bool]:
    return {
        "enabled": "ORDAX_COMPUTER_ACCESS_ENABLED" in os.environ,
        "full_access": "ORDAX_COMPUTER_FULL_ACCESS" in os.environ,
        "full_filesystem": "ORDAX_COMPUTER_FULL_FILESYSTEM" in os.environ,
        "allowed_roots": "ORDAX_COMPUTER_ALLOWED_ROOTS" in os.environ,
        "allowed_applications": "ORDAX_COMPUTER_ALLOWED_APPLICATIONS" in os.environ,
    }


def load_computer_access_policy(config) -> ComputerAccessPolicy:
    protected_roots = (
        config.state_dir.resolve(),
        config.agent_repo_path.resolve(),
        Path(__file__).resolve().parents[1],
        *(root.resolve() for root in getattr(config, "protected_roots", ())),
    )
    # The Desktop OS policy belongs to Native Settings/Permissions, NOT to
    # the auxiliary Windows Runtime, its HOME defaults or inherited env vars.
    # Until a verified Native policy port exists, report unavailable/denied.
    source = getattr(config, "computer_access_source", "windows-local")
    if source == "native-unbound":
        return ComputerAccessPolicy(
            enabled=False, full_access=False, full_filesystem=False,
            allowed_roots=(), allowed_applications=(),
            protected_roots=protected_roots, relative_paths_base="",
        )
    # DEV Desktop uses the same typed Windows executor and local access
    # policy implementation as the independent Windows device. Its state,
    # local policy and remote grants stay under its OWN Product device ID.
    # The verified OS Supervisor is the only authority that may select this
    # source; it is never parsed from incoming MCP requests or settings.
    if source not in {"windows-local", "native-windows-dev"}:
        raise ValueError("Unknown computer access policy authority")

    # The Product Gateway binds this context only after Platform has verified
    # the OAuth client, account-owned device, active connection grant and audit
    # receipt. A device-scoped request (space_id=None) for this exact Runtime
    # device is the single remote computer-access authority: no second local
    # Full Access toggle, folder allowlist, app allowlist or Owner Dev grant.
    # Project-scoped calls and local-only calls retain the local policy below.
    product = current_product_execution_provenance()
    configured_device_id = str(getattr(config, "device_id", "") or "").strip()
    if (
        product is not None
        and product.space_id is None
        and configured_device_id
        and product.device_id.lower() == configured_device_id.lower()
        and product.request_id
        and product.subject_id
        and product.grant_id
    ):
        # Keep OS-owned roots, process identity and Windows/UAC protections.
        # The active Product dispatch, not a per-machine permission screen,
        # supplies the remote access decision.
        environment_enabled = _bool_env("ORDAX_COMPUTER_ACCESS_ENABLED")
        return ComputerAccessPolicy(
            enabled=environment_enabled is not False,
            full_access=True,
            full_filesystem=True,
            allowed_roots=(),
            allowed_applications=(),
            protected_roots=protected_roots,
        )

    settings_path = config.state_dir / "agent-settings.json"
    settings = _load_agent_settings(settings_path)

    section = settings.get("computer_access", {})
    if section is None:
        section = {}
    if not isinstance(section, dict):
        raise ValueError("computer_access must be an object")

    enabled = section.get("enabled", True)
    full_access = section.get("full_access", False)
    full_filesystem = section.get("full_filesystem", False)
    if not isinstance(enabled, bool):
        raise ValueError("computer_access.enabled must be boolean")
    if not isinstance(full_access, bool):
        raise ValueError("computer_access.full_access must be boolean")
    if not isinstance(full_filesystem, bool):
        raise ValueError("computer_access.full_filesystem must be boolean")

    env_enabled = _bool_env("ORDAX_COMPUTER_ACCESS_ENABLED")
    env_full_access = _bool_env("ORDAX_COMPUTER_FULL_ACCESS")
    env_full = _bool_env("ORDAX_COMPUTER_FULL_FILESYSTEM")
    if env_enabled is not None:
        enabled = env_enabled
    if env_full_access is not None:
        full_access = env_full_access
    if env_full is not None:
        full_filesystem = env_full

    raw_roots = section.get("allowed_roots")
    env_roots = os.environ.get("ORDAX_COMPUTER_ALLOWED_ROOTS")
    if env_roots is not None:
        raw_roots = [item for item in env_roots.split(os.pathsep) if item.strip()]
    if raw_roots is None:
        raw_roots = [str(Path.home())]
    roots = _normalize_allowed_roots(raw_roots)

    if enabled and not full_access and not full_filesystem and not roots:
        raise ValueError(
            "computer access needs at least one allowed root unless full_access=true or full_filesystem=true"
        )

    raw_applications = section.get("allowed_applications")
    env_applications = os.environ.get("ORDAX_COMPUTER_ALLOWED_APPLICATIONS")
    if env_applications is not None:
        raw_applications = [
            item for item in env_applications.split(os.pathsep) if item.strip()
        ]
    if raw_applications is None:
        raw_applications = []
    applications = _normalize_allowed_applications(raw_applications)

    return ComputerAccessPolicy(
        enabled=enabled,
        full_access=full_access,
        full_filesystem=full_filesystem,
        allowed_roots=tuple(roots),
        allowed_applications=tuple(applications),
        protected_roots=protected_roots,
    )


def _host_administrative_status() -> dict[str, Any]:
    """Observe the actual Windows process token, without requesting elevation."""
    if sys.platform != "win32":
        return {"windows_administrator": None, "state": "not_applicable"}
    try:
        elevated = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return {"windows_administrator": None, "state": "unverified"}
    return {
        "windows_administrator": elevated,
        "state": "administrator" if elevated else "limited",
    }


def computer_access_management_status(config) -> dict[str, Any]:
    settings_path = config.state_dir / "agent-settings.json"
    policy = load_computer_access_policy(config)
    managed = _environment_management()
    return {
        **policy.public(),
        "host_administrative_status": _host_administrative_status(),
        "revision": _settings_revision(settings_path),
        "managed_by_environment": managed,
        "settings_path": str(settings_path),
    }


def update_computer_access_policy(config, payload: dict[str, Any]) -> dict[str, Any]:
    if getattr(config, "computer_access_source", "windows-local") != "windows-local":
        raise PermissionError("Computer access policy belongs to OS Native Settings/Permissions")
    settings_path = config.state_dir / "agent-settings.json"
    lock_fd, lock_path = _agent_settings_lock(settings_path)
    try:
        return _update_computer_access_policy_locked(config, payload)
    finally:
        _release_agent_settings_lock(lock_fd, lock_path)


def _update_computer_access_policy_locked(config, payload: dict[str, Any]) -> dict[str, Any]:
    allowed = {
        "enabled",
        "full_access",
        "full_filesystem",
        "allowed_roots",
        "allowed_applications",
        "expected_revision",
    }
    unsupported = sorted(set(payload) - allowed)
    if unsupported:
        raise ValueError("unsupported computer access field(s): " + ", ".join(unsupported))

    settings_path = config.state_dir / "agent-settings.json"
    expected_revision = str(payload.get("expected_revision") or "").strip()
    if not expected_revision:
        raise ValueError("expected_revision is required")
    current_revision = _settings_revision(settings_path)
    if expected_revision != current_revision:
        raise ValueError("computer access settings changed; reload before saving")

    settings = _load_agent_settings(settings_path)
    current_section = settings.get("computer_access", {})
    if current_section is None:
        current_section = {}
    if not isinstance(current_section, dict):
        raise ValueError("computer_access must be an object")
    section = dict(current_section)
    effective_before = load_computer_access_policy(config)
    managed = _environment_management()

    enabled = effective_before.enabled
    if not managed["enabled"]:
        candidate = payload.get("enabled", current_section.get("enabled", True))
        if not isinstance(candidate, bool):
            raise ValueError("computer_access.enabled must be boolean")
        enabled = candidate
        section["enabled"] = candidate

    full_access = effective_before.full_access
    if not managed["full_access"]:
        candidate = payload.get(
            "full_access", current_section.get("full_access", False)
        )
        if not isinstance(candidate, bool):
            raise ValueError("computer_access.full_access must be boolean")
        full_access = candidate
        section["full_access"] = candidate

    full_filesystem = effective_before.full_filesystem
    if not managed["full_filesystem"]:
        candidate = payload.get(
            "full_filesystem", current_section.get("full_filesystem", False)
        )
        if not isinstance(candidate, bool):
            raise ValueError("computer_access.full_filesystem must be boolean")
        full_filesystem = candidate
        section["full_filesystem"] = candidate

    roots = list(effective_before.allowed_roots)
    if not managed["allowed_roots"]:
        raw_roots = payload.get(
            "allowed_roots", current_section.get("allowed_roots", [str(Path.home())])
        )
        roots = _normalize_allowed_roots(raw_roots)
        section["allowed_roots"] = [str(root) for root in roots]

    applications = list(effective_before.allowed_applications)
    if not managed["allowed_applications"]:
        raw_applications = payload.get(
            "allowed_applications", current_section.get("allowed_applications", [])
        )
        applications = _normalize_allowed_applications(raw_applications)
        section["allowed_applications"] = applications

    if enabled and not full_access and not full_filesystem and not roots:
        raise ValueError(
            "computer access needs at least one allowed root unless full_access=true or full_filesystem=true"
        )

    settings["computer_access"] = section
    _atomic_agent_settings_write(settings_path, settings)
    result = computer_access_management_status(config)
    result["ignored_environment_managed_fields"] = sorted(
        field for field, is_managed in managed.items() if is_managed and field in payload
    )
    return result


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _bounded_int(
    value: Any,
    *,
    default: int,
    minimum: int,
    maximum: int,
    name: str,
) -> int:
    try:
        parsed = int(default if value is None else value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{name} must be an integer") from error
    if not minimum <= parsed <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return parsed


def _path_allowed(path: Path, policy: ComputerAccessPolicy) -> bool:
    if any(path.is_relative_to(root) for root in policy.protected_roots):
        return False
    if policy.full_access or policy.full_filesystem:
        return True
    for root in policy.allowed_roots:
        try:
            path.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def _readable_installed_product_manifest(
    candidate: Path, resolved: Path, policy: ComputerAccessPolicy,
) -> bool:
    """Permit only read-only version inspection from canonical Windows install.

    Runtime state, credentials, binaries, symlinks, alternate files and writes
    remain protected. The installed product registry and fixed per-user install
    root are independent of the MCP caller's path or tool arguments.
    """
    if not (policy.enabled and policy.full_access and policy.full_filesystem):
        return False
    if candidate.name.lower() != "product-manifest.json":
        return False
    local_appdata = os.environ.get("LOCALAPPDATA")
    if not local_appdata:
        return False
    try:
        canonical_install = (Path(local_appdata) / "Programs" / "ORDAX").resolve(strict=False)
        installed = installed_windows_product()
        registered_install = Path(installed["installLocation"]).resolve(strict=False)
        manifest = registered_install / "product-manifest.json"
        # No aliases, junctions, symlinks or arbitrary installation roots.
        if canonical_install != registered_install:
            return False
        # Windows expands an existing 8.3 alias (RUNNER~1) in resolve().
        # Compare canonical parent and final file identities, not the raw
        # spelling; a same-named link outside the install root still fails.
        if candidate.parent.resolve(strict=False) != registered_install or resolved != manifest:
            return False
        if candidate.is_symlink() or manifest.is_symlink() or not manifest.is_file():
            return False
    except (OSError, ValueError, KeyError, RuntimeError):
        return False
    return True


class ComputerFilesystemActions:
    def _computer_access_policy(self) -> ComputerAccessPolicy:
        return load_computer_access_policy(self.config)

    def _computer_path(
        self,
        raw: Any,
        *,
        must_exist: bool,
        mutating: bool = False,
        follow_final_symlink: bool = True,
        read_public_product_manifest: bool = False,
    ) -> tuple[Path, ComputerAccessPolicy]:
        if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
            raise ValueError("path is required")
        if len(raw) > 32768:
            raise ValueError("path is too long")

        policy = self._computer_access_policy()
        if not policy.enabled:
            raise PermissionError("computer access is disabled in local ORDAX settings")

        candidate = Path(raw.strip()).expanduser()
        if not candidate.is_absolute():
            candidate = Path.home() / candidate
        resolved = candidate.resolve(strict=False)
        public_manifest_read = (
            read_public_product_manifest
            and not mutating
            and _readable_installed_product_manifest(candidate, resolved, policy)
        )
        if any(
            resolved.is_relative_to(root) or (mutating and root.is_relative_to(resolved))
            for root in policy.protected_roots
        ) and not public_manifest_read:
            raise PermissionError("Runtime state and executable sources are protected; use owner settings or the Runtime updater")
        if not public_manifest_read and not _path_allowed(resolved, policy):
            raise PermissionError("path is outside local ORDAX computer access roots")
        if must_exist and not resolved.exists() and (follow_final_symlink or not candidate.is_symlink()):
            raise FileNotFoundError(resolved)
        # Move/remove address the link itself, after validating its target.
        if not follow_final_symlink and candidate.is_symlink():
            return candidate.parent.resolve() / candidate.name, policy
        return resolved, policy

    @staticmethod
    def _is_policy_root(path: Path, policy: ComputerAccessPolicy) -> bool:
        if policy.full_access or policy.full_filesystem:
            anchor = Path(path.anchor).resolve(strict=False) if path.anchor else None
            return bool(anchor and path == anchor)
        return any(path == root for root in policy.allowed_roots)

    def computer_access_status(self, payload: dict[str, Any]) -> ActionResult:
        if payload:
            return ActionResult(False, "computer.access_status does not accept fields")
        policy = self._computer_access_policy()
        from . import __version__

        status = policy.public()
        status["host_administrative_status"] = _host_administrative_status()
        # Execution capability presence is distinct from authorization: remote
        # Owner grants are still resolved by the canonical Control Plane.
        device_actions = (
            "computer.terminal_exec",
            "computer.process_start",
            "computer.process_status",
            "computer.process_list",
            "computer.process_logs",
            "computer.process_write_stdin",
            "computer.process_stop",
        )
        registered = getattr(self, "_actions", {})
        # The final registry already applies host/Native adapter boundaries;
        # deriving implementation truth from it avoids both under-reporting
        # filesystem/GUI actions and advertising host-only actions on Native.
        registered_computer_actions = sorted(
            name for name in registered if name.startswith("computer.")
        )
        device_terminal_process_actions = [
            name for name in device_actions if name in registered
        ]
        execution_mode_definitions: dict[str, dict[str, Any]] = {}

        def classify(actions: tuple[str, ...], mode: str, **details: Any) -> None:
            for action in actions:
                if action in registered:
                    execution_mode_definitions[action] = {
                        "mode": mode,
                        **details,
                    }

        classify((
            "computer.access_status",
            "computer.activity_status",
            "computer.directory_create",
            "computer.directory_list",
            "computer.file_stat",
            "computer.path_move",
            "computer.path_remove",
            "computer.process_list",
            "computer.process_logs",
            "computer.process_start",
            "computer.process_status",
            "computer.process_stop",
            "computer.process_write_stdin",
            "computer.processes",
            "computer.search",
            "computer.system_metrics",
            "computer.terminal_exec",
            "computer.terminate_process",
            "computer.text_patch",
            "computer.text_read",
            "computer.text_read_batch",
            "computer.text_write",
            "computer.transfer_abort",
            "computer.transfer_begin",
            "computer.transfer_chunk",
            "computer.transfer_commit",
            "computer.transfer_status",
        ), "headless")
        classify((
            "computer.active_window",
            "computer.clipboard_read",
            "computer.screen_info",
            "computer.screenshot",
            "computer.windows",
        ), "background", input_scope="observe_only")
        classify((
            "computer.click",
            "computer.clipboard_write",
            "computer.drag",
            "computer.focus_window",
            "computer.hotkey",
            "computer.launch_app",
            "computer.mouse_move",
            "computer.scroll",
        ), "foreground_only", requires_explicit_user_consent=True)
        if "computer.type" in registered:
            execution_mode_definitions["computer.type"] = {
                "mode": "background",
                "target_scope": "verified_win32_edit",
                "fallback": "none",
            }

        classify(tuple(sorted(DEVICE_BLENDER_ACTIONS)), "background", target_scope="managed_blender_session")

        execution_mode_unclassified_actions = sorted(
            set(registered_computer_actions) - set(execution_mode_definitions)
        )

        status["runtime_capabilities"] = {
            "agent_version": __version__,
            # "implemented" means locally executable by this Runtime registry.
            # Remote routing/grants remain separate Platform authorities.
            "implemented_actions": registered_computer_actions,
            "implemented_action_count": len(registered_computer_actions),
            # Preserve the formerly overloaded seven-action subset under a
            # precise name for consumers that only care about terminal/process.
            "device_terminal_process_actions": device_terminal_process_actions,
            "registered_computer_actions": registered_computer_actions,
            "registered_computer_action_count": len(registered_computer_actions),
            "remote_routing_evaluated": False,
            "execution_modes": execution_mode_definitions,
            "execution_mode_unclassified_actions": execution_mode_unclassified_actions,
        }
        return ActionResult(True, "computer access policy ready", status)

    def computer_file_stat(self, payload: dict[str, Any]) -> ActionResult:
        path, _ = self._computer_path(payload.get("path"), must_exist=True, read_public_product_manifest=True)
        stat = path.stat()
        data: dict[str, Any] = {
            "path": str(path),
            "name": path.name or str(path),
            "kind": "directory" if path.is_dir() else "file" if path.is_file() else "other",
            "size_bytes": stat.st_size,
            "modified_at_ns": stat.st_mtime_ns,
        }
        if path.is_file() and stat.st_size <= _MAX_TEXT_BYTES:
            try:
                data["sha256"] = _sha256(path.read_bytes())
            except OSError:
                pass
        return ActionResult(True, "computer path inspected", data)

    def computer_directory_list(self, payload: dict[str, Any]) -> ActionResult:
        path, policy = self._computer_path(payload.get("path"), must_exist=True)
        if not path.is_dir():
            return ActionResult(False, "path is not a directory")

        max_depth = _bounded_int(
            payload.get("max_depth"),
            default=2,
            minimum=1,
            maximum=12,
            name="max_depth",
        )
        max_entries = _bounded_int(
            payload.get("max_entries"),
            default=500,
            minimum=1,
            maximum=_MAX_LIST_ENTRIES,
            name="max_entries",
        )
        include_hidden = bool(payload.get("include_hidden", False))
        entries: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        queue: list[tuple[Path, int]] = [(path, 0)]

        while queue and len(entries) < max_entries:
            directory, depth = queue.pop(0)
            if depth >= max_depth:
                continue
            try:
                children = sorted(
                    directory.iterdir(),
                    key=lambda item: (not item.is_dir(), item.name.casefold()),
                )
            except OSError as error:
                errors.append({"path": str(directory), "error": str(error)[:500]})
                continue

            for child in children:
                if not include_hidden and child.name.startswith("."):
                    continue
                try:
                    resolved = child.resolve(strict=False)
                except OSError:
                    resolved = child.absolute()
                allowed = _path_allowed(resolved, policy)
                kind = "directory" if child.is_dir() else "file" if child.is_file() else "other"
                item: dict[str, Any] = {
                    "path": str(child),
                    "name": child.name,
                    "kind": kind,
                    "depth": depth + 1,
                    "allowed": allowed,
                }
                try:
                    stat = child.stat()
                    item["size_bytes"] = stat.st_size
                    item["modified_at_ns"] = stat.st_mtime_ns
                except OSError:
                    pass
                entries.append(item)
                if len(entries) >= max_entries:
                    break
                if allowed and kind == "directory" and not child.is_symlink():
                    queue.append((resolved, depth + 1))

        return ActionResult(
            True,
            "computer directory listed",
            {
                "path": str(path),
                "max_depth": max_depth,
                "max_entries": max_entries,
                "truncated": len(entries) >= max_entries,
                "entries": entries,
                "errors": errors[:100],
            },
        )

    def computer_text_read(self, payload: dict[str, Any]) -> ActionResult:
        path, _ = self._computer_path(payload.get("path"), must_exist=True, read_public_product_manifest=True)
        if not path.is_file():
            return ActionResult(False, "path is not a file")
        size = path.stat().st_size
        if size > _MAX_TEXT_BYTES:
            return ActionResult(
                False,
                f"file is too large for text inspection: {size} > {_MAX_TEXT_BYTES}",
                {"path": str(path), "size_bytes": size},
            )
        raw = path.read_bytes()
        format_details: dict[str, Any] = {}
        if path.suffix.lower() in {".docx", ".xlsx"}:
            if "page_start" in payload or "page_end" in payload:
                return ActionResult(False, "page_start and page_end apply only to PDFs")
            # Lazy import: no Office XML/ZIP work or third-party dependency at
            # Runtime startup. Scope checks above apply before archive opening.
            from .office_text import OfficeDocumentError, extract_office_text
            try:
                content, format_details = extract_office_text(
                    raw, path.suffix.lower(),
                    sheet=payload.get("sheet"),
                    cell_range=payload.get("cell_range"),
                )
            except OfficeDocumentError as error:
                return ActionResult(False, str(error), {"error_code": "office_text_unavailable"})
        elif path.suffix.lower() == ".pdf":
            if "sheet" in payload or "cell_range" in payload:
                return ActionResult(False, "sheet and cell_range apply only to Excel files")
            from .pdf_text import PdfTextError, extract_pdf_text
            try:
                content, format_details = extract_pdf_text(
                    raw, page_start=payload.get("page_start", 1),
                    page_end=payload.get("page_end"),
                )
            except PdfTextError as error:
                return ActionResult(False, str(error), {"error_code": "pdf_text_unavailable"})
        else:
            if "sheet" in payload or "cell_range" in payload:
                return ActionResult(False, "sheet and cell_range apply only to Excel files")
            if "page_start" in payload or "page_end" in payload:
                return ActionResult(False, "page_start and page_end apply only to PDFs")
            try:
                content = raw.decode("utf-8-sig")
            except UnicodeDecodeError as error:
                return ActionResult(False, f"file is not valid UTF-8 text: {error}")

        start_line = _bounded_int(
            payload.get("start_line"),
            default=1,
            minimum=1,
            maximum=2_000_000,
            name="start_line",
        )
        end_value = payload.get("end_line")
        end_line = None
        if end_value is not None:
            end_line = _bounded_int(
                end_value,
                default=start_line,
                minimum=start_line,
                maximum=2_000_000,
                name="end_line",
            )
        lines = content.splitlines(keepends=True)
        selected = "".join(lines[start_line - 1 : end_line])
        if len(selected.encode("utf-8")) > _MAX_INLINE_BYTES:
            return ActionResult(
                False,
                "selected text range is too large; request a smaller line range",
                {
                    "path": str(path),
                    "sha256": _sha256(raw),
                    "line_count": len(lines),
                    "max_inline_bytes": _MAX_INLINE_BYTES,
                },
            )
        return ActionResult(
            True,
            "computer text ready",
            {
                "path": str(path),
                "size_bytes": len(raw),
                "sha256": _sha256(raw),
                "line_count": len(lines),
                "start_line": start_line,
                "end_line": min(end_line or len(lines), len(lines)),
                "content": selected,
                **format_details,
            },
        )

    def computer_text_read_batch(self, payload: dict[str, Any]) -> ActionResult:
        paths = payload.get("paths")
        if not isinstance(paths, list) or not paths or len(paths) > 16:
            return ActionResult(False, "paths must be a non-empty list with at most 16 entries")
        try:
            max_total_bytes = int(payload.get("max_total_bytes", 393216))
        except (TypeError, ValueError):
            return ActionResult(False, "max_total_bytes must be an integer")
        if not 65536 <= max_total_bytes <= 786432:
            return ActionResult(False, "max_total_bytes must be between 65536 and 786432")

        files: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        total_bytes = 0
        for raw in paths:
            if not isinstance(raw, str) or not raw.strip():
                errors.append({"path": str(raw), "error": "path must be a non-empty string"})
                continue
            try:
                result = self.computer_text_read({"path": raw})
            except Exception as error:  # one bad path never kills the batch
                errors.append({"path": raw, "error": str(error)})
                continue
            if not result.ok:
                errors.append({"path": raw, "error": result.summary})
                continue
            size = int(result.data.get("size_bytes") or 0)
            if total_bytes + size > max_total_bytes:
                errors.append({"path": raw, "error": "batch context byte limit reached"})
                break
            files.append(result.data)
            total_bytes += size
        return ActionResult(True, "computer text batch ready", {
            "file_count": len(files),
            "total_bytes": total_bytes,
            "max_total_bytes": max_total_bytes,
            "files": files,
            "errors": errors,
        })

    def computer_text_write(self, payload: dict[str, Any]) -> ActionResult:
        path, _ = self._computer_path(payload.get("path"), must_exist=False, mutating=True)
        content = payload.get("content")
        if not isinstance(content, str):
            return ActionResult(False, "content must be a string")
        encoded = content.encode("utf-8")
        if len(encoded) > _MAX_WRITE_BYTES:
            return ActionResult(False, f"content exceeds {_MAX_WRITE_BYTES} bytes")

        if path.exists() and not path.is_file():
            return ActionResult(False, "path exists and is not a file")
        exists = path.is_file()
        current = path.read_bytes() if exists else None
        current_sha = _sha256(current) if current is not None else None
        expected = str(payload.get("expected_sha256") or "").strip().lower()
        create = bool(payload.get("create", False))

        if exists:
            if not expected:
                return ActionResult(
                    False,
                    "expected_sha256 is required when replacing an existing file",
                    {"path": str(path), "current_sha256": current_sha},
                )
            if expected != current_sha:
                return ActionResult(
                    False,
                    "file changed since it was read; refusing stale overwrite",
                    {
                        "path": str(path),
                        "expected_sha256": expected,
                        "current_sha256": current_sha,
                    },
                )
        elif not create:
            return ActionResult(False, "file does not exist; set create=true to create it")

        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(f".{path.name}.ordax-{uuid.uuid4().hex}.tmp")
        try:
            temp.write_bytes(encoded)
            if temp.read_bytes() != encoded:
                raise OSError("temporary write verification failed")
            os.replace(temp, path)
        finally:
            try:
                temp.unlink()
            except FileNotFoundError:
                pass

        return ActionResult(
            True,
            "computer text written",
            {
                "path": str(path),
                "created": not exists,
                "size_bytes": len(encoded),
                "sha256": _sha256(encoded),
                "previous_sha256": current_sha,
            },
        )

    def computer_text_patch(self, payload: dict[str, Any]) -> ActionResult:
        path, _ = self._computer_path(payload.get("path"), must_exist=True, mutating=True)
        if not path.is_file():
            return ActionResult(False, "path is not a file")
        raw = path.read_bytes()
        if len(raw) > _MAX_TEXT_BYTES:
            return ActionResult(False, f"file exceeds {_MAX_TEXT_BYTES} bytes")
        expected = str(payload.get("expected_sha256") or "").strip().lower()
        current_sha = _sha256(raw)
        if not expected or expected != current_sha:
            return ActionResult(
                False,
                "expected_sha256 is required and must match current file",
                {"path": str(path), "current_sha256": current_sha},
            )
        try:
            content = raw.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            return ActionResult(False, f"file is not valid UTF-8 text: {error}")

        replacements = payload.get("replacements")
        if (
            not isinstance(replacements, list)
            or not replacements
            or len(replacements) > 100
        ):
            return ActionResult(False, "replacements must contain 1..100 entries")

        # A Windows CRLF checkout is semantically identical to the LF fragments
        # produced by text tools. Normalize only homogeneous files, keeping
        # mixed-EOL files on strict exact-match semantics.
        without_crlf = content.replace("\r\n", "")
        if "\r\n" in content and "\n" not in without_crlf and "\r" not in without_crlf:
            newline = "\r\n"
            updated = content.replace("\r\n", "\n")
        elif "\r" not in content:
            newline = "\n"
            updated = content
        else:
            newline = None
            updated = content
        counts: list[int] = []
        for item in replacements:
            if not isinstance(item, dict):
                return ActionResult(False, "replacement entries must be objects")
            old = item.get("old")
            new = item.get("new")
            expected_count = item.get("expected_count", 1)
            if not isinstance(old, str) or not old:
                return ActionResult(False, "replacement old must be a non-empty string")
            if not isinstance(new, str):
                return ActionResult(False, "replacement new must be a string")
            if newline is not None:
                old = old.replace("\r\n", "\n")
                new = new.replace("\r\n", "\n")
            count = updated.count(old)
            if not isinstance(expected_count, int) or expected_count < 1 or expected_count > 10000:
                return ActionResult(False, "expected_count must be an integer between 1 and 10000")
            if count != expected_count:
                return ActionResult(
                    False,
                    f"replacement match count differs: expected {expected_count}, found {count}",
                    {"path": str(path), "current_sha256": current_sha},
                )
            updated = updated.replace(old, new)
            counts.append(count)

        if newline == "\r\n":
            updated = updated.replace("\n", "\r\n")
        # decode("utf-8-sig") strips a BOM. Reapply it explicitly so the patch
        # preserves the on-disk encoding signature and SHA-256 semantics.
        bom = b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b""
        encoded = bom + updated.encode("utf-8")
        if len(encoded) > _MAX_WRITE_BYTES:
            return ActionResult(False, f"patched content exceeds {_MAX_WRITE_BYTES} bytes")
        temp = path.with_name(f".{path.name}.ordax-{uuid.uuid4().hex}.tmp")
        try:
            with temp.open("wb") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, path)
        finally:
            try:
                temp.unlink()
            except FileNotFoundError:
                pass
        return ActionResult(
            True,
            "computer text patched",
            {
                "path": str(path),
                "previous_sha256": current_sha,
                "sha256": _sha256(encoded),
                "replacement_counts": counts,
                "size_bytes": len(encoded),
            },
        )

    def computer_directory_create(self, payload: dict[str, Any]) -> ActionResult:
        path, _ = self._computer_path(payload.get("path"), must_exist=False, mutating=True)
        parents = bool(payload.get("parents", True))
        if path.exists():
            if path.is_dir():
                return ActionResult(True, "computer directory already exists", {"path": str(path)})
            return ActionResult(False, "path exists and is not a directory")
        path.mkdir(parents=parents, exist_ok=False)
        return ActionResult(True, "computer directory created", {"path": str(path)})

    def computer_path_move(self, payload: dict[str, Any]) -> ActionResult:
        source, source_policy = self._computer_path(payload.get("source"), must_exist=True, mutating=True, follow_final_symlink=False)
        destination, _ = self._computer_path(payload.get("destination"), must_exist=False, mutating=True, follow_final_symlink=False)
        if self._is_policy_root(source, source_policy):
            return ActionResult(False, "refusing to move a configured computer access root")
        if source == destination:
            return ActionResult(False, "source and destination are the same path")
        expected = str(payload.get("expected_sha256") or "").strip().lower()
        if expected and not source.is_file():
            return ActionResult(False, "expected_sha256 is supported only for files")
        if expected and source.is_file():
            with source.open("rb") as handle:
                current_sha = hashlib.file_digest(handle, "sha256").hexdigest()
            if expected != current_sha:
                return ActionResult(False, "expected_sha256 does not match source file")
        if destination.exists():
            if not bool(payload.get("overwrite", False)):
                return ActionResult(False, "destination exists; set overwrite=true to replace a file")
            if destination.is_dir():
                return ActionResult(False, "overwriting an existing directory is not supported")
            destination.unlink()
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(destination))
        return ActionResult(
            True,
            "computer path moved",
            {"source": str(source), "destination": str(destination)},
        )

    def computer_path_remove(self, payload: dict[str, Any]) -> ActionResult:
        path, policy = self._computer_path(payload.get("path"), must_exist=True, mutating=True, follow_final_symlink=False)
        if self._is_policy_root(path, policy):
            return ActionResult(False, "refusing to remove a configured computer access root")
        recursive = bool(payload.get("recursive", False))
        expected = str(payload.get("expected_sha256") or "").strip().lower()
        if expected and not path.is_file():
            return ActionResult(False, "expected_sha256 is supported only for files")
        if expected and path.is_file():
            with path.open("rb") as handle:
                current_sha = hashlib.file_digest(handle, "sha256").hexdigest()
            if expected != current_sha:
                return ActionResult(False, "expected_sha256 does not match current file")
        if path.is_symlink() or path.is_file():
            path.unlink()
            kind = "file"
        elif path.is_dir():
            if recursive:
                shutil.rmtree(path)
            else:
                try:
                    path.rmdir()
                except OSError:
                    return ActionResult(False, "directory is not empty; set recursive=true")
            kind = "directory"
        else:
            return ActionResult(False, "unsupported path type")
        return ActionResult(True, "computer path removed", {"path": str(path), "kind": kind})

    def computer_search(self, payload: dict[str, Any]) -> ActionResult:
        root, policy = self._computer_path(payload.get("root"), must_exist=True)
        if not root.is_dir():
            return ActionResult(False, "search root is not a directory")

        query = str(payload.get("query") or "").strip()
        if not query or len(query) > 200:
            return ActionResult(False, "query must contain 1..200 characters")
        mode = str(payload.get("mode") or "name").strip().lower()
        if mode not in {"name", "content", "both"}:
            return ActionResult(False, "mode must be name, content or both")
        max_results = _bounded_int(
            payload.get("max_results"),
            default=100,
            minimum=1,
            maximum=_MAX_SEARCH_RESULTS,
            name="max_results",
        )
        max_depth = _bounded_int(
            payload.get("max_depth"),
            default=6,
            minimum=1,
            maximum=12,
            name="max_depth",
        )
        include_hidden = bool(payload.get("include_hidden", False))
        case_sensitive = payload.get("case_sensitive", False)
        if not isinstance(case_sensitive, bool):
            return ActionResult(False, "case_sensitive must be a boolean")
        file_pattern = payload.get("file_pattern")
        if file_pattern is not None:
            if not isinstance(file_pattern, str) or not 1 <= len(file_pattern) <= 200:
                return ActionResult(False, "file_pattern must contain 1..200 characters")
        deadline = time.monotonic() + 8.0
        needle = query if case_sensitive else query.casefold()
        results: list[dict[str, Any]] = []
        scanned = 0
        timed_out = False
        queue: deque[tuple[Path, int]] = deque([(root, 0)])

        while queue and len(results) < max_results:
            if time.monotonic() >= deadline:
                timed_out = True
                break
            directory, depth = queue.popleft()
            if depth >= max_depth:
                continue
            try:
                children = list(directory.iterdir())
            except OSError:
                continue

            for child in children:
                if time.monotonic() >= deadline:
                    timed_out = True
                    break
                if not include_hidden and child.name.startswith("."):
                    continue
                if child.is_dir() and child.name in _SKIP_SEARCH_DIRS:
                    continue
                scanned += 1
                try:
                    resolved = child.resolve(strict=False)
                except OSError:
                    continue
                if not _path_allowed(resolved, policy):
                    continue

                matched_name = needle in (child.name if case_sensitive else child.name.casefold())
                if matched_name and mode in {"name", "both"}:
                    results.append(
                        {
                            "path": str(child),
                            "kind": "directory" if child.is_dir() else "file" if child.is_file() else "other",
                            "matched_by": "name",
                        }
                    )
                    if len(results) >= max_results:
                        break

                name_matches_pattern = (
                    file_pattern is None
                    or fnmatchcase(
                        child.name if case_sensitive else child.name.casefold(),
                        file_pattern if case_sensitive else file_pattern.casefold(),
                    )
                )
                if child.is_file() and name_matches_pattern and mode in {"content", "both"}:
                    try:
                        size = child.stat().st_size
                        if size <= 1024 * 1024:
                            text = child.read_text(encoding="utf-8-sig", errors="ignore")
                            position = (text if case_sensitive else text.casefold()).find(needle)
                            if position >= 0:
                                line = text.count("\n", 0, position) + 1
                                snippet = text[max(0, position - 120) : position + len(query) + 240]
                                results.append(
                                    {
                                        "path": str(child),
                                        "kind": "file",
                                        "matched_by": "content",
                                        "line": line,
                                        "snippet": snippet.replace("\x00", "")[:500],
                                    }
                                )
                                if len(results) >= max_results:
                                    break
                    except OSError:
                        pass

                if child.is_dir() and not child.is_symlink():
                    queue.append((resolved, depth + 1))

        return ActionResult(
            True,
            "computer search complete",
            {
                "root": str(root),
                "query": query,
                "mode": mode,
                "file_pattern": file_pattern,
                "case_sensitive": case_sensitive,
                "results": results,
                "scanned_entries": scanned,
                "truncated": len(results) >= max_results,
                "timed_out": timed_out,
            },
        )
