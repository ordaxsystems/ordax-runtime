from __future__ import annotations

from functools import wraps
from typing import Any, Callable

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from . import product_mcp_handlers as handlers
from .product_action_scope import DEVICE_SCOPED_ACTIONS
from .product_mcp import PRODUCT_MCP_TOOLS


# The executable Product MCP is composed here. The large handler module remains
# transport-neutral implementation during migration; this file owns the MCP
# contract and therefore owns the device-vs-project scope visible to clients.
mcp = FastMCP("OrdaX MCP Remote (legacy)")

# Kept patchable for focused unit tests and local embedding. Delegated handlers
# synchronize this reference immediately before use.
ProductRemoteClient = handlers.ProductRemoteClient


def _sync_remote_client() -> None:
    handlers.ProductRemoteClient = ProductRemoteClient


def _delegate(function: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(function)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        _sync_remote_client()
        return function(*args, **kwargs)

    return wrapped


def _invoke(
    *,
    device_id: str,
    action: str,
    space_id: str | None = None,
    arguments: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if action not in DEVICE_SCOPED_ACTIONS:
        raise RuntimeError(f"device-scoped MCP attempted non-device action: {action}")
    _sync_remote_client()
    return handlers._invoke(
        device_id=device_id,
        action=action,
        project=None,
        space_id=space_id,
        arguments=arguments,
    )


def _register_delegate(name: str, *, annotations: ToolAnnotations | None = None) -> None:
    function = _delegate(getattr(handlers, name))
    globals()[name] = function
    mcp.tool(annotations=annotations)(function)


# Media operations use exact device grant, not a GitHub project or shell.
@mcp.tool()
def usb_list(
    device_id: str,
    space_id: str | None = None,
) -> dict[str, Any]:
    return _invoke(
        device_id=device_id, action="usb.list", space_id=space_id, arguments={},
    )


@mcp.tool()
def usb_inspect(
    device_id: str,
    disk_number: int,
    serial: str,
    space_id: str | None = None,
) -> dict[str, Any]:
    return _invoke(
        device_id=device_id, action="usb.inspect", space_id=space_id,
        arguments={"disk_number": disk_number, "serial": serial},
    )


# Product/account discovery remains unchanged.
_register_delegate("product_session")
_register_delegate("product_targets")
_register_delegate("product_action_status", annotations=ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False,
))

# Every tool with an explicit Product MCP wrapper is excluded from the generic
# handler loop. This keeps USB and device-desktop registration single-owner.
_EXPLICIT_TOOL_NAMES = {
    "usb_list",
    "usb_inspect",
    "computer_windows",
    "computer_active_window",
    "computer_screenshot",
    "computer_screen_info",
    "computer_clipboard_read",
    "computer_focus_window",
    "computer_click",
    "computer_mouse_move",
    "computer_drag",
    "computer_clipboard_write",
    "computer_launch_app",
    "computer_terminal_exec",
    "computer_scroll",
    "computer_type",
    "computer_hotkey",
}

for _tool in PRODUCT_MCP_TOOLS:
    if _tool.name not in _EXPLICIT_TOOL_NAMES:
        _register_delegate(_tool.name)


@mcp.tool()
def computer_windows(
    device_id: str,
    max_items: int = 100,
    space_id: str | None = None,
) -> dict[str, Any]:
    return _invoke(
        device_id=device_id,
        action="computer.windows",
        space_id=space_id,
        arguments={"max_items": max_items},
    )


@mcp.tool()
def computer_active_window(
    device_id: str,
    space_id: str | None = None,
) -> dict[str, Any]:
    return _invoke(
        device_id=device_id,
        action="computer.active_window",
        space_id=space_id,
        arguments={},
    )


@mcp.tool()
def computer_screenshot(
    device_id: str,
    mode: str = "desktop",
    space_id: str | None = None,
    include_preview: bool = False,
    handle: str | None = None,
    expected_pid: int | None = None,
) -> dict[str, Any]:
    arguments: dict[str, Any] = {"mode": mode, "include_preview": include_preview}
    if handle is not None:
        arguments["handle"] = handle
    if expected_pid is not None:
        arguments["expected_pid"] = expected_pid
    return _invoke(
        device_id=device_id,
        action="computer.screenshot",
        space_id=space_id,
        arguments=arguments,
    )


@mcp.tool()
def computer_screen_info(
    device_id: str,
    space_id: str | None = None,
) -> dict[str, Any]:
    return _invoke(
        device_id=device_id,
        action="computer.screen_info",
        space_id=space_id,
        arguments={},
    )


@mcp.tool()
def computer_clipboard_read(
    device_id: str,
    max_bytes: int = 65536,
    space_id: str | None = None,
) -> dict[str, Any]:
    return _invoke(
        device_id=device_id,
        action="computer.clipboard_read",
        space_id=space_id,
        arguments={"max_bytes": max_bytes},
    )


@mcp.tool()
def computer_focus_window(
    device_id: str,
    handle: str,
    space_id: str | None = None,
) -> dict[str, Any]:
    return _invoke(
        device_id=device_id,
        action="computer.focus_window",
        space_id=space_id,
        arguments={"handle": handle},
    )


@mcp.tool()
def computer_click(
    device_id: str,
    x: int | None = None,
    y: int | None = None,
    button: str = "left",
    clicks: int = 1,
    space_id: str | None = None,
    mode: str = "foreground",
    handle: str | None = None,
    expected_pid: int | None = None,
    control_text: str | None = None,
    control_name: str | None = None,
) -> dict[str, Any]:
    if mode == "background":
        arguments: dict[str, Any] = {
            "mode": "background", "handle": handle,
            "expected_pid": expected_pid,
            "button": button, "clicks": clicks,
        }
        # Only the targeting the caller actually chose travels; the
        # action layer fails closed when none is present.
        if control_text is not None:
            arguments["control_text"] = control_text
        if control_name is not None:
            arguments["control_name"] = control_name
        if x is not None:
            arguments["x"] = x
        if y is not None:
            arguments["y"] = y
    else:
        arguments = {"x": x, "y": y, "button": button, "clicks": clicks}
        if mode != "foreground":
            arguments["mode"] = mode
    return _invoke(
        device_id=device_id,
        action="computer.click",
        space_id=space_id,
        arguments=arguments,
    )


@mcp.tool()
def computer_mouse_move(
    device_id: str,
    x: int,
    y: int,
    duration_ms: int = 0,
    space_id: str | None = None,
) -> dict[str, Any]:
    return _invoke(
        device_id=device_id,
        action="computer.mouse_move",
        space_id=space_id,
        arguments={"x": x, "y": y, "duration_ms": duration_ms},
    )


@mcp.tool()
def computer_drag(
    device_id: str,
    from_x: int,
    from_y: int,
    to_x: int,
    to_y: int,
    button: str = "left",
    duration_ms: int = 500,
    space_id: str | None = None,
) -> dict[str, Any]:
    return _invoke(
        device_id=device_id,
        action="computer.drag",
        space_id=space_id,
        arguments={
            "from_x": from_x,
            "from_y": from_y,
            "to_x": to_x,
            "to_y": to_y,
            "button": button,
            "duration_ms": duration_ms,
        },
    )


@mcp.tool()
def computer_clipboard_write(
    device_id: str,
    text: str,
    space_id: str | None = None,
) -> dict[str, Any]:
    return _invoke(
        device_id=device_id,
        action="computer.clipboard_write",
        space_id=space_id,
        arguments={"text": text},
    )


@mcp.tool()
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


@mcp.tool()
def computer_launch_app(
    device_id: str,
    application: str,
    args: list[str] | None = None,
    space_id: str | None = None,
) -> dict[str, Any]:
    return _invoke(
        device_id=device_id,
        action="computer.launch_app",
        space_id=space_id,
        arguments={"application": application, "args": args or []},
    )


@mcp.tool()
def computer_scroll(
    device_id: str,
    amount: int,
    horizontal: bool = False,
    space_id: str | None = None,
) -> dict[str, Any]:
    return _invoke(
        device_id=device_id,
        action="computer.scroll",
        space_id=space_id,
        arguments={"amount": amount, "horizontal": horizontal},
    )


@mcp.tool()
def computer_type(
    device_id: str,
    text: str,
    space_id: str | None = None,
    handle: str | None = None,
    expected_pid: int | None = None,
    mode: str = "background",
) -> dict[str, Any]:
    # Targeted background input only; no global SendInput fallback.
    # handle/expected_pid identify the exact top-level window; without them
    # the device action fails closed with background_target_handle_required.
    arguments: dict[str, Any] = {"text": text, "mode": mode}
    if handle is not None:
        arguments["handle"] = handle
    if expected_pid is not None:
        arguments["expected_pid"] = expected_pid
    return _invoke(
        device_id=device_id,
        action="computer.type",
        space_id=space_id,
        arguments=arguments,
    )


@mcp.tool()
def computer_hotkey(
    device_id: str,
    keys: list[str],
    space_id: str | None = None,
) -> dict[str, Any]:
    return _invoke(
        device_id=device_id,
        action="computer.hotkey",
        space_id=space_id,
        arguments={"keys": keys},
    )


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
