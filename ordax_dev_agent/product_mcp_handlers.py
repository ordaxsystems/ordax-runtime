from __future__ import annotations

import atexit
import os
import threading
from contextlib import contextmanager
from typing import Any, Iterator

import httpx

from .config import DEFAULT_PRODUCT_MCP_URL
from .product_remote_client import ProductActionWaitTimeout, ProductRemoteClient, ProductRemoteError



def _access_token() -> str:
    token = os.environ.get("ORDAX_PRODUCT_ACCESS_TOKEN", "").strip()
    if not token:
        raise RuntimeError("ORDAX_PRODUCT_ACCESS_TOKEN is required")
    return token


def _base_url() -> str:
    value = os.environ.get(
        "ORDAX_PRODUCT_CONTROL_PLANE_URL",
        DEFAULT_PRODUCT_MCP_URL,
    ).strip()
    if not value:
        raise RuntimeError("ORDAX_PRODUCT_CONTROL_PLANE_URL is required")
    return value


class _ReusableProductHttpTransport(httpx.BaseTransport):
    """Keep sockets pooled while each tool call owns an isolated HTTP client."""

    def __init__(self) -> None:
        self._transport = httpx.HTTPTransport(
            limits=httpx.Limits(
                max_connections=16,
                max_keepalive_connections=8,
                keepalive_expiry=30.0,
            )
        )

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        return self._transport.handle_request(request)

    def close(self) -> None:
        # Per-call HTTP clients must not close the process-wide connection pool.
        return None

    def shutdown(self) -> None:
        self._transport.close()


_PRODUCT_HTTP_TRANSPORT: _ReusableProductHttpTransport | None = None
_PRODUCT_HTTP_TRANSPORT_LOCK = threading.Lock()


def _product_http_transport() -> _ReusableProductHttpTransport:
    global _PRODUCT_HTTP_TRANSPORT
    with _PRODUCT_HTTP_TRANSPORT_LOCK:
        if _PRODUCT_HTTP_TRANSPORT is None:
            _PRODUCT_HTTP_TRANSPORT = _ReusableProductHttpTransport()
        return _PRODUCT_HTTP_TRANSPORT


def _close_product_http_transport() -> None:
    global _PRODUCT_HTTP_TRANSPORT
    with _PRODUCT_HTTP_TRANSPORT_LOCK:
        transport = _PRODUCT_HTTP_TRANSPORT
        _PRODUCT_HTTP_TRANSPORT = None
    if transport is not None:
        transport.shutdown()


atexit.register(_close_product_http_transport)


@contextmanager
def _remote_client() -> Iterator[ProductRemoteClient]:
    base_url = _base_url()
    with httpx.Client(transport=_product_http_transport(), timeout=20.0) as http:
        with ProductRemoteClient(base_url, http=http) as client:
            yield client


def _invoke(
    *,
    device_id: str,
    action: str,
    project: str | None = None,
    space_id: str | None = None,
    arguments: dict[str, Any] | None = None,
) -> dict[str, Any]:
    token = _access_token()
    try:
        with _remote_client() as client:
            request_id = client.submit_action(
                token,
                device_id=device_id,
                action=action,
                project=project,
                space_id=space_id,
                arguments=arguments,
            )
            result = client.wait_action(token, request_id)
    except (ProductRemoteError, ProductActionWaitTimeout) as error:
        return _action_failure(error)
    return _action_receipt(result)


def _action_receipt(result: dict[str, Any]) -> dict[str, Any]:
    status = result.get("status")
    return {
        "request_id": result.get("request_id"),
        "status": status,
        # Partial output is never surfaced. The receipt keeps its stable shape;
        # only a succeeded action may carry a result payload.
        "result": result.get("result") if status == "succeeded" else None,
        "error_code": result.get("error_code"),
        "created_at": result.get("created_at"),
        "started_at": result.get("started_at"),
        "finished_at": result.get("finished_at"),
    }


def _action_failure(error: ProductRemoteError | ProductActionWaitTimeout) -> dict[str, Any]:
    response: dict[str, Any] = {
        "ok": False,
        "error": ("product_action_wait_timeout" if isinstance(error, ProductActionWaitTimeout)
                  else error.error_code),
    }
    if error.request_id is not None:
        response.update({
            "request_id": error.request_id,
            "completion_unknown": True,
            "next_step": "Use product_action_status with this request_id; do not resubmit the action.",
        })
    elif isinstance(error, ProductRemoteError) and error.acceptance_unknown:
        response.update({
            "acceptance_unknown": True,
            "next_step": "Submission was not confirmed. Verify its effects before submitting another action.",
        })
    return response


def product_action_status(request_id: str) -> dict[str, Any]:
    """Read the same accepted task under the current Product identity; never enqueue or replay it."""
    token = _access_token()
    try:
        with _remote_client() as client:
            return _action_receipt(client.action(token, request_id))
    except ProductRemoteError as error:
        return _action_failure(error)


def app_intelligence_catalog(
    device_id: str,
    space_id: str | None = None,
) -> dict[str, Any]:
    """Read the device's compact App Intelligence catalog without execution authority."""
    return _invoke(
        device_id=device_id,
        action="intelligence.app_catalog",
        project=None,
        space_id=space_id,
        arguments={},
    )


def app_intelligence_detail(
    device_id: str,
    app_id: str,
    space_id: str | None = None,
) -> dict[str, Any]:
    """Read declarative semantics for one exact app id."""
    return _invoke(
        device_id=device_id,
        action="intelligence.app_detail",
        project=None,
        space_id=space_id,
        arguments={"app_id": app_id},
    )


def product_session() -> dict[str, Any]:
    """Return the authenticated OrdaX Product subject for this MCP host."""
    token = _access_token()
    with _remote_client() as client:
        return client.session(token)


def product_targets(space_id: str | None = None) -> list[dict[str, Any]]:
    """List only devices and grants authorized for the authenticated Product subject."""
    token = _access_token()
    with _remote_client() as client:
        return client.targets(token, space_id=space_id)


def projects_list(
    device_id: str,
    space_id: str | None = None,
) -> dict[str, Any]:
    """List granted projects; use first when a resume/continue request does not identify the project."""
    return _invoke(
        device_id=device_id,
        action="projects.list",
        space_id=space_id,
        arguments={},
    )


def project_create(
    device_id: str,
    slug: str,
    name: str = "",
    apps: list[str] | None = None,
    set_default: bool = True,
    git_init: bool = True,
    readme: bool = True,
    space_id: str | None = None,
) -> dict[str, Any]:
    """Create and register a project inside the device's configured ORDAX workspace."""
    return _invoke(
        device_id=device_id,
        action="workspace.project_create",
        space_id=space_id,
        arguments={
            "slug": slug,
            "name": name or slug,
            "apps": list(apps or []),
            "set_default": set_default,
            "git_init": git_init,
            "readme": readme,
        },
    )


def project_import(
    device_id: str,
    slug: str,
    relative_path: str,
    apps: list[str] | None = None,
    set_default: bool = False,
    blender_scripts_dir: str = "automation/blender",
    blend_file: str = "",
    space_id: str | None = None,
) -> dict[str, Any]:
    """Register an existing project inside the configured ORDAX workspace."""
    arguments: dict[str, Any] = {
        "slug": slug,
        "relative_path": relative_path,
        "apps": list(apps or []),
        "set_default": set_default,
        "blender_scripts_dir": blender_scripts_dir,
    }
    if blend_file:
        arguments["blend_file"] = blend_file
    return _invoke(
        device_id=device_id,
        action="workspace.bind_project",
        space_id=space_id,
        arguments=arguments,
    )


def repository_catalog(
    device_id: str,
    space_id: str | None = None,
) -> dict[str, Any]:
    """List canonical ORDAX repositories to disambiguate the project before resuming work."""
    return _invoke(
        device_id=device_id,
        action="workspace.repository_catalog",
        space_id=space_id,
        arguments={},
    )


def handoff_get(
    device_id: str,
    project: str,
    handoff_id: str,
    space_id: str | None = None,
) -> dict[str, Any]:
    """Load one expiring ORDAX continuation handoff for a granted project."""
    return _invoke(
        device_id=device_id,
        action="handoff.get",
        project=project,
        space_id=space_id,
        arguments={"project": project, "handoff_id": handoff_id},
    )


def handoff_create(
    device_id: str,
    project: str,
    summary: str,
    next_action: str = "",
    completed: list[str] | None = None,
    blockers: list[str] | None = None,
    changed_paths: list[str] | None = None,
    ttl_hours: int = 24,
    space_id: str | None = None,
) -> dict[str, Any]:
    """Create a bounded expiring handoff for continuing work in a fresh chat."""
    return _invoke(
        device_id=device_id,
        action="handoff.create",
        project=project,
        space_id=space_id,
        arguments={
            "project": project,
            "summary": summary,
            "next_action": next_action,
            "completed": list(completed or []),
            "blockers": list(blockers or []),
            "changed_paths": list(changed_paths or []),
            "ttl_hours": ttl_hours,
        },
    )


def project_inventory(
    device_id: str,
    project: str,
    max_depth: int = 4,
    max_entries: int = 500,
    space_id: str | None = None,
) -> dict[str, Any]:
    """Inspect a bounded read-only inventory of one granted project."""
    return _invoke(
        device_id=device_id,
        action="project.inventory",
        project=project,
        space_id=space_id,
        arguments={
            "project": project,
            "max_depth": max_depth,
            "max_entries": max_entries,
        },
    )


def project_text_read(
    device_id: str,
    project: str,
    path: str,
    space_id: str | None = None,
) -> dict[str, Any]:
    """Read one granted project-relative text file."""
    return _invoke(
        device_id=device_id,
        action="project.text_read",
        project=project,
        space_id=space_id,
        arguments={"project": project, "path": path},
    )


def project_briefing(
    device_id: str,
    project: str,
    query: str = "",
    recall_limit: int = 20,
    space_id: str | None = None,
) -> dict[str, Any]:
    """Load durable project state and relevant context for fresh-chat continuation; pass the user intent as query when useful."""
    return _invoke(
        device_id=device_id,
        action="agent.project_briefing",
        project=project,
        space_id=space_id,
        arguments={"project": project, "query": query, "recall_limit": recall_limit},
    )


def continuity_state(
    device_id: str,
    project: str,
    space_id: str | None = None,
) -> dict[str, Any]:
    """Read the non-expiring continuation state for a granted project."""
    return _invoke(
        device_id=device_id,
        action="continuity.get",
        project=project,
        space_id=space_id,
        arguments={"project": project},
    )


def continuity_update(
    device_id: str,
    project: str,
    summary: str,
    next_action: str = "",
    completed: list[str] | None = None,
    blockers: list[str] | None = None,
    changed_paths: list[str] | None = None,
    space_id: str | None = None,
    expected_revision: int | None = None,
) -> dict[str, Any]:
    """CAS update requiring the revision returned by continuity_state."""
    return _invoke(
        device_id=device_id,
        action="continuity.update",
        project=project,
        space_id=space_id,
        arguments={
            "project": project,
            "summary": summary,
            "next_action": next_action,
            "completed": list(completed or []),
            "blockers": list(blockers or []),
            "changed_paths": list(changed_paths or []),
            **({"expected_revision": expected_revision} if expected_revision is not None else {}),
        },
    )


def project_health(
    device_id: str,
    project: str,
    space_id: str | None = None,
) -> dict[str, Any]:
    """Read sanitized ORDAX Studio health for one granted project."""
    return _invoke(
        device_id=device_id,
        action="agent.project_health",
        project=project,
        space_id=space_id,
        arguments={"project": project},
    )


def project_search(
    device_id: str,
    project: str,
    query: str,
    max_results: int = 40,
    space_id: str | None = None,
) -> dict[str, Any]:
    """Search bounded approved text sources in one granted project."""
    return _invoke(
        device_id=device_id,
        action="project.search_text",
        project=project,
        space_id=space_id,
        arguments={"project": project, "query": query, "max_results": max_results},
    )


def project_read_batch(
    device_id: str,
    project: str,
    paths: list[str],
    max_total_bytes: int = 393216,
    space_id: str | None = None,
) -> dict[str, Any]:
    """Read several approved text files from one granted project."""
    return _invoke(
        device_id=device_id,
        action="project.text_read_batch",
        project=project,
        space_id=space_id,
        arguments={"project": project, "paths": paths, "max_total_bytes": max_total_bytes},
    )


def project_preview_status(
    device_id: str,
    project: str,
    space_id: str | None = None,
) -> dict[str, Any]:
    """Read sanitized project preview/runtime state without exposing local process details."""
    return _invoke(
        device_id=device_id,
        action="project.preview_status",
        project=project,
        space_id=space_id,
        arguments={"project": project},
    )


def git_status(
    device_id: str,
    project: str,
    space_id: str | None = None,
) -> dict[str, Any]:
    """Read Git status for one granted project."""
    return _invoke(
        device_id=device_id,
        action="git.status",
        project=project,
        space_id=space_id,
        arguments={"project": project},
    )


def git_diff(
    device_id: str,
    project: str,
    paths: list[str] | None = None,
    space_id: str | None = None,
) -> dict[str, Any]:
    """Read a bounded Git diff for one granted project."""
    arguments: dict[str, Any] = {"project": project}
    if paths is not None:
        arguments["paths"] = paths
    return _invoke(
        device_id=device_id,
        action="git.diff",
        project=project,
        space_id=space_id,
        arguments=arguments,
    )


def artifacts_list(
    device_id: str,
    project: str,
    max_items: int = 100,
    space_id: str | None = None,
) -> dict[str, Any]:
    """List bounded metadata for artifacts in one granted project."""
    return _invoke(
        device_id=device_id,
        action="artifacts.list",
        project=project,
        space_id=space_id,
        arguments={"project": project, "max_items": max_items},
    )


def artifact_preview(
    device_id: str,
    project: str,
    artifact_name: str | None = None,
    project_artifact_path: str | None = None,
    thumbnail: bool = False,
    max_bytes: int = 262144,
    max_width: int | None = None,
    max_height: int | None = None,
    quality: int = 72,
    space_id: str | None = None,
    project_artifact_paths: list[str] | None = None,
) -> dict[str, Any]:
    """Read one granted artifact or a labeled sheet of project artifacts."""
    arguments: dict[str, Any] = {
        "project": project,
        "thumbnail": thumbnail,
        "max_bytes": max_bytes,
        "max_width": max_width if max_width is not None else (1600 if project_artifact_paths is not None else 480),
        "max_height": max_height if max_height is not None else (1200 if project_artifact_paths is not None else 320),
        "quality": quality,
    }
    if artifact_name is not None:
        arguments["artifact_name"] = artifact_name
    if project_artifact_path is not None:
        arguments["project_artifact_path"] = project_artifact_path
    if project_artifact_paths is not None:
        arguments["project_artifact_paths"] = project_artifact_paths
    return _invoke(
        device_id=device_id,
        action="artifact.preview",
        project=project,
        space_id=space_id,
        arguments=arguments,
    )


def project_text_write(device_id: str, project: str, path: str, content: str, expected_sha256: str | None = None, create: bool = False, space_id: str | None = None) -> dict[str, Any]:
    arguments: dict[str, Any] = {"project": project, "path": path, "content": content, "create": create}
    if expected_sha256 is not None:
        arguments["expected_sha256"] = expected_sha256
    return _invoke(device_id=device_id, action="project.text_write", project=project, space_id=space_id, arguments=arguments)


def project_text_patch(device_id: str, project: str, path: str, expected_sha256: str, replacements: list[dict[str, Any]], space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="project.text_patch", project=project, space_id=space_id, arguments={"project": project, "path": path, "expected_sha256": expected_sha256, "replacements": replacements})


def workspace_file_stat(device_id: str, project: str, path: str = ".", space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="workspace.file_stat", project=project, space_id=space_id, arguments={"project": project, "path": path})


def workspace_directory_list(device_id: str, project: str, path: str = ".", max_depth: int = 2, max_entries: int = 500, include_hidden: bool = False, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="workspace.directory_list", project=project, space_id=space_id, arguments={"project": project, "path": path, "max_depth": max_depth, "max_entries": max_entries, "include_hidden": include_hidden})


def workspace_text_read(device_id: str, project: str, path: str, start_line: int = 1, end_line: int | None = None, space_id: str | None = None) -> dict[str, Any]:
    arguments: dict[str, Any] = {"project": project, "path": path, "start_line": start_line}
    if end_line is not None:
        arguments["end_line"] = end_line
    return _invoke(device_id=device_id, action="workspace.text_read", project=project, space_id=space_id, arguments=arguments)


def workspace_text_write(device_id: str, project: str, path: str, content: str, expected_sha256: str | None = None, create: bool = False, space_id: str | None = None) -> dict[str, Any]:
    arguments: dict[str, Any] = {"project": project, "path": path, "content": content, "create": create}
    if expected_sha256 is not None:
        arguments["expected_sha256"] = expected_sha256
    return _invoke(device_id=device_id, action="workspace.text_write", project=project, space_id=space_id, arguments=arguments)


def workspace_text_patch(device_id: str, project: str, path: str, expected_sha256: str, replacements: list[dict[str, Any]], space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="workspace.text_patch", project=project, space_id=space_id, arguments={"project": project, "path": path, "expected_sha256": expected_sha256, "replacements": replacements})


def workspace_directory_create(device_id: str, project: str, path: str, parents: bool = True, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="workspace.directory_create", project=project, space_id=space_id, arguments={"project": project, "path": path, "parents": parents})


def workspace_path_remove(device_id: str, project: str, path: str, expected_sha256: str | None = None, recursive: bool = False, space_id: str | None = None) -> dict[str, Any]:
    arguments: dict[str, Any] = {"project": project, "path": path, "recursive": recursive}
    if expected_sha256 is not None:
        arguments["expected_sha256"] = expected_sha256
    return _invoke(device_id=device_id, action="workspace.path_remove", project=project, space_id=space_id, arguments=arguments)


def workspace_path_move(device_id: str, project: str, source: str, destination: str, expected_sha256: str | None = None, overwrite: bool = False, space_id: str | None = None) -> dict[str, Any]:
    arguments: dict[str, Any] = {"project": project, "source": source, "destination": destination, "overwrite": overwrite}
    if expected_sha256 is not None:
        arguments["expected_sha256"] = expected_sha256
    return _invoke(device_id=device_id, action="workspace.path_move", project=project, space_id=space_id, arguments=arguments)


def git_command(device_id: str, project: str, args: list[str], timeout_seconds: int = 300, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="git.command", project=project, space_id=space_id, arguments={"project": project, "args": args, "timeout_seconds": timeout_seconds})


def terminal_exec(
    device_id: str,
    project: str,
    argv: list[str] | None = None,
    command: str | None = None,
    shell: bool = False,
    cwd: str = ".",
    timeout_seconds: int = 60,
    env: dict[str, str] | None = None,
    space_id: str | None = None,
) -> dict[str, Any]:
    arguments: dict[str, Any] = {
        "project": project,
        "cwd": cwd,
        "shell": shell,
        "timeout_seconds": timeout_seconds,
    }
    if argv is not None:
        arguments["argv"] = argv
    if command is not None:
        arguments["command"] = command
    if env is not None:
        arguments["env"] = env
    return _invoke(device_id=device_id, action="terminal.exec", project=project, space_id=space_id, arguments=arguments)


def computer_process_status(device_id: str, process_id: str) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="computer.process_status", arguments={"process_id": process_id})


def computer_process_list(device_id: str, mission_id: str | None = None, mission_project: str | None = None, offset: int = 0) -> dict[str, Any]:
    arguments: dict[str, Any] = {"offset": offset}
    if mission_id is not None:
        arguments["mission_id"] = mission_id
    if mission_project is not None:
        arguments["mission_project"] = mission_project
    return _invoke(device_id=device_id, action="computer.process_list", arguments=arguments)


def computer_process_logs(device_id: str, process_id: str, max_bytes: int = 65536, offset: int | None = None) -> dict[str, Any]:
    arguments: dict[str, Any] = {"process_id": process_id, "max_bytes": max_bytes}
    if offset is not None:
        arguments["offset"] = offset
    return _invoke(device_id=device_id, action="computer.process_logs", arguments=arguments)


def computer_process_start(
    device_id: str, argv: list[str], cwd: str | None = None,
    env: dict[str, str] | None = None, wait_seconds: float = 0.5,
) -> dict[str, Any]:
    args: dict[str, Any] = {"argv": argv, "wait_seconds": wait_seconds}
    if cwd is not None:
        args["cwd"] = cwd
    if env is not None:
        args["env"] = env
    return _invoke(device_id=device_id, action="computer.process_start", arguments=args)


def computer_process_write_stdin(
    device_id: str, process_id: str, text: str, newline: bool = True,
) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="computer.process_write_stdin", arguments={"process_id": process_id, "text": text, "newline": newline})


def computer_process_stop(device_id: str, process_id: str) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="computer.process_stop", arguments={"process_id": process_id})


def process_status(device_id: str, project: str, process_id: str, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="process.status", project=project, space_id=space_id, arguments={"project": project, "process_id": process_id})


def process_list(device_id: str, project: str, space_id: str | None = None, mission_id: str | None = None, mission_project: str | None = None, offset: int = 0) -> dict[str, Any]:
    arguments: dict[str, Any] = {"project": project, "offset": offset}
    if mission_id is not None:
        arguments["mission_id"] = mission_id
    if mission_project is not None:
        arguments["mission_project"] = mission_project
    return _invoke(device_id=device_id, action="process.list", project=project, space_id=space_id, arguments=arguments)


def process_logs(device_id: str, project: str, process_id: str, max_bytes: int = 65536, space_id: str | None = None, offset: int | None = None) -> dict[str, Any]:
    arguments: dict[str, Any] = {"project": project, "process_id": process_id, "max_bytes": max_bytes}
    if offset is not None:
        arguments["offset"] = offset
    return _invoke(device_id=device_id, action="process.logs", project=project, space_id=space_id, arguments=arguments)


def process_start(device_id: str, project: str, argv: list[str], cwd: str = ".", env: dict[str, str] | None = None, wait_seconds: float = 0.5, space_id: str | None = None) -> dict[str, Any]:
    arguments: dict[str, Any] = {"project": project, "argv": argv, "cwd": cwd, "wait_seconds": wait_seconds}
    if env is not None:
        arguments["env"] = env
    return _invoke(device_id=device_id, action="process.start", project=project, space_id=space_id, arguments=arguments)


def process_write_stdin(device_id: str, project: str, process_id: str, text: str, newline: bool = True, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="process.write_stdin", project=project, space_id=space_id, arguments={"project": project, "process_id": process_id, "text": text, "newline": newline})


def process_stop(device_id: str, project: str, process_id: str, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="process.stop", project=project, space_id=space_id, arguments={"project": project, "process_id": process_id})


def browser_status(device_id: str, project: str, session_id: str, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="browser.status", project=project, space_id=space_id, arguments={"project": project, "session_id": session_id})


def browser_list(device_id: str, project: str, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="browser.list", project=project, space_id=space_id, arguments={"project": project})


def browser_tabs(device_id: str, project: str, session_id: str, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="browser.tabs", project=project, space_id=space_id, arguments={"project": project, "session_id": session_id})


def browser_snapshot(device_id: str, project: str, session_id: str, max_elements: int = 200, space_id: str | None = None, tab_id: str | None = None) -> dict[str, Any]:
    args = {"project": project, "session_id": session_id, "max_elements": max_elements}
    if tab_id is not None:
        args["tab_id"] = tab_id
    return _invoke(device_id=device_id, action="browser.snapshot", project=project, space_id=space_id, arguments=args)


def browser_screenshot(device_id: str, project: str, session_id: str, width: int = 1440, height: int = 900, space_id: str | None = None, tab_id: str | None = None, include_preview: bool = False) -> dict[str, Any]:
    args = {"project": project, "session_id": session_id, "width": width, "height": height}
    if tab_id is not None:
        args["tab_id"] = tab_id
    if include_preview:
        args["include_preview"] = include_preview
    return _invoke(device_id=device_id, action="browser.screenshot", project=project, space_id=space_id, arguments=args)


def browser_start(device_id: str, project: str, url: str = "about:blank", headless: bool = True, wait_seconds: float = 8.0, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="browser.start", project=project, space_id=space_id, arguments={"project": project, "url": url, "headless": headless, "wait_seconds": wait_seconds})


def browser_tab_open(device_id: str, project: str, session_id: str, url: str = "about:blank", wait_seconds: float = 15.0, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="browser.tab_open", project=project, space_id=space_id, arguments={"project": project, "session_id": session_id, "url": url, "wait_seconds": wait_seconds})


def browser_navigate(device_id: str, project: str, session_id: str, url: str, wait_seconds: float = 15.0, space_id: str | None = None, tab_id: str | None = None) -> dict[str, Any]:
    args = {"project": project, "session_id": session_id, "url": url, "wait_seconds": wait_seconds}
    if tab_id is not None:
        args["tab_id"] = tab_id
    return _invoke(device_id=device_id, action="browser.navigate", project=project, space_id=space_id, arguments=args)


def browser_click(device_id: str, project: str, session_id: str, node_id: str, space_id: str | None = None, tab_id: str | None = None) -> dict[str, Any]:
    args = {"project": project, "session_id": session_id, "node_id": node_id}
    if tab_id is not None:
        args["tab_id"] = tab_id
    return _invoke(device_id=device_id, action="browser.click", project=project, space_id=space_id, arguments=args)


def browser_type(device_id: str, project: str, session_id: str, node_id: str, text: str, clear: bool = True, space_id: str | None = None, tab_id: str | None = None) -> dict[str, Any]:
    args = {"project": project, "session_id": session_id, "node_id": node_id, "text": text, "clear": clear}
    if tab_id is not None:
        args["tab_id"] = tab_id
    return _invoke(device_id=device_id, action="browser.type", project=project, space_id=space_id, arguments=args)


def browser_stop(device_id: str, project: str, session_id: str, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="browser.stop", project=project, space_id=space_id, arguments={"project": project, "session_id": session_id})


def computer_windows(device_id: str, project: str, max_items: int = 100, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="computer.windows", project=project, space_id=space_id, arguments={"project": project, "max_items": max_items})


def computer_active_window(device_id: str, project: str, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="computer.active_window", project=project, space_id=space_id, arguments={"project": project})


def computer_screenshot(device_id: str, project: str, mode: str = "desktop", space_id: str | None = None, include_preview: bool = False, handle: str | None = None, expected_pid: int | None = None) -> dict[str, Any]:
    arguments: dict[str, Any] = {"project": project, "mode": mode, "include_preview": include_preview}
    if handle is not None:
        arguments["handle"] = handle
    if expected_pid is not None:
        arguments["expected_pid"] = expected_pid
    return _invoke(device_id=device_id, action="computer.screenshot", project=project, space_id=space_id, arguments=arguments)


def computer_screen_info(device_id: str, project: str, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="computer.screen_info", project=project, space_id=space_id, arguments={"project": project})


def computer_clipboard_read(device_id: str, project: str, max_bytes: int = 65536, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="computer.clipboard_read", project=project, space_id=space_id, arguments={"project": project, "max_bytes": max_bytes})


def computer_focus_window(device_id: str, project: str, handle: str, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="computer.focus_window", project=project, space_id=space_id, arguments={"project": project, "handle": handle})


def computer_click(
    device_id: str, project: str, x: int | None = None, y: int | None = None,
    button: str = "left", clicks: int = 1, space_id: str | None = None,
    mode: str = "foreground", handle: str | None = None,
    expected_pid: int | None = None, control_text: str | None = None,
    control_name: str | None = None,
) -> dict[str, Any]:
    if mode == "background":
        arguments = {"project": project, "mode": mode, "handle": handle,
                     "expected_pid": expected_pid,
                     "button": button, "clicks": clicks}
        if control_text is not None:
            arguments["control_text"] = control_text
        if control_name is not None:
            arguments["control_name"] = control_name
        if x is not None:
            arguments["x"] = x
        if y is not None:
            arguments["y"] = y
    else:
        arguments = {"project": project, "x": x, "y": y,
                     "button": button, "clicks": clicks}
        if mode != "foreground":
            arguments["mode"] = mode
    return _invoke(device_id=device_id, action="computer.click",
                   project=project, space_id=space_id, arguments=arguments)


def computer_mouse_move(device_id: str, project: str, x: int, y: int, duration_ms: int = 0, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="computer.mouse_move", project=project, space_id=space_id, arguments={"project": project, "x": x, "y": y, "duration_ms": duration_ms})


def computer_drag(device_id: str, project: str, from_x: int, from_y: int, to_x: int, to_y: int, button: str = "left", duration_ms: int = 500, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="computer.drag", project=project, space_id=space_id, arguments={"project": project, "from_x": from_x, "from_y": from_y, "to_x": to_x, "to_y": to_y, "button": button, "duration_ms": duration_ms})


def computer_clipboard_write(device_id: str, project: str, text: str, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="computer.clipboard_write", project=project, space_id=space_id, arguments={"project": project, "text": text})


def computer_terminal_exec(
    device_id: str,
    argv: list[str] | None = None,
    command: str | None = None,
    shell: bool = False,
    cwd: str | None = None,
    timeout_seconds: int = 60,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Run a short device command; use computer_process_start for long jobs."""
    args: dict[str, Any] = {"shell": shell, "timeout_seconds": timeout_seconds}
    if cwd is not None:
        args["cwd"] = cwd
    if argv is not None:
        args["argv"] = argv
    if command is not None:
        args["command"] = command
    if env is not None:
        args["env"] = env
    return _invoke(device_id=device_id, action="computer.terminal_exec", arguments=args)


def computer_launch_app(device_id: str, project: str, application: str, args: list[str] | None = None, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="computer.launch_app", project=project, space_id=space_id, arguments={"project": project, "application": application, "args": args or []})


def computer_scroll(device_id: str, project: str, amount: int, horizontal: bool = False, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="computer.scroll", project=project, space_id=space_id, arguments={"project": project, "amount": amount, "horizontal": horizontal})


def computer_type(device_id: str, project: str, text: str, space_id: str | None = None, handle: str | None = None, expected_pid: int | None = None, mode: str = "background") -> dict[str, Any]:
    # Targeted background input only; no global SendInput fallback.
    arguments: dict[str, Any] = {"project": project, "text": text, "mode": mode}
    if handle is not None:
        arguments["handle"] = handle
    if expected_pid is not None:
        arguments["expected_pid"] = expected_pid
    return _invoke(device_id=device_id, action="computer.type", project=project, space_id=space_id, arguments=arguments)


def computer_hotkey(device_id: str, project: str, keys: list[str], space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="computer.hotkey", project=project, space_id=space_id, arguments={"project": project, "keys": keys})


def ordax_surface_status(device_id: str, space_id: str | None = None) -> dict[str, Any]:
    """Read the Native OrdaX Surface without inheriting the Windows MCP profile."""
    return _invoke(device_id=device_id, action="ordax.surface.status",
                   space_id=space_id, arguments={})


def ordax_surface_open(
    device_id: str, app_id: str, space_id: str | None = None,
) -> dict[str, Any]:
    """Open via the Product Device Native channel; only a visible receipt succeeds."""
    return _invoke(device_id=device_id, action="ordax.surface.open",
                   space_id=space_id, arguments={"appId": app_id})

def usb_list(device_id: str, space_id: str | None = None) -> dict[str, Any]:
    """Discover verified Owner DEV USB media; no Creator GUI or physical write."""
    return _invoke(device_id=device_id, action="usb.list", space_id=space_id, arguments={})


def usb_inspect(
    device_id: str, disk_number: int, serial: str, space_id: str | None = None,
) -> dict[str, Any]:
    """Inspect one exact USB disk and serial through the OS-owned read-only adapter."""
    return _invoke(
        device_id=device_id, action="usb.inspect", space_id=space_id,
        arguments={"disk_number": disk_number, "serial": serial},
    )


def computer_access_status(device_id: str, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="computer.access_status", space_id=space_id, arguments={})


def computer_file_stat(device_id: str, path: str, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="computer.file_stat", space_id=space_id, arguments={"path": path})


def computer_directory_list(
    device_id: str,
    path: str,
    max_depth: int = 2,
    max_entries: int = 500,
    include_hidden: bool = False,
    space_id: str | None = None,
) -> dict[str, Any]:
    return _invoke(
        device_id=device_id,
        action="computer.directory_list",
        space_id=space_id,
        arguments={
            "path": path,
            "max_depth": max_depth,
            "max_entries": max_entries,
            "include_hidden": include_hidden,
        },
    )


def computer_text_read(
    device_id: str,
    path: str,
    start_line: int = 1,
    end_line: int | None = None,
    space_id: str | None = None,
    sheet: str | None = None,
    cell_range: str | None = None,
    page_start: int | None = None,
    page_end: int | None = None,
) -> dict[str, Any]:
    arguments: dict[str, Any] = {"path": path, "start_line": start_line}
    if end_line is not None:
        arguments["end_line"] = end_line
    if sheet is not None:
        arguments["sheet"] = sheet
    if cell_range is not None:
        arguments["cell_range"] = cell_range
    if page_start is not None:
        arguments["page_start"] = page_start
    if page_end is not None:
        arguments["page_end"] = page_end
    return _invoke(device_id=device_id, action="computer.text_read", space_id=space_id, arguments=arguments)


def computer_text_read_batch(
    device_id: str,
    paths: list[str],
    max_total_bytes: int | None = None,
    space_id: str | None = None,
) -> dict[str, Any]:
    arguments: dict[str, Any] = {"paths": paths}
    if max_total_bytes is not None:
        arguments["max_total_bytes"] = max_total_bytes
    return _invoke(device_id=device_id, action="computer.text_read_batch", space_id=space_id, arguments=arguments)


def computer_transfer_begin(
    device_id: str,
    path: str,
    size_bytes: int,
    sha256: str,
    expected_sha256: str = "",
    create: bool = False,
    space_id: str | None = None,
) -> dict[str, Any]:
    arguments: dict[str, Any] = {"path": path, "size_bytes": size_bytes, "sha256": sha256, "create": create}
    if expected_sha256:
        arguments["expected_sha256"] = expected_sha256
    return _invoke(device_id=device_id, action="computer.transfer_begin", space_id=space_id, arguments=arguments)


def computer_transfer_chunk(
    device_id: str,
    transfer_id: str,
    offset: int,
    data_base64: str | None = None,
    text_utf8: str | None = None,
    space_id: str | None = None,
) -> dict[str, Any]:
    arguments: dict[str, Any] = {"transfer_id": transfer_id, "offset": offset}
    if data_base64 is not None:
        arguments["data_base64"] = data_base64
    if text_utf8 is not None:
        arguments["text_utf8"] = text_utf8
    return _invoke(device_id=device_id, action="computer.transfer_chunk", space_id=space_id, arguments=arguments)


def computer_transfer_status(device_id: str, transfer_id: str, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="computer.transfer_status", space_id=space_id, arguments={"transfer_id": transfer_id})


def computer_transfer_commit(device_id: str, transfer_id: str, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="computer.transfer_commit", space_id=space_id, arguments={"transfer_id": transfer_id})


def computer_transfer_abort(device_id: str, transfer_id: str, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="computer.transfer_abort", space_id=space_id, arguments={"transfer_id": transfer_id})


def computer_search(
    device_id: str,
    root: str,
    query: str,
    mode: str = "name",
    max_results: int = 100,
    max_depth: int = 6,
    include_hidden: bool = False,
    space_id: str | None = None,
    file_pattern: str | None = None,
    case_sensitive: bool = False,
) -> dict[str, Any]:
    arguments: dict[str, Any] = {
        "root": root,
        "query": query,
        "mode": mode,
        "max_results": max_results,
        "max_depth": max_depth,
        "include_hidden": include_hidden,
        "case_sensitive": case_sensitive,
    }
    if file_pattern is not None:
        arguments["file_pattern"] = file_pattern
    return _invoke(
        device_id=device_id,
        action="computer.search",
        space_id=space_id,
        arguments=arguments,
    )

def computer_processes(
    device_id: str,
    query: str = "",
    max_items: int = 200,
    space_id: str | None = None,
    include_metrics: bool = False,
) -> dict[str, Any]:
    arguments: dict[str, Any] = {"query": query, "max_items": max_items}
    if include_metrics:
        arguments["include_metrics"] = True
    return _invoke(
        device_id=device_id,
        action="computer.processes",
        space_id=space_id,
        arguments=arguments,
    )


def computer_system_metrics(
    device_id: str,
    space_id: str | None = None,
) -> dict[str, Any]:
    return _invoke(
        device_id=device_id,
        action="computer.system_metrics",
        space_id=space_id,
        arguments={},
    )


def forge_host_restart(
    device_id: str,
    edition: str,
    space_id: str | None = None,
) -> dict[str, Any]:

    return _invoke(
        device_id=device_id,
        action="forge.host_restart",
        space_id=space_id,
        arguments={
            "edition": edition,
        },
    )


def computer_terminate_process(
    device_id: str,
    pid: int,
    expected_name: str,
    force: bool = False,
    tree: bool = True,
    space_id: str | None = None,
) -> dict[str, Any]:
    return _invoke(
        device_id=device_id,
        action="computer.terminate_process",
        space_id=space_id,
        arguments={
            "pid": pid,
            "expected_name": expected_name,
            "force": force,
            "tree": tree,
        },
    )


def computer_text_write(
    device_id: str,
    path: str,
    content: str,
    expected_sha256: str = "",
    create: bool = False,
    space_id: str | None = None,
) -> dict[str, Any]:
    arguments: dict[str, Any] = {"path": path, "content": content, "create": create}
    if expected_sha256:
        arguments["expected_sha256"] = expected_sha256
    return _invoke(device_id=device_id, action="computer.text_write", space_id=space_id, arguments=arguments)


def computer_text_patch(
    device_id: str,
    path: str,
    expected_sha256: str,
    replacements: list[dict[str, Any]],
    space_id: str | None = None,
) -> dict[str, Any]:
    return _invoke(
        device_id=device_id,
        action="computer.text_patch",
        space_id=space_id,
        arguments={"path": path, "expected_sha256": expected_sha256, "replacements": replacements},
    )


def computer_directory_create(
    device_id: str,
    path: str,
    parents: bool = True,
    space_id: str | None = None,
) -> dict[str, Any]:
    return _invoke(
        device_id=device_id,
        action="computer.directory_create",
        space_id=space_id,
        arguments={"path": path, "parents": parents},
    )


def computer_path_move(
    device_id: str,
    source: str,
    destination: str,
    overwrite: bool = False,
    space_id: str | None = None,
) -> dict[str, Any]:
    return _invoke(
        device_id=device_id,
        action="computer.path_move",
        space_id=space_id,
        arguments={"source": source, "destination": destination, "overwrite": overwrite},
    )


def computer_path_remove(
    device_id: str,
    path: str,
    recursive: bool = False,
    space_id: str | None = None,
) -> dict[str, Any]:
    return _invoke(
        device_id=device_id,
        action="computer.path_remove",
        space_id=space_id,
        arguments={"path": path, "recursive": recursive},
    )


def blender_status(device_id: str, project: str, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="blender.live_status", project=project, space_id=space_id, arguments={"project": project})


def blender_scene_snapshot(device_id: str, project: str, max_objects: int = 200, object_names: list[str] | None = None, timeout_seconds: float = 45.0, space_id: str | None = None) -> dict[str, Any]:
    arguments: dict[str, Any] = {"project": project, "max_objects": max_objects, "timeout_seconds": timeout_seconds}
    if object_names is not None:
        arguments["object_names"] = object_names
    return _invoke(device_id=device_id, action="blender.live_scene_snapshot", project=project, space_id=space_id, arguments=arguments)


def blender_object_inspect(device_id: str, project: str, object_name: str | None = None, ordax_object_id: str | None = None, timeout_seconds: float = 30.0, space_id: str | None = None) -> dict[str, Any]:
    arguments: dict[str, Any] = {"project": project, "timeout_seconds": timeout_seconds}
    if object_name is not None:
        arguments["object_name"] = object_name
    if ordax_object_id is not None:
        arguments["ordax_object_id"] = ordax_object_id
    return _invoke(device_id=device_id, action="blender.live_object_inspect", project=project, space_id=space_id, arguments=arguments)


def blender_modeling_schema(device_id: str, project: str, space_id: str | None = None) -> dict[str, Any]:
    return _invoke(device_id=device_id, action="blender.live_modeling_schema", project=project, space_id=space_id, arguments={"project": project})


def blender_start(device_id: str, project: str, wait_seconds: float = 60.0, pid: int | None = None, adopt_blank: bool = False, space_id: str | None = None) -> dict[str, Any]:
    arguments: dict[str, Any] = {"project": project, "wait_seconds": wait_seconds, "adopt_blank": adopt_blank}
    if pid is not None:
        arguments["pid"] = pid
    return _invoke(device_id=device_id, action="blender.live_start", project=project, space_id=space_id, arguments=arguments)


def blender_transform(device_id: str, project: str, object_name: str | None = None, ordax_object_id: str | None = None, location: list[float] | None = None, rotation_euler: list[float] | None = None, scale: list[float] | None = None, dimensions: list[float] | None = None, timeout_seconds: float = 30.0, space_id: str | None = None) -> dict[str, Any]:
    arguments: dict[str, Any] = {"project": project, "timeout_seconds": timeout_seconds}
    values = {"object_name": object_name, "ordax_object_id": ordax_object_id, "location": location, "rotation_euler": rotation_euler, "scale": scale, "dimensions": dimensions}
    arguments.update({key: value for key, value in values.items() if value is not None})
    return _invoke(device_id=device_id, action="blender.live_object_transform", project=project, space_id=space_id, arguments=arguments)


def blender_create_primitive(device_id: str, project: str, name: str, primitive: str, location: list[float] | None = None, size: float | None = None, radius: float | None = None, depth: float | None = None, segments: int | None = None, timeout_seconds: float = 30.0, space_id: str | None = None) -> dict[str, Any]:
    arguments: dict[str, Any] = {"project": project, "name": name, "primitive": primitive, "timeout_seconds": timeout_seconds}
    values = {"location": location, "size": size, "radius": radius, "depth": depth, "segments": segments}
    arguments.update({key: value for key, value in values.items() if value is not None})
    return _invoke(device_id=device_id, action="blender.live_create_primitive", project=project, space_id=space_id, arguments=arguments)


def blender_rig_create(
    device_id: str,
    project: str,
    name: str,
    bones: list[dict[str, Any]],
    location: list[float] | None = None,
    timeout_seconds: float = 60.0,
    space_id: str | None = None,
) -> dict[str, Any]:
    """Use canonical Product MCP dispatch; this does not register a public tool."""
    arguments: dict[str, Any] = {
        "project": project, "name": name, "bones": bones,
        "timeout_seconds": timeout_seconds,
    }
    if location is not None:
        arguments["location"] = location
    return _invoke(
        device_id=device_id, action="blender.live_rig_create",
        project=project, space_id=space_id, arguments=arguments,
    )


def blender_apply_material(device_id: str, project: str, material_name: str, object_name: str | None = None, ordax_object_id: str | None = None, base_color: list[float] | None = None, roughness: float = 0.4, metallic: float = 0.0, transmission: float = 0.0, alpha: float = 1.0, ior: float = 1.45, surface_render_method: str | None = None, transparency_overlap: bool = True, timeout_seconds: float = 30.0, space_id: str | None = None) -> dict[str, Any]:
    arguments: dict[str, Any] = {"project": project, "material_name": material_name, "roughness": roughness, "metallic": metallic, "transmission": transmission, "alpha": alpha, "ior": ior, "transparency_overlap": transparency_overlap, "timeout_seconds": timeout_seconds}
    values = {"object_name": object_name, "ordax_object_id": ordax_object_id, "base_color": base_color, "surface_render_method": surface_render_method}
    arguments.update({key: value for key, value in values.items() if value is not None})
    return _invoke(device_id=device_id, action="blender.live_material_apply", project=project, space_id=space_id, arguments=arguments)


def blender_save(device_id: str, project: str, target_path: str | None = None, timeout_seconds: float = 120.0, space_id: str | None = None) -> dict[str, Any]:
    arguments: dict[str, Any] = {"project": project, "timeout_seconds": timeout_seconds}
    if target_path is not None:
        arguments["target_path"] = target_path
    return _invoke(device_id=device_id, action="blender.live_save", project=project, space_id=space_id, arguments=arguments)
