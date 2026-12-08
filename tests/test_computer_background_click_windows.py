"""Live UI Automation activation on a real window, without moving the mouse.

The window lives on a worker thread that pumps messages (UIA providers
answer on the thread that created the window); the clicks run on the
test thread, exactly like the DevAgent calling from its action thread.
UIA does not expose the children of a window that was never shown, so
the tests show the window without activation (SW_SHOWNOACTIVATE) and
hide it again. Nothing here takes the foreground: the assertions check
the target window never becomes foreground, not that the user stayed
put (the user may switch apps mid-test). Native Win32 buttons are resolved through UIA but clicked with BM_CLICK, because UIA Invoke would focus them and take the foreground.
"""
from __future__ import annotations

import ctypes
import os
import tempfile
import threading
import time
import unittest
from ctypes import wintypes

from ordax_dev_agent.computer_background_click import click_background_uia
from ordax_dev_agent.computer_background_input import UnsupportedBackgroundTarget

try:
    import comtypes  # noqa: F401  (dependency of the module under test)
except ImportError:  # pragma: no cover - exercised on Windows with the dep
    comtypes = None

_WM_COMMAND = 0x0111
_WM_DESTROY = 0x0002
_WM_CLOSE = 0x0010
_BN_CLICKED = 0
_WS_OVERLAPPEDWINDOW = 0x00CF0000
_WS_CHILD = 0x40000000
_WS_VISIBLE = 0x10000000
_BS_PUSHBUTTON = 0x00000000
_SW_SHOWNOACTIVATE = 4
_SW_HIDE = 0
_SW_MINIMIZE = 6
_GA_ROOT = 2
_HWND_TOPMOST = -1
_HWND_NOTOPMOST = -2
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOACTIVATE = 0x0010
_ID_BUTTON = 1001
_CLASS = "OrdaxUiaClickTest"
_TITLE = "Ordax UIA Click Test"
_MARKER = os.path.join(tempfile.gettempdir(), "ordax-uia-click-marker.txt")

# wintypes has no LRESULT; a window procedure returns a signed pointer-sized int.
_WNDPROC_TYPE = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_USER32 = None
_KERNEL32 = None
_COVER_HWND = None


def _load_user32():
    global _USER32, _KERNEL32
    if _USER32 is not None:
        return _USER32
    # GetModuleHandleW lives in kernel32, not user32.
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    _KERNEL32 = kernel32
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wintypes.WORD
    user32.DefWindowProcW.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = ctypes.c_ssize_t
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostQuitMessage.restype = None
    user32.GetMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = ctypes.c_int
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.TranslateMessage.restype = wintypes.BOOL
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = ctypes.c_ssize_t
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    user32.SetWindowPos.argtypes = [
        wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user32.ScreenToClient.restype = wintypes.BOOL
    user32.EnableWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
    user32.EnableWindow.restype = wintypes.BOOL
    user32.IsWindowEnabled.argtypes = [wintypes.HWND]
    user32.IsWindowEnabled.restype = wintypes.BOOL
    user32.PostMessageW.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    _USER32 = user32
    return user32


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT), ("style", wintypes.UINT),
        ("lpfnWndProc", _WNDPROC_TYPE), ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
        # wintypes has no HCURSOR; a cursor handle is the same kind as an icon handle.
        ("hIcon", wintypes.HICON), ("hCursor", wintypes.HICON),
        ("hbrBackground", wintypes.HBRUSH), ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HICON),
    ]


def _wndproc(hwnd, msg, wparam, lparam):
    user32 = _load_user32()
    if (msg == _WM_COMMAND and (wparam >> 16) == _BN_CLICKED
            and (wparam & 0xFFFF) == _ID_BUTTON):
        with open(_MARKER, "w", encoding="utf-8") as handle:
            handle.write("clicked")
        return 0
    if msg == _WM_DESTROY:
        user32.PostQuitMessage(0)
        return 0
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


_WNDPROC_CB = _WNDPROC_TYPE(_wndproc)


def _register_class(user32):
    cls = _WNDCLASSEXW()
    cls.cbSize = ctypes.sizeof(_WNDCLASSEXW)
    cls.lpfnWndProc = _WNDPROC_CB
    cls.hInstance = _KERNEL32.GetModuleHandleW(None)
    cls.lpszClassName = _CLASS
    if not user32.RegisterClassExW(ctypes.byref(cls)):
        if ctypes.get_last_error() != 1410:  # ERROR_CLASS_ALREADY_EXISTS
            raise ctypes.WinError(ctypes.get_last_error())


def _window_thread(ready, state, stopped):
    global _COVER_HWND
    user32 = _load_user32()
    _register_class(user32)
    root = user32.CreateWindowExW(0, _CLASS, _TITLE, _WS_OVERLAPPEDWINDOW,
                                  200, 200, 320, 200, None, None, None, None)
    child = user32.CreateWindowExW(0, "BUTTON", "CLICK-ME",
                                   _WS_CHILD | _WS_VISIBLE | _BS_PUSHBUTTON,
                                   20, 20, 120, 30, root, _ID_BUTTON, None, None)
    _COVER_HWND = user32.CreateWindowExW(0, _CLASS, "Cover",
                                         _WS_OVERLAPPEDWINDOW,
                                         200, 200, 320, 200, None, None, None, None)
    state["root"] = root
    state["child"] = child
    ready.set()
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
    stopped.set()


@unittest.skipUnless(os.name == "nt", "Windows only")
@unittest.skipUnless(comtypes is not None, "comtypes not installed")
class LiveUiaClickTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._ready = threading.Event()
        cls._stopped = threading.Event()
        cls._state = {}
        cls._thread = threading.Thread(
            target=_window_thread,
            args=(cls._ready, cls._state, cls._stopped), daemon=True)
        cls._thread.start()
        if not cls._ready.wait(timeout=10):
            raise RuntimeError("test window thread did not start")
        cls.root = cls._state["root"]
        cls.child = cls._state["child"]
        assert cls.root and cls.child

    @classmethod
    def tearDownClass(cls):
        user32 = _load_user32()
        user32.PostMessageW(cls.root, _WM_CLOSE, 0, 0)
        cls._stopped.wait(timeout=10)
        cls._thread.join(timeout=10)

    def setUp(self):
        if os.path.exists(_MARKER):
            os.unlink(_MARKER)

    def tearDown(self):
        user32 = _load_user32()
        user32.ShowWindow(_COVER_HWND, _SW_HIDE)
        user32.ShowWindow(self.root, _SW_HIDE)

    def _payload(self, **overrides):
        payload = {"mode": "background", "handle": f"0x{self.root:X}",
                   "expected_pid": os.getpid()}
        payload.update(overrides)
        return payload

    def _cursor_and_foreground(self):
        user32 = _load_user32()
        point = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        return (point.x, point.y), user32.GetForegroundWindow()

    def _button_center_client(self):
        user32 = _load_user32()
        rect = wintypes.RECT()
        self.assertTrue(user32.GetWindowRect(self.child, ctypes.byref(rect)))
        point = wintypes.POINT((rect.left + rect.right) // 2,
                               (rect.top + rect.bottom) // 2)
        self.assertTrue(user32.ScreenToClient(self.root, ctypes.byref(point)))
        return point.x, point.y

    def _button_center_screen(self):
        user32 = _load_user32()
        rect = wintypes.RECT()
        self.assertTrue(user32.GetWindowRect(self.child, ctypes.byref(rect)))
        return (rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2

    def _raise(self, hwnd):
        # TOPMOST without activation: makes the window hittable on a busy
        # desktop (another app may cover it) without stealing the
        # foreground or moving the mouse.
        user32 = _load_user32()
        self.assertTrue(user32.SetWindowPos(
            hwnd, _HWND_TOPMOST, 0, 0, 0, 0,
            _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE))

    def _unraise(self, hwnd):
        user32 = _load_user32()
        self.assertTrue(user32.SetWindowPos(
            hwnd, _HWND_NOTOPMOST, 0, 0, 0, 0,
            _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE))

    def test_invoke_by_name_on_visible_window_without_activation(self):
        user32 = _load_user32()
        user32.ShowWindow(self.root, _SW_SHOWNOACTIVATE)
        try:
            before_cursor, before_foreground = self._cursor_and_foreground()
            receipt = click_background_uia(self._payload(control_name="CLICK-ME"))
            after_cursor, after_foreground = self._cursor_and_foreground()
            self.assertEqual(receipt["mode"], "background")
            self.assertEqual(receipt["control"], "Win32.BM_CLICK")
            self.assertEqual(receipt["handle"], f"0x{self.root:X}")
            self.assertEqual(receipt["expected_pid"], os.getpid())
            self.assertEqual(receipt["element_name"], "CLICK-ME")
            self.assertTrue(receipt["action_dispatched"])
            self.assertFalse(receipt["side_effect_verified"])
            self.assertTrue(os.path.exists(_MARKER), "BN_CLICKED never arrived")
            self.assertEqual(after_cursor, before_cursor, "mouse moved")
            self.assertNotIn(after_foreground, (self.root, _COVER_HWND),
                             "click took the foreground")
        finally:
            user32.ShowWindow(self.root, _SW_HIDE)

    def test_invoke_by_point_on_visible_window(self):
        user32 = _load_user32()
        user32.ShowWindow(self.root, _SW_SHOWNOACTIVATE)
        self._raise(self.root)
        try:
            before_cursor, before_foreground = self._cursor_and_foreground()
            x, y = self._button_center_client()
            receipt = click_background_uia(self._payload(x=x, y=y))
            after_cursor, after_foreground = self._cursor_and_foreground()
            self.assertEqual(receipt["control"], "Win32.BM_CLICK")
            self.assertEqual(receipt["point"], {"x": x, "y": y})
            self.assertTrue(os.path.exists(_MARKER), "BN_CLICKED never arrived")
            self.assertEqual(after_cursor, before_cursor, "mouse moved")
            self.assertNotIn(after_foreground, (self.root, _COVER_HWND),
                             "click took the foreground")
        finally:
            self._unraise(self.root)
            user32.ShowWindow(self.root, _SW_HIDE)

    def test_covered_window_still_activates_by_name(self):
        user32 = _load_user32()
        user32.ShowWindow(self.root, _SW_SHOWNOACTIVATE)
        user32.ShowWindow(_COVER_HWND, _SW_SHOWNOACTIVATE)
        try:
            before_cursor, before_foreground = self._cursor_and_foreground()
            receipt = click_background_uia(self._payload(control_name="CLICK-ME"))
            after_cursor, after_foreground = self._cursor_and_foreground()
            self.assertEqual(receipt["control"], "Win32.BM_CLICK")
            self.assertTrue(os.path.exists(_MARKER), "BN_CLICKED never arrived")
            self.assertEqual(after_cursor, before_cursor, "mouse moved")
            self.assertNotIn(after_foreground, (self.root, _COVER_HWND),
                             "click took the foreground")
        finally:
            user32.ShowWindow(_COVER_HWND, _SW_HIDE)
            user32.ShowWindow(self.root, _SW_HIDE)

    def test_point_on_cover_fails_closed(self):
        user32 = _load_user32()
        user32.ShowWindow(self.root, _SW_SHOWNOACTIVATE)
        user32.ShowWindow(_COVER_HWND, _SW_SHOWNOACTIVATE)
        self._raise(self.root)
        self._raise(_COVER_HWND)
        try:
            # Settle: the cover must be the Win32 hit window at the point
            # before the click, or the UIA tree may still report the
            # button underneath it.
            sx, sy = self._button_center_screen()
            deadline = time.time() + 2.0
            while time.time() < deadline:
                hit = user32.WindowFromPoint(wintypes.POINT(sx, sy))
                if hit and user32.GetAncestor(hit, _GA_ROOT) == _COVER_HWND:
                    break
                time.sleep(0.05)
            else:
                self.fail("cover window never became the hit window")
            x, y = self._button_center_client()
            with self.assertRaisesRegex(
                    UnsupportedBackgroundTarget, "point_outside_target"):
                click_background_uia(self._payload(x=x, y=y))
            self.assertFalse(os.path.exists(_MARKER))
        finally:
            self._unraise(_COVER_HWND)
            self._unraise(self.root)
            user32.ShowWindow(_COVER_HWND, _SW_HIDE)
            user32.ShowWindow(self.root, _SW_HIDE)

    def test_unknown_name_fails_closed(self):
        with self.assertRaisesRegex(
                UnsupportedBackgroundTarget, "element_not_found"):
            click_background_uia(self._payload(control_name="NOPE"))
        self.assertFalse(os.path.exists(_MARKER))

    def test_wrong_pid_fails_closed(self):
        with self.assertRaisesRegex(
                UnsupportedBackgroundTarget, "identity_changed"):
            click_background_uia(self._payload(control_name="CLICK-ME",
                                               expected_pid=4))
        self.assertFalse(os.path.exists(_MARKER))

    def test_disabled_button_fails_closed(self):
        # EnableWindow returns the PREVIOUS state (0 when it was enabled),
        # so check IsWindowEnabled instead of the return value.
        # The window must be shown first: UIA does not expose the
        # children of a window that was never shown.
        user32 = _load_user32()
        user32.ShowWindow(self.root, _SW_SHOWNOACTIVATE)
        user32.EnableWindow(self.child, False)
        try:
            self.assertFalse(user32.IsWindowEnabled(self.child))
            with self.assertRaisesRegex(
                    UnsupportedBackgroundTarget, "control_disabled"):
                click_background_uia(self._payload(control_name="CLICK-ME"))
            self.assertFalse(os.path.exists(_MARKER))
        finally:
            user32.EnableWindow(self.child, True)
            self.assertTrue(user32.IsWindowEnabled(self.child))

    def test_point_outside_window_fails_closed(self):
        with self.assertRaisesRegex(
                UnsupportedBackgroundTarget, "point_outside_window"):
            click_background_uia(self._payload(x=100000, y=10))
        self.assertFalse(os.path.exists(_MARKER))

    def test_minimized_window_fails_closed(self):
        user32 = _load_user32()
        user32.ShowWindow(self.root, _SW_SHOWNOACTIVATE)
        user32.ShowWindow(self.root, _SW_MINIMIZE)
        try:
            with self.assertRaisesRegex(
                    UnsupportedBackgroundTarget, "window_minimized"):
                click_background_uia(self._payload(control_name="CLICK-ME"))
            self.assertFalse(os.path.exists(_MARKER))
        finally:
            user32.ShowWindow(self.root, _SW_HIDE)

    def test_window_title_is_not_activatable(self):
        with self.assertRaisesRegex(
                UnsupportedBackgroundTarget, "control_not_activatable"):
            click_background_uia(self._payload(control_name=_TITLE))
        self.assertFalse(os.path.exists(_MARKER))


if __name__ == "__main__":
    unittest.main()
