"""Bounded UI Automation activation without global mouse, keyboard or focus.

Decision D5: UI Automation is the official background-click path. The
implementation uses comtypes (pure Python, no native code) with the type
library embedded in UIAutomationCore.dll. Raw ctypes COM vtables were
proven wrong on this machine: a probe calling CreatePropertyCondition at
the remembered vtable slot dereferenced the property id (access
violation reading 0x7535) and the walker slots returned garbage
HRESULTs, while the same calls through the generated TLB work
end-to-end (ElementFromHandle, FindAll by Name, Invoke, ElementFromPoint,
all verified live on the device 2026-12-07). The generated TLB is the
single source of truth for the vtable layout.

Only the exact top-level window HANDLE and PID observed by computer.windows
may be used. A click is mapped to the element's own activation pattern,
in this order: Invoke, ExpandCollapse (expand when collapsed, collapse
when expanded), Toggle, SelectionItem. One exception: a native Win32
BUTTON element goes through BM_CLICK instead of UIA Invoke, because
Invoke focuses the control and activates its window (proven live
2026-12-07: GetForegroundWindow became the button, while BM_CLICK from
the caller's thread left the foreground alone and still delivered
BN_CLICKED). Elements with no activation pattern fail closed with a
dedicated error; a point that lands on another window's element fails
closed too -- point clicks first take the authoritative Win32 hit test
(WindowFromPoint), because UIA hit-testing lags z-order changes. A
dispatched activation is not evidence that the application completed
the requested work.
"""
from __future__ import annotations

import ctypes
import os
from ctypes import wintypes

from .computer_background_input import UnsupportedBackgroundTarget

GA_ROOT = 2
SMTO_ABORTIFHUNG = 0x0002
SMTO_BLOCK = 0x0001
MESSAGE_TIMEOUT_MS = 2000
_MAX_WALK_DEPTH = 64
_CLSID_CUI_AUTOMATION = "{FF48DBA4-60EF-4201-AA87-54103EEF594E}"
_UIA_TLB = ("System32", "UIAutomationCore.dll")

# The generated TLB doubles some names (for example
# UIA_ExpandCollapseExpandCollapseStatePropertyId); the aliases below
# keep the call sites readable while the TLB stays canonical.
_UIA = None


def _load_uia():
    """Load the generated UIAutomationClient module once per process."""
    global _UIA
    if _UIA is not None:
        return _UIA
    import comtypes.client

    system_root = os.environ.get("SystemRoot") or r"C:\Windows"
    tlb = os.path.join(system_root, *_UIA_TLB)
    _UIA = comtypes.client.GetModule(tlb)
    return _UIA


def _com_init():
    """Initialise COM for this thread; returns True when we own it."""
    import comtypes

    try:
        comtypes.CoInitialize()
    except OSError as error:
        # RPC_E_CHANGED_MODE (0x80010106): the thread already runs COM in
        # another apartment. UIA still works there; just do not uninitialise.
        if getattr(error, "winerror", None) == -2147417850:
            return False
        raise UnsupportedBackgroundTarget(
            "background_click_uia_init_failed"
        ) from error
    return True


def validate_click_request(payload: dict) -> tuple[int, int, str | None, int | None, int | None]:
    """Reject every ambiguous or global-input payload before touching UIA."""
    allowed = {"handle", "expected_pid", "mode", "button", "clicks",
               "control_name", "x", "y"}
    if not isinstance(payload, dict) or set(payload) - allowed:
        raise UnsupportedBackgroundTarget("background_click_invalid_arguments")
    if payload.get("mode") != "background":
        raise UnsupportedBackgroundTarget("background_click_mode_required")
    if payload.get("button", "left") != "left" or payload.get("clicks", 1) != 1:
        raise UnsupportedBackgroundTarget("background_click_left_single_click_only")
    handle = payload.get("handle")
    if type(handle) is not str or not handle.startswith("0x"):
        raise UnsupportedBackgroundTarget("background_target_handle_required")
    try:
        hwnd = int(handle, 16)
    except ValueError as error:
        raise UnsupportedBackgroundTarget("background_target_handle_invalid") from error
    if not 0 < hwnd < (1 << (ctypes.sizeof(ctypes.c_void_p) * 8)):
        raise UnsupportedBackgroundTarget("background_target_handle_invalid")
    pid = payload.get("expected_pid")
    if type(pid) is not int or not 0 < pid <= 0xFFFFFFFF:
        raise UnsupportedBackgroundTarget("background_target_pid_required")
    name = payload.get("control_name")
    has_name = name is not None
    has_point = payload.get("x") is not None or payload.get("y") is not None
    if has_name and has_point:
        raise UnsupportedBackgroundTarget("background_click_target_ambiguous")
    if not has_name and not has_point:
        raise UnsupportedBackgroundTarget("background_click_target_required")
    if has_name:
        if (type(name) is not str or not 1 <= len(name) <= 128
                or any(ord(c) < 0x20 or 0xD800 <= ord(c) <= 0xDFFF for c in name)):
            raise UnsupportedBackgroundTarget("background_click_exact_name_required")
        return hwnd, pid, name, None, None
    x = payload.get("x")
    y = payload.get("y")
    if type(x) is not int or type(y) is not int or x < 0 or y < 0:
        raise UnsupportedBackgroundTarget("background_click_point_invalid")
    return hwnd, pid, None, x, y


def _user32():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetClientRect.restype = wintypes.BOOL
    user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user32.ClientToScreen.restype = wintypes.BOOL
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.SendMessageTimeoutW.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
        wintypes.UINT, wintypes.UINT, ctypes.POINTER(wintypes.DWORD),
    ]
    user32.SendMessageTimeoutW.restype = wintypes.LPARAM
    return user32


def _owner(user32, window: int) -> int:
    result = wintypes.DWORD()
    if not user32.IsWindow(window):
        raise UnsupportedBackgroundTarget("background_target_closed")
    if not user32.GetWindowThreadProcessId(window, ctypes.byref(result)):
        raise UnsupportedBackgroundTarget("background_target_no_process")
    return int(result.value)


_BM_CLICK = 0x00F5


def _click_native_button(user32, hwnd: int) -> str:
    """BM_CLICK a native Win32 button without moving focus.

    UIA Invoke on a native button focuses the control and activates its
    window (proven live 2026-12-07: GetForegroundWindow became the
    button). BM_CLICK sent from the caller's thread leaves the
    foreground alone and still delivers BN_CLICKED (same probe).
    """
    result = wintypes.DWORD(0)
    sent = user32.SendMessageTimeoutW(
        hwnd, _BM_CLICK, 0, 0, SMTO_ABORTIFHUNG | SMTO_BLOCK,
        MESSAGE_TIMEOUT_MS, ctypes.byref(result))
    if not sent:
        raise UnsupportedBackgroundTarget("background_click_invoke_failed")
    return "Win32.BM_CLICK"


def _native_button_hwnd(uia, user32, element, pid: int) -> int | None:
    """HWND of a native Win32 BUTTON element, else None.

    Only a real Button-class child window of the expected process takes
    this path; everything else (Chromium content has no native HWND per
    element) keeps the UIA activation patterns.
    """
    try:
        control_type = _property(element, uia.UIA_ControlTypePropertyId)
        if control_type != uia.UIA_ButtonControlTypeId:
            return None
        class_name = _property(element, uia.UIA_ClassNamePropertyId)
        if class_name != "Button":
            return None
        hwnd = _property(element, uia.UIA_NativeWindowHandlePropertyId)
    except UnsupportedBackgroundTarget:
        return None
    if type(hwnd) is not int or hwnd <= 0:
        return None
    if not user32.IsWindow(hwnd):
        return None
    if _owner(user32, hwnd) != pid:
        return None
    return hwnd


def _property(element, prop_id):
    """Read one UIA property; None when the provider has no value."""
    try:
        return element.GetCurrentPropertyValue(prop_id)
    except Exception as error:  # COMError and friends: provider unavailable
        raise UnsupportedBackgroundTarget(
            "background_click_element_unavailable"
        ) from error


def _pattern(element, uia, pattern_id, interface):
    """Return the pattern object, or None when the element lacks it."""
    import comtypes

    try:
        raw = element.GetCurrentPattern(pattern_id)
    except comtypes.COMError:
        return None
    if not raw:
        # UIA may answer S_OK with a NULL pattern for unsupported patterns.
        return None
    try:
        return raw.QueryInterface(interface)
    except (comtypes.COMError, ValueError):
        # ValueError: NULL COM pointer access on a NULL pattern wrapper.
        return None


def _activate(uia, element) -> str:
    """Map a click to the element's own activation pattern, in order."""
    pattern = _pattern(element, uia, uia.UIA_InvokePatternId,
                       uia.IUIAutomationInvokePattern)
    if pattern is not None:
        try:
            pattern.Invoke()
        except Exception as error:
            raise UnsupportedBackgroundTarget(
                "background_click_invoke_failed"
            ) from error
        return "UIAutomation.Invoke"

    pattern = _pattern(element, uia, uia.UIA_ExpandCollapsePatternId,
                       uia.IUIAutomationExpandCollapsePattern)
    if pattern is not None:
        state = _property(
            element, uia.UIA_ExpandCollapseExpandCollapseStatePropertyId)
        try:
            if state == uia.ExpandCollapseState_Collapsed:
                pattern.Expand()
                return "UIAutomation.ExpandCollapse.Expand"
            if state in (uia.ExpandCollapseState_Expanded,
                         uia.ExpandCollapseState_PartiallyExpanded):
                pattern.Collapse()
                return "UIAutomation.ExpandCollapse.Collapse"
        except Exception as error:
            raise UnsupportedBackgroundTarget(
                "background_click_invoke_failed"
            ) from error
        raise UnsupportedBackgroundTarget("background_click_control_not_activatable")

    pattern = _pattern(element, uia, uia.UIA_TogglePatternId,
                       uia.IUIAutomationTogglePattern)
    if pattern is not None:
        try:
            pattern.Toggle()
        except Exception as error:
            raise UnsupportedBackgroundTarget(
                "background_click_invoke_failed"
            ) from error
        return "UIAutomation.Toggle"

    pattern = _pattern(element, uia, uia.UIA_SelectionItemPatternId,
                       uia.IUIAutomationSelectionItemPattern)
    if pattern is not None:
        try:
            pattern.Select()
        except Exception as error:
            raise UnsupportedBackgroundTarget(
                "background_click_invoke_failed"
            ) from error
        return "UIAutomation.SelectionItem"

    raise UnsupportedBackgroundTarget("background_click_control_not_activatable")


def _resolve_by_name(uia, automation, root_element, name: str):
    condition = automation.CreatePropertyCondition(uia.UIA_NamePropertyId, name)
    try:
        found = root_element.FindAll(uia.TreeScope_Subtree, condition)
    except Exception as error:
        raise UnsupportedBackgroundTarget(
            "background_click_element_unavailable"
        ) from error
    if found.Length == 0:
        raise UnsupportedBackgroundTarget("background_click_element_not_found")
    if found.Length > 1:
        raise UnsupportedBackgroundTarget("background_click_ambiguous_element")
    return found.GetElement(0)


def _resolve_by_point(uia, automation, user32, root_element, root_hwnd: int,
                      pid: int, x: int, y: int):
    rect = wintypes.RECT()
    if not user32.GetClientRect(root_hwnd, ctypes.byref(rect)):
        raise UnsupportedBackgroundTarget("background_target_closed")
    width = int(rect.right - rect.left)
    height = int(rect.bottom - rect.top)
    if x >= width or y >= height:
        raise UnsupportedBackgroundTarget("background_click_point_outside_window")
    point = wintypes.POINT(x, y)
    if not user32.ClientToScreen(root_hwnd, ctypes.byref(point)):
        raise UnsupportedBackgroundTarget("background_target_closed")
    # Authoritative Win32 hit test first: the topmost window at the point
    # must belong to the requested root. UIA hit-testing lags z-order
    # changes, so it cannot prove this alone (proven live 2026-12-07:
    # ElementFromPoint returned the covered button while the cover was
    # already on top at the Win32 level, and vice versa).
    hit = user32.WindowFromPoint(point)
    if not hit or int(user32.GetAncestor(hit, GA_ROOT)) != root_hwnd:
        raise UnsupportedBackgroundTarget("background_click_point_outside_target")
    try:
        element = automation.ElementFromPoint(uia.tagPOINT(point.x, point.y))
    except Exception as error:
        raise UnsupportedBackgroundTarget(
            "background_click_element_unavailable"
        ) from error
    if element is None:
        raise UnsupportedBackgroundTarget("background_click_element_not_found")
    if _property(element, uia.UIA_ProcessIdPropertyId) != pid:
        raise UnsupportedBackgroundTarget("background_click_point_outside_target")
    # The point may land on a covering window; only accept elements whose
    # ancestor chain tops out at the requested root window. Any failure
    # to prove membership fails closed as "outside target": the
    # WindowFromPoint check above already established the point is over
    # the target, so a walk failure means a stale tree or a dying
    # provider, and guessing would click the wrong element.
    try:
        # comtypes exposes get_RawViewWalker as the RawViewWalker property.
        walker = automation.RawViewWalker
        current = element
        for _ in range(_MAX_WALK_DEPTH):
            if automation.CompareElements(current, root_element):
                return element
            parent = walker.GetParentElement(current)
            if parent is None:
                break
            current = parent
    except Exception as error:
        raise UnsupportedBackgroundTarget(
            "background_click_point_outside_target"
        ) from error
    raise UnsupportedBackgroundTarget("background_click_point_outside_target")


def click_background_uia(payload: dict) -> dict:
    """Activate exactly one UI Automation element, without global input.

    Native Win32 buttons go through BM_CLICK (UIA Invoke would focus
    them and steal the foreground); everything else uses the element's
    own UIA activation pattern. No fallback for elements without an
    activation pattern, for points outside the target window, or for
    minimized windows. A dispatched activation is not evidence that the
    application completed the requested work.
    """
    hwnd, pid, name, x, y = validate_click_request(payload)
    if os.name != "nt":
        raise UnsupportedBackgroundTarget("background_input_windows_only")

    user32 = _user32()
    if _owner(user32, hwnd) != pid or int(user32.GetAncestor(hwnd, GA_ROOT)) != hwnd:
        raise UnsupportedBackgroundTarget("background_target_identity_changed")
    if user32.IsIconic(hwnd):
        raise UnsupportedBackgroundTarget("background_click_window_minimized")

    import comtypes

    uia = _load_uia()
    owned = _com_init()
    try:
        automation = comtypes.client.CreateObject(
            _CLSID_CUI_AUTOMATION, interface=uia.IUIAutomation)
        try:
            root_element = automation.ElementFromHandle(hwnd)
        except Exception as error:
            raise UnsupportedBackgroundTarget(
                "background_click_element_unavailable"
            ) from error
        if _property(root_element, uia.UIA_ProcessIdPropertyId) != pid:
            raise UnsupportedBackgroundTarget("background_target_identity_changed")
        if name is not None:
            element = _resolve_by_name(uia, automation, root_element, name)
            target = {"control_name": name}
        else:
            element = _resolve_by_point(
                uia, automation, user32, root_element, hwnd, pid, x, y)
            target = {"point": {"x": x, "y": y}}
        if _property(element, uia.UIA_IsEnabledPropertyId) is False:
            raise UnsupportedBackgroundTarget("background_click_control_disabled")
        button_hwnd = _native_button_hwnd(uia, user32, element, pid)
        if button_hwnd is not None:
            control = _click_native_button(user32, button_hwnd)
        else:
            control = _activate(uia, element)
        element_name = _property(element, uia.UIA_NamePropertyId)
        control_type = _property(element, uia.UIA_ControlTypePropertyId)
        return {
            "mode": "background",
            "control": control,
            "handle": f"0x{hwnd:X}",
            "expected_pid": pid,
            "element_name": element_name,
            "element_control_type_id": control_type,
            "action_dispatched": True,
            "side_effect_verified": False,
            **target,
        }
    finally:
        if owned:
            comtypes.CoUninitialize()
