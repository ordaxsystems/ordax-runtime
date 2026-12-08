"""Graceful restart of the ORDAX Forge Host for one edition.

The handler mirrors the ownership checks of the Forge launcher
(`apps/forge/product/scripts/open-edition-ui.ps1`): only the canonical
`scripts/start-host.mjs` entrypoint with `--forge-edition=<id>` and
`--forge-owner-core-approved` counts as the edition Host, and the origin is
verified over HTTP (session + `projects_list` with exactly one project whose
name matches the edition manifest) before any shutdown and again after the
relaunch. The shutdown is graceful (`POST /api/shutdown`); a Host that does
not exit within the deadline aborts the restart — never a forced kill.

Windows only. The Forge repository root comes from the canonical project
binding (`resolve_project_for_repository`), never from a model-supplied path.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .models import ActionResult
from .projects import resolve_project_for_repository

_FORGE_HOST_REPOSITORY = "ordaxsystems/forge"
_FORGE_HOST_EDITION_RE = re.compile(r"^[a-z][a-z0-9-]{1,39}$")
_FORGE_HOST_START_ENTRY_RE = re.compile(r"(?:^|[\s\"])scripts[\\/]start-host\.mjs(?:[\s\"]|$)")
_FORGE_HOST_OWNER_APPROVED_RE = re.compile(r"(?:^|[\s\"])--forge-owner-core-approved(?:[\s\"]|$)")
_FORGE_HOST_SCHEMA = "ordax.forge.host_restart/1"
_FORGE_HOST_HTTP_TIMEOUT_SECONDS = 5.0
_FORGE_HOST_PROBE_TIMEOUT_SECONDS = 2.0
_FORGE_HOST_SHUTDOWN_TIMEOUT_SECONDS = 30.0
_FORGE_HOST_LAUNCH_TIMEOUT_SECONDS = 180.0
_FORGE_HOST_POLL_SECONDS = 1.0
_FORGE_HOST_CIM_TIMEOUT_SECONDS = 15


class _ForgeHostRestartError(ValueError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise _ForgeHostRestartError("forge host attempted an HTTP redirect")


class ForgeHostActions:
    """Mixin for the `forge.host_restart` action."""

    def _forge_host_edition_project_name(self, forge_root: Path, edition: str) -> str:
        manifest_path = forge_root / "editions" / edition / "edition.json"
        try:
            raw = manifest_path.read_text(encoding="utf-8")
        except OSError:
            raise _ForgeHostRestartError(f"forge edition not found: {edition}")
        try:
            manifest = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            raise _ForgeHostRestartError(f"forge edition manifest is invalid: {edition}")
        if not isinstance(manifest, dict) or manifest.get("id") != edition:
            raise _ForgeHostRestartError(f"forge edition manifest is invalid: {edition}")
        project = manifest.get("project")
        name = project.get("name") if isinstance(project, dict) else None
        if not isinstance(name, str) or not name.strip():
            raise _ForgeHostRestartError(f"forge edition manifest is invalid: {edition}")
        return name

    @staticmethod
    def _forge_host_run_powershell(script: str, *, timeout: int) -> str | None:
        try:
            completed = subprocess.run(
                ["powershell.exe", "-NoProfile", "-Command", script],
                capture_output=True,
                text=True,
                timeout=timeout,
                shell=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if completed.returncode != 0:
            return None
        return completed.stdout or ""

    @classmethod
    def _forge_host_processes(cls, edition: str) -> list[dict[str, Any]] | None:
        """Node processes running the canonical start-host entrypoint for `edition`."""
        script = (
            "$ErrorActionPreference='Stop';"
            "$rows=@(Get-CimInstance -ClassName Win32_Process -Filter \"Name='node.exe'\" | "
            "Select-Object -Property ProcessId,CommandLine);"
            "ConvertTo-Json -InputObject $rows -Compress"
        )
        stdout = cls._forge_host_run_powershell(script, timeout=_FORGE_HOST_CIM_TIMEOUT_SECONDS)
        if stdout is None:
            return None
        try:
            rows = json.loads(stdout or "[]")
        except (TypeError, json.JSONDecodeError):
            return None
        if isinstance(rows, dict):
            rows = [rows]
        if not isinstance(rows, list):
            return None
        edition_arg = re.compile(
            r"(?:^|[\s\"])" + re.escape(f"--forge-edition={edition}") + r"(?:[\s\"]|$)"
        )
        matches: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                pid = int(row.get("ProcessId") or 0)
            except (TypeError, ValueError):
                continue
            if pid <= 0:
                continue
            command_line = str(row.get("CommandLine") or "")
            if not _FORGE_HOST_START_ENTRY_RE.search(command_line):
                continue
            if not edition_arg.search(command_line):
                continue
            if not _FORGE_HOST_OWNER_APPROVED_RE.search(command_line):
                continue
            matches.append({"pid": pid, "command_line": command_line})
        return matches

    @classmethod
    def _forge_host_listeners(cls, pid: int) -> list[int] | None:
        """Loopback listen ports (>= 1024) owned by `pid`."""
        script = (
            "$ErrorActionPreference='Stop';"
            f"$rows=@(Get-NetTCPConnection -State Listen -OwningProcess {pid} | "
            "Where-Object { $_.LocalAddress -eq '127.0.0.1' -and $_.LocalPort -ge 1024 } | "
            "Select-Object -ExpandProperty LocalPort);"
            "ConvertTo-Json -InputObject $rows -Compress"
        )
        stdout = cls._forge_host_run_powershell(script, timeout=_FORGE_HOST_CIM_TIMEOUT_SECONDS)
        if stdout is None:
            return None
        try:
            rows = json.loads(stdout or "[]")
        except (TypeError, json.JSONDecodeError):
            return None
        if isinstance(rows, int):
            rows = [rows]
        if not isinstance(rows, list):
            return None
        ports: list[int] = []
        for row in rows:
            try:
                port = int(row)
            except (TypeError, ValueError):
                continue
            if 1024 <= port <= 65535 and port not in ports:
                ports.append(port)
        return ports

    @staticmethod
    def _forge_host_http(
        base: str,
        *,
        method: str,
        route: str,
        body: dict[str, Any] | None = None,
        cookie: str | None = None,
        timeout: float = _FORGE_HOST_HTTP_TIMEOUT_SECONDS,
    ) -> tuple[int, dict[str, Any] | None, str | None]:
        """One loopback request. Returns (status, parsed JSON or None, Set-Cookie or None)."""
        origin = base
        headers = {
            "Origin": origin,
            "Accept": "application/json",
        }
        raw = None
        if body is not None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if cookie is not None:
            headers["Cookie"] = cookie
        request = urllib.request.Request(
            base + route, data=raw, method=method, headers=headers,
        )
        opener = urllib.request.build_opener(_NoRedirect())
        try:
            with opener.open(request, timeout=timeout) as response:
                status = int(response.status)
                payload = response.read(1_048_576 + 1)
                set_cookie = response.headers.get("Set-Cookie")
        except urllib.error.HTTPError as error:
            return int(error.code), None, None
        except (urllib.error.URLError, OSError, ValueError, _ForgeHostRestartError):
            return 0, None, None
        if len(payload) > 1_048_576:
            return status, None, set_cookie
        try:
            parsed = json.loads(payload.decode("utf-8")) if payload else None
        except (TypeError, json.JSONDecodeError, UnicodeDecodeError):
            parsed = None
        if not isinstance(parsed, dict):
            parsed = None
        return status, parsed, set_cookie

    @classmethod
    def _forge_host_verify_origin(cls, base: str, expected_project_name: str) -> bool:
        status, _parsed, set_cookie = cls._forge_host_http(
            base, method="POST", route="/api/session", body={},
            timeout=_FORGE_HOST_PROBE_TIMEOUT_SECONDS,
        )
        if status != 200 or not set_cookie:
            return False
        cookie = set_cookie.split(";", 1)[0].strip()
        if not cookie.startswith("ordax_host_session="):
            return False
        status, parsed, _set_cookie = cls._forge_host_http(
            base,
            method="POST",
            route="/api/invoke",
            body={"method": "orchestratorInvoke", "args": ["projects_list", {}]},
            cookie=cookie,
            timeout=_FORGE_HOST_PROBE_TIMEOUT_SECONDS,
        )
        if status != 200 or parsed is None:
            return False
        projects = parsed.get("projects")
        if not isinstance(projects, list) or len(projects) != 1:
            return False
        project = projects[0]
        return isinstance(project, dict) and project.get("name") == expected_project_name

    @classmethod
    def _forge_host_find_origin(
        cls, edition: str, expected_project_name: str,
    ) -> tuple[int | None, str | None]:
        """(pid, base) of the verified edition Host, or (None, None) when absent.

        Raises when the process or origin evidence is ambiguous: more than one
        candidate Host, or a candidate whose listener cannot be verified.
        """
        processes = cls._forge_host_processes(edition)
        if processes is None:
            raise _ForgeHostRestartError("forge host process lookup failed")
        if len(processes) > 1:
            raise _ForgeHostRestartError("forge_host_restart_multiple_hosts")
        if not processes:
            return None, None
        pid = int(processes[0]["pid"])
        ports = cls._forge_host_listeners(pid)
        if ports is None:
            raise _ForgeHostRestartError("forge host listener lookup failed")
        matched: list[str] = []
        for port in ports:
            base = f"http://127.0.0.1:{port}"
            status, _parsed, _cookie = cls._forge_host_http(
                base, method="GET", route="/",
                timeout=_FORGE_HOST_PROBE_TIMEOUT_SECONDS,
            )
            if status != 200:
                continue
            if cls._forge_host_verify_origin(base, expected_project_name):
                matched.append(base)
        if len(matched) > 1:
            raise _ForgeHostRestartError("forge_host_restart_multiple_hosts")
        if not matched:
            raise _ForgeHostRestartError("forge host origin could not be verified")
        return pid, matched[0]

    @classmethod
    def _forge_host_shutdown(cls, base: str) -> None:
        status, _parsed, set_cookie = cls._forge_host_http(
            base, method="POST", route="/api/session", body={},
            timeout=_FORGE_HOST_PROBE_TIMEOUT_SECONDS,
        )
        if status != 200 or not set_cookie:
            raise _ForgeHostRestartError("forge host shutdown session failed")
        cookie = set_cookie.split(";", 1)[0].strip()
        status, _parsed, _cookie = cls._forge_host_http(
            base, method="POST", route="/api/shutdown", body={},
            cookie=cookie,
            timeout=_FORGE_HOST_PROBE_TIMEOUT_SECONDS,
        )
        if status != 202:
            raise _ForgeHostRestartError("forge host shutdown was not accepted")

    @staticmethod
    def _forge_host_pid_alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except (OSError, PermissionError):
            return True
        return True

    @classmethod
    def _forge_host_wait_pid_exit(cls, pid: int, *, timeout_seconds: float) -> bool:
        deadline = time.monotonic() + timeout_seconds
        while True:
            if not cls._forge_host_pid_alive(pid):
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(_FORGE_HOST_POLL_SECONDS)

    @classmethod
    def _forge_host_wait_origin(
        cls, edition: str, expected_project_name: str, *, timeout_seconds: float,
    ) -> tuple[int, str] | None:
        deadline = time.monotonic() + timeout_seconds
        while True:
            try:
                pid, base = cls._forge_host_find_origin(edition, expected_project_name)
            except _ForgeHostRestartError:
                pid, base = None, None
            if pid is not None and base is not None:
                return pid, base
            if time.monotonic() >= deadline:
                return None
            time.sleep(_FORGE_HOST_POLL_SECONDS)

    def forge_host_restart(self, payload: dict[str, Any]) -> ActionResult:
        if os.name != "nt":
            return ActionResult(False, "forge host restart is only supported on Windows")
        unsupported = sorted(set(payload) - {"edition"})
        if unsupported:
            return ActionResult(False, "unsupported field(s): " + ", ".join(unsupported))
        edition = payload.get("edition")
        if not isinstance(edition, str) or not _FORGE_HOST_EDITION_RE.fullmatch(edition):
            return ActionResult(False, "edition must match ^[a-z][a-z0-9-]{1,39}$")
        config = getattr(self, "config", None)
        if config is None:
            return ActionResult(False, "forge host restart requires agent config")
        try:
            project = resolve_project_for_repository(config, _FORGE_HOST_REPOSITORY)
            forge_root = Path(project.root)
            expected_project_name = self._forge_host_edition_project_name(forge_root, edition)
            launcher = forge_root / "apps" / "forge" / "product" / "scripts" / "open-edition-ui.ps1"
            if not launcher.is_file():
                raise _ForgeHostRestartError("forge edition launcher is missing")
            previous_pid, previous_base = self._forge_host_find_origin(
                edition, expected_project_name,
            )
            if previous_pid is not None and previous_base is not None:
                self._forge_host_shutdown(previous_base)
                if not self._forge_host_wait_pid_exit(
                    previous_pid, timeout_seconds=_FORGE_HOST_SHUTDOWN_TIMEOUT_SECONDS,
                ):
                    return ActionResult(
                        False,
                        "forge host did not stop within 30 seconds; "
                        "restart aborted without forcing termination",
                    )
            try:
                launcher_process = subprocess.Popen(
                    [
                        "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                        "-File", str(launcher), "-Edition", edition,
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                    shell=False,
                    creationflags=(
                        subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                        if os.name == "nt" else 0
                    ),
                )
            except OSError as error:
                return ActionResult(False, f"forge host launcher failed to start: {type(error).__name__}")
            found = self._forge_host_wait_origin(
                edition,
                expected_project_name,
                timeout_seconds=_FORGE_HOST_LAUNCH_TIMEOUT_SECONDS,
            )
            if found is None:
                if launcher_process.poll() is not None:
                    return ActionResult(
                        False,
                        f"forge host launcher exited with code {launcher_process.returncode} "
                        "before the new Host answered",
                    )
                return ActionResult(
                    False,
                    "forge host did not answer within 180 seconds after relaunch",
                )
            pid, origin = found
            if previous_pid is not None and pid == previous_pid:
                return ActionResult(False, "forge host restart did not produce a new process")
        except _ForgeHostRestartError as error:
            return ActionResult(False, str(error))
        except (OSError, ValueError) as error:
            return ActionResult(False, f"forge host restart failed: {type(error).__name__}: {error}")
        return ActionResult(
            True,
            "forge host restarted",
            {
                "schema": _FORGE_HOST_SCHEMA,
                "edition": edition,
                "previous_pid": previous_pid,
                "pid": pid,
                "origin": origin,
                "http_status": 200,
                "project_name": expected_project_name,
            },
        )
