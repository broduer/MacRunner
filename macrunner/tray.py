"""Windows system tray icon for MacRunner, with no third-party packages."""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .util import AppError

LOG = logging.getLogger("macrunner.tray")


def tray_supported() -> bool:
    return os.name == "nt"


def tray_icon_path() -> Path | None:
    candidate = Path(__file__).resolve().parent / "static" / "favicon.ico"
    return candidate if candidate.is_file() else None


def tray_tooltip(title: str = "MacRunner") -> str:
    return (title or "MacRunner")[:127]


CLICK_OPEN_DEBOUNCE_SECONDS = 0.6


class TrayClickDebounce:
    """Open once for a click or a double-click, not twice for two clicks."""

    def __init__(self, interval: float = CLICK_OPEN_DEBOUNCE_SECONDS):
        self.interval = float(interval)
        self._last: float | None = None

    def should_open(self, now: float) -> bool:
        if self._last is not None and (now - self._last) < self.interval:
            return False
        self._last = now
        return True


class TrayActions:
    """Menu command mapping used by the Win32 window procedure and tests."""

    OPEN = 1
    EXIT = 2

    def __init__(
        self,
        on_open: Callable[[], None],
        on_exit: Callable[[], None],
        spawn: Callable[[Callable[[], None]], None] | None = None,
    ):
        self.on_open = on_open
        self.on_exit = on_exit
        self.spawn = spawn

    def _call(self, callback: Callable[[], None]) -> None:
        if self.spawn is None:
            callback()
        else:
            self.spawn(callback)

    def dispatch(self, command: int) -> bool:
        if command == self.OPEN:
            self._call(self.on_open)
            return True
        if command == self.EXIT:
            self._call(self.on_exit)
            return True
        return False


class WindowsTray:
    """A hidden Win32 window that shows a tray icon and a small menu."""

    WINDOW_TITLE = "MacRunner tray"

    def __init__(
        self,
        *,
        on_open: Callable[[], None],
        on_exit: Callable[[], None],
        icon_path: Path | None = None,
        tooltip: str = "MacRunner",
    ):
        self.actions = TrayActions(on_open, on_exit, spawn=self._spawn_callback)
        self.icon_path = icon_path
        self.tooltip = tray_tooltip(tooltip)
        self._click_debounce = TrayClickDebounce()
        self._actions_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._error: BaseException | None = None
        self._hwnd: Any = None
        self._post_close: Callable[[], None] | None = None

    @staticmethod
    def _spawn_callback(callback: Callable[[], None]) -> None:
        threading.Thread(target=callback, name="macrunner-tray-action", daemon=True).start()

    def start(self) -> None:
        if not tray_supported():
            raise AppError("The MacRunner tray icon is available on Windows only.", code="tray_unsupported")
        with self._actions_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._ready.clear()
            self._error = None
            self._thread = threading.Thread(target=self._thread_main, name="macrunner-tray", daemon=True)
            self._thread.start()
        if not self._ready.wait(5.0):
            raise AppError("The MacRunner tray icon did not start.", code="tray_failed")
        if self._error is not None:
            raise AppError(f"MacRunner could not show the tray icon: {self._error}", code="tray_failed")

    def stop(self) -> None:
        with self._actions_lock:
            thread = self._thread
        post_close = self._post_close
        if post_close is not None:
            try:
                post_close()
            except Exception:
                pass
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=3.0)

    def _thread_main(self) -> None:
        try:
            self._run_win32()
        except BaseException as exc:  # Keep the error for start().
            self._error = exc
            self._ready.set()

    def _run_win32(self) -> None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        class NOTIFYICONDATAW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("hWnd", wintypes.HWND),
                ("uID", wintypes.UINT),
                ("uFlags", wintypes.UINT),
                ("uCallbackMessage", wintypes.UINT),
                ("hIcon", wintypes.HICON),
                ("szTip", wintypes.WCHAR * 128),
                ("dwState", wintypes.DWORD),
                ("dwStateMask", wintypes.DWORD),
                ("szInfo", wintypes.WCHAR * 256),
                ("uVersion", wintypes.UINT),
                ("szInfoTitle", wintypes.WCHAR * 64),
                ("dwInfoFlags", wintypes.DWORD),
                ("guidItem", GUID),
                ("hBalloonIcon", wintypes.HICON),
            ]

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
            ]

        class POINT(ctypes.Structure):
            _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

        class MSG(ctypes.Structure):
            _fields_ = [
                ("hwnd", wintypes.HWND),
                ("message", wintypes.UINT),
                ("wParam", wintypes.WPARAM),
                ("lParam", wintypes.LPARAM),
                ("time", wintypes.DWORD),
                ("pt", POINT),
                ("lPrivate", wintypes.DWORD),
            ]

        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = LRESULT
        user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
        user32.RegisterClassW.restype = wintypes.ATOM
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            wintypes.HMENU,
            wintypes.HINSTANCE,
            wintypes.LPVOID,
        ]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.DestroyWindow.restype = wintypes.BOOL
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
        user32.PostQuitMessage.argtypes = [ctypes.c_int]
        user32.PostQuitMessage.restype = None
        user32.GetMessageW.argtypes = [ctypes.POINTER(MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.restype = ctypes.c_int
        user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
        user32.TranslateMessage.restype = wintypes.BOOL
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
        user32.DispatchMessageW.restype = LRESULT
        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE,
            wintypes.LPCWSTR,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
        user32.LoadIconW.restype = wintypes.HICON
        user32.CreatePopupMenu.argtypes = []
        user32.CreatePopupMenu.restype = wintypes.HMENU
        user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
        user32.AppendMenuW.restype = wintypes.BOOL
        user32.TrackPopupMenu.argtypes = [
            wintypes.HMENU,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            ctypes.c_void_p,
        ]
        user32.TrackPopupMenu.restype = wintypes.UINT
        user32.DestroyMenu.argtypes = [wintypes.HMENU]
        user32.DestroyMenu.restype = wintypes.BOOL
        user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
        user32.GetCursorPos.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
        user32.RegisterWindowMessageW.restype = wintypes.UINT
        user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
        user32.SetTimer.restype = ctypes.c_size_t
        user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
        user32.KillTimer.restype = wintypes.BOOL
        shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
        shell32.Shell_NotifyIconW.restype = wintypes.BOOL

        WM_CLOSE = 0x0010
        WM_DESTROY = 0x0002
        WM_TIMER = 0x0113
        WM_LBUTTONUP = 0x0202
        WM_RBUTTONUP = 0x0205
        WM_CONTEXTMENU = 0x007B
        WM_APP = 0x8000
        WM_TRAY = WM_APP + 1
        TIMER_RETRY = 1
        NIM_ADD = 0
        NIM_MODIFY = 1
        NIM_DELETE = 2
        NIF_MESSAGE = 0x1
        NIF_ICON = 0x2
        NIF_TIP = 0x4
        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x10
        LR_DEFAULTSIZE = 0x40
        MF_STRING = 0x0
        MF_SEPARATOR = 0x800
        TPM_RIGHTBUTTON = 0x0002
        TPM_NONOTIFY = 0x0080
        TPM_RETURNCMD = 0x0100

        class TrayState:
            def __init__(self) -> None:
                self.hwnd = None
                self.icon = None
                self.icon_added = False
                self.window_proc = None

        state = TrayState()
        taskbar_created = int(user32.RegisterWindowMessageW("TaskbarCreated"))
        self._ready.clear()

        def notify_data(hwnd: Any) -> NOTIFYICONDATAW:
            data = NOTIFYICONDATAW()
            data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            data.hWnd = hwnd
            data.uID = 1
            data.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            data.uCallbackMessage = WM_TRAY
            data.hIcon = state.icon
            data.szTip = self.tooltip
            return data

        def add_icon(hwnd: Any) -> bool:
            operation = NIM_MODIFY if state.icon_added else NIM_ADD
            data = notify_data(hwnd)
            if shell32.Shell_NotifyIconW(operation, ctypes.byref(data)):
                was_added = state.icon_added
                state.icon_added = True
                if not was_added:
                    user32.KillTimer(hwnd, TIMER_RETRY)
                return True
            return False

        def remove_icon(hwnd: Any) -> None:
            if not state.icon_added:
                return
            data = notify_data(hwnd)
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(data))
            state.icon_added = False

        def close_window() -> None:
            hwnd = state.hwnd
            if hwnd:
                user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)

        self._post_close = close_window

        def handle_command(hwnd: Any, command: int) -> None:
            if command == TrayActions.EXIT:
                self.actions.dispatch(TrayActions.EXIT)
                close_window()
                return
            self.actions.dispatch(command)

        def show_menu(hwnd: Any) -> None:
            menu = user32.CreatePopupMenu()
            if not menu:
                return
            try:
                user32.AppendMenuW(menu, MF_STRING, TrayActions.OPEN, "Open MacRunner")
                user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
                user32.AppendMenuW(menu, MF_STRING, TrayActions.EXIT, "Exit MacRunner")
                point = POINT()
                if user32.GetCursorPos(ctypes.byref(point)):
                    user32.SetForegroundWindow(hwnd)
                    command = user32.TrackPopupMenu(
                        menu,
                        TPM_RIGHTBUTTON | TPM_NONOTIFY | TPM_RETURNCMD,
                        point.x,
                        point.y,
                        0,
                        hwnd,
                        None,
                    )
                    if command:
                        handle_command(hwnd, int(command))
                    user32.PostMessageW(hwnd, 0, 0, 0)
            finally:
                user32.DestroyMenu(menu)

        def wnd_proc(hwnd: Any, message: int, wparam: Any, lparam: Any) -> int:
            try:
                if message == WM_TRAY:
                    event = int(lparam) & 0xFFFF
                    if event == WM_LBUTTONUP:
                        if self._click_debounce.should_open(time.monotonic()):
                            self.actions.dispatch(TrayActions.OPEN)
                    elif event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                        show_menu(hwnd)
                    return 0
                if message == taskbar_created and taskbar_created:
                    state.icon_added = False
                    if not add_icon(hwnd):
                        user32.SetTimer(hwnd, TIMER_RETRY, 2000, None)
                    return 0
                if message == WM_TIMER and int(wparam) == TIMER_RETRY:
                    if not add_icon(hwnd):
                        user32.SetTimer(hwnd, TIMER_RETRY, 2000, None)
                    return 0
                if message == WM_CLOSE:
                    user32.DestroyWindow(hwnd)
                    return 0
                if message == WM_DESTROY:
                    user32.KillTimer(hwnd, TIMER_RETRY)
                    remove_icon(hwnd)
                    state.hwnd = None
                    with self._actions_lock:
                        if self._hwnd == hwnd:
                            self._hwnd = None
                    user32.PostQuitMessage(0)
                    return 0
            except Exception:
                LOG.exception("MacRunner tray window callback failed.")
            return user32.DefWindowProcW(hwnd, message, wparam, lparam)

        hinstance = kernel32.GetModuleHandleW(None)
        icon = None
        if self.icon_path is not None and Path(self.icon_path).is_file():
            icon = user32.LoadImageW(None, str(self.icon_path), IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE)
        if not icon:
            icon = user32.LoadIconW(None, ctypes.c_void_p(32512))
        state.icon = icon

        window_proc = WNDPROC(wnd_proc)
        state.window_proc = window_proc
        class_name = f"MacRunnerTrayWindow{os.getpid()}"
        window_class = WNDCLASSW()
        window_class.lpfnWndProc = window_proc
        window_class.hInstance = hinstance
        window_class.lpszClassName = class_name
        if not user32.RegisterClassW(ctypes.byref(window_class)):
            error = ctypes.get_last_error()
            if error not in (0, 1410):  # 1410: class already exists
                self._ready.set()
                raise OSError(error, "Could not register the MacRunner tray window.")
        hwnd = user32.CreateWindowExW(0, class_name, self.WINDOW_TITLE, 0, 0, 0, 0, 0, None, None, hinstance, None)
        if not hwnd:
            self._ready.set()
            raise OSError(ctypes.get_last_error(), "Could not create the MacRunner tray window.")
        state.hwnd = hwnd
        with self._actions_lock:
            self._hwnd = hwnd
        if not add_icon(hwnd):
            user32.SetTimer(hwnd, TIMER_RETRY, 2000, None)
        self._ready.set()

        message = MSG()
        try:
            while True:
                result = user32.GetMessageW(ctypes.byref(message), None, 0, 0)
                if result <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(message))
                user32.DispatchMessageW(ctypes.byref(message))
        finally:
            if state.hwnd:
                remove_icon(state.hwnd)
                user32.DestroyWindow(state.hwnd)
                state.hwnd = None
            with self._actions_lock:
                if self._hwnd == hwnd:
                    self._hwnd = None
                self._post_close = None


class TrayController:
    """Start and stop the tray icon as the settings and tray flag change."""

    def __init__(
        self,
        *,
        on_open: Callable[[], None],
        on_exit: Callable[[], None],
        icon_path: Path | None = None,
        tooltip: str = "MacRunner",
        forced: bool = False,
        supported: bool | None = None,
        factory: Callable[..., WindowsTray] | None = None,
    ):
        self._on_open = on_open
        self._on_exit = on_exit
        self._icon_path = icon_path
        self._tooltip = tooltip
        self._forced = bool(forced)
        self._supported = tray_supported() if supported is None else bool(supported)
        self._factory = factory if factory is not None else create_tray
        self._lock = threading.RLock()
        self._tray: WindowsTray | None = None
        self.error = ""

    @property
    def active(self) -> bool:
        with self._lock:
            return self._tray is not None

    def sync(self, enabled: bool) -> bool:
        want = self._supported and (self._forced or bool(enabled))
        with self._lock:
            if want and self._tray is None:
                tray: WindowsTray | None = None
                try:
                    tray = self._factory(
                        on_open=self._on_open,
                        on_exit=self._on_exit,
                        icon_path=self._icon_path,
                        tooltip=self._tooltip,
                    )
                    tray.start()
                except Exception as exc:
                    self.error = str(exc)
                    if tray is not None:
                        try:
                            tray.stop()
                        except Exception:
                            pass
                    raise
                self._tray = tray
                self.error = ""
            elif not want and self._tray is not None:
                tray = self._tray
                self._tray = None
                try:
                    tray.stop()
                except Exception:
                    pass
            return self._tray is not None

    def stop(self) -> None:
        with self._lock:
            tray = self._tray
            self._tray = None
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                pass


def create_tray(
    *,
    on_open: Callable[[], None],
    on_exit: Callable[[], None],
    icon_path: Path | None = None,
    tooltip: str = "MacRunner",
) -> WindowsTray:
    if not tray_supported():
        raise AppError("The MacRunner tray icon is available on Windows only.", code="tray_unsupported")
    return WindowsTray(
        on_open=on_open,
        on_exit=on_exit,
        icon_path=icon_path if icon_path is not None else tray_icon_path(),
        tooltip=tooltip,
    )
