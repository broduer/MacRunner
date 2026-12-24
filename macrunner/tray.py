"""Windows system tray icon for MacRunner, with no third-party packages."""

from __future__ import annotations

import logging
import math
import os
import struct
import tempfile
import threading
import time
import zlib
from pathlib import Path
from typing import Any, Callable

from .util import AppError

LOG = logging.getLogger("macrunner.tray")


def tray_supported() -> bool:
    return os.name == "nt"


def tray_icon_path() -> Path | None:
    candidate = Path(__file__).resolve().parent / "static" / "favicon.ico"
    return candidate if candidate.is_file() else None


def tray_failed_count(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def tray_badge_text(failed_count: Any) -> str:
    count = tray_failed_count(failed_count)
    if count <= 0:
        return ""
    return str(count) if count <= 99 else "99+"


def tray_failed_label(failed_count: Any) -> str:
    count = tray_failed_count(failed_count)
    if count <= 0:
        return ""
    noun = "app" if count == 1 else "apps"
    return f"{count} failed {noun} in the latest All apps run"


def tray_tooltip(title: str = "MacRunner", failed_count: Any = 0) -> str:
    base = (title or "MacRunner ").strip() or "MacRunner"
    label = tray_failed_label(failed_count)
    if not label:
        return base[:127]
    suffix = f" - {label}"
    room = 127 - len(suffix)
    clipped = base[: max(0, room)].rstrip()
    return f"{clipped}{suffix}" if clipped else suffix.lstrip(" -")[:127]


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
BADGE_DIGITS = {
    "0": ("01110", "10001", "10011", "10101", "11001", "10001", "01110"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("01110", "10001", "00001", "00010", "00100", "01000", "11111"),
    "3": ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "11110", "00001", "00001", "10001", "01110"),
    "6": ("00110", "01000", "10000", "11110", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00010", "01100"),
    "+": ("00000", "00100", "00100", "11111", "00100", "00100", "00000"),
}


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


def _decode_png_rgba(png: bytes) -> tuple[int, int, list[bytearray]]:
    if not png.startswith(PNG_SIGNATURE):
        raise ValueError("Not a PNG image.")
    pos = len(PNG_SIGNATURE)
    idat = bytearray()
    width = height = 0
    color_type = 0
    while pos + 8 <= len(png):
        length, kind = struct.unpack_from(">I4s", png, pos)
        data = png[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width, height, depth, color_type, _compression, _filter, interlace = struct.unpack(">IIBBBBB", data)
            if depth != 8 or color_type not in (2, 6) or interlace != 0:
                raise ValueError("Unsupported PNG format.")
        elif kind == b"IDAT":
            idat.extend(data)
        elif kind == b"IEND":
            break
    if width <= 0 or height <= 0:
        raise ValueError("PNG has no image data.")
    bpp = 4 if color_type == 6 else 3
    stride = width * bpp
    raw = zlib.decompress(bytes(idat))
    rows: list[bytearray] = []
    previous = bytearray(stride)
    offset = 0
    for _ in range(height):
        filter_type = raw[offset]
        offset += 1
        row = bytearray(raw[offset : offset + stride])
        offset += stride
        if filter_type == 1:
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif filter_type == 2:
            for i in range(stride):
                row[i] = (row[i] + previous[i]) & 0xFF
        elif filter_type == 3:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + previous[i]) >> 1)) & 0xFF
        elif filter_type == 4:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                upper = previous[i]
                upper_left = previous[i - bpp] if i >= bpp else 0
                estimate = left + upper - upper_left
                pa, pb, pc = abs(estimate - left), abs(estimate - upper), abs(estimate - upper_left)
                predictor = left if pa <= pb and pa <= pc else (upper if pb <= pc else upper_left)
                row[i] = (row[i] + predictor) & 0xFF
        elif filter_type != 0:
            raise ValueError("Unsupported PNG filter.")
        if bpp == 3:
            rgba = bytearray(width * 4)
            for x in range(width):
                rgba[x * 4 : x * 4 + 3] = row[x * 3 : x * 3 + 3]
                rgba[x * 4 + 3] = 255
            rows.append(rgba)
        else:
            rows.append(row)
        previous = row
    return width, height, rows


def _encode_png_rgba(width: int, height: int, rows: list[bytearray]) -> bytes:
    raw = b"".join(b"\x00" + bytes(row) for row in rows)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        PNG_SIGNATURE
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(raw, 9))
        + _png_chunk(b"IEND", b"")
    )


def _ico_png_entry(ico: bytes, preferred_size: int = 32) -> bytes:
    if len(ico) < 6:
        raise ValueError("Not an ICO file.")
    _reserved, kind, count = struct.unpack_from("<HHH", ico, 0)
    if kind != 1:
        raise ValueError("Not an ICO file.")
    fallback: bytes | None = None
    for index in range(count):
        entry = 6 + 16 * index
        if entry + 16 > len(ico):
            break
        width, _height, _colors, _reserved, _planes, _bpp, size, offset = struct.unpack_from("<BBBBHHII", ico, entry)
        width = width or 256
        if offset + size > len(ico):
            continue
        data = ico[offset : offset + size]
        if not data.startswith(PNG_SIGNATURE):
            continue
        if width == preferred_size:
            return data
        if fallback is None:
            fallback = data
    if fallback is None:
        raise ValueError("The ICO file has no PNG image.")
    return fallback


def _draw_badge(rows: list[bytearray], width: int, height: int, text: str) -> None:
    center_x = width - 9.5
    center_y = height - 9.5
    for y in range(height):
        for x in range(width):
            distance = math.hypot((x + 0.5) - center_x, (y + 0.5) - center_y)
            if distance <= 8.0:
                rows[y][x * 4 : x * 4 + 4] = bytes((217, 74, 48, 255))
            elif distance <= 9.2:
                rows[y][x * 4 : x * 4 + 4] = bytes((255, 255, 255, 255))
    glyphs = [BADGE_DIGITS.get(char, BADGE_DIGITS["+"]) for char in text]
    if not glyphs:
        return
    gap = 1 if len(glyphs) <= 2 else 0
    text_width = len(glyphs) * 5 + (len(glyphs) - 1) * gap
    start_x = int(round(center_x - text_width / 2))
    start_y = int(round(center_y - 7 / 2))
    for glyph_index, glyph in enumerate(glyphs):
        base_x = start_x + glyph_index * (5 + gap)
        for row_index, pattern in enumerate(glyph):
            y = start_y + row_index
            if not 0 <= y < height:
                continue
            for col_index, bit in enumerate(pattern):
                if bit != "1":
                    continue
                x = base_x + col_index
                if 0 <= x < width:
                    rows[y][x * 4 : x * 4 + 4] = bytes((255, 255, 255, 255))


def tray_badge_ico_bytes(base_ico: bytes, failed_count: Any) -> bytes:
    """Return a 32x32 ICO with a red count badge drawn on the base app icon."""
    text = tray_badge_text(failed_count)
    if not text:
        return base_ico
    png = _ico_png_entry(base_ico, 32)
    width, height, rows = _decode_png_rgba(png)
    if width != height or width < 24:
        raise ValueError("The tray icon must be square and at least 24 pixels wide.")
    _draw_badge(rows, width, height, text)
    badge_png = _encode_png_rgba(width, height, rows)
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", width if width < 256 else 0, height if height < 256 else 0, 0, 0, 1, 32, len(badge_png), 22)
    return header + entry + badge_png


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
        self._title = (tooltip or "MacRunner").strip() or "MacRunner"
        self.badge = 0
        self.tooltip = tray_tooltip(self._title, 0)
        self._click_debounce = TrayClickDebounce()
        self._actions_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._error: BaseException | None = None
        self._hwnd: Any = None
        self._post_close: Callable[[], None] | None = None
        self._post_update: Callable[[], None] | None = None

    def set_badge(self, failed_count: Any) -> None:
        """Show the failed app count in the tray icon, tooltip, and menu."""
        count = tray_failed_count(failed_count)
        with self._actions_lock:
            if count == self.badge:
                return
            self.badge = count
            self.tooltip = tray_tooltip(self._title, count)
            post_update = self._post_update
        if post_update is not None:
            try:
                post_update()
            except Exception:
                LOG.warning("MacRunner could not update the tray badge.", exc_info=True)

    def _write_badge_icon_file(self, failed_count: int) -> Path | None:
        if failed_count <= 0 or self.icon_path is None:
            return None
        source = Path(self.icon_path)
        if not source.is_file():
            return None
        data = tray_badge_ico_bytes(source.read_bytes(), failed_count)
        folder = Path(tempfile.gettempdir()) / "macrunner-tray"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"badge-{os.getpid()}-{failed_count}.ico"
        target.write_bytes(data)
        return target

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
        user32.DestroyIcon.argtypes = [wintypes.HICON]
        user32.DestroyIcon.restype = wintypes.BOOL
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
        WM_UPDATE = WM_APP + 2
        TIMER_RETRY = 1
        MF_GRAYED = 0x1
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
                self.custom_icon = None
                self.shown_custom = None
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
                state.icon_added = True
                user32.KillTimer(hwnd, TIMER_RETRY)
                previous_custom = state.shown_custom
                state.shown_custom = state.custom_icon
                if previous_custom and previous_custom != state.shown_custom:
                    user32.DestroyIcon(previous_custom)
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
                status = tray_failed_label(self.badge)
                if status:
                    user32.AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, status)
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
                if message == WM_UPDATE:
                    new_custom = badge_icon_for(self.badge)
                    old_custom = state.custom_icon
                    state.custom_icon = new_custom
                    state.icon = new_custom or base_icon
                    if old_custom and old_custom != new_custom and old_custom != state.shown_custom:
                        user32.DestroyIcon(old_custom)
                    if not add_icon(hwnd):
                        user32.SetTimer(hwnd, TIMER_RETRY, 2000, None)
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

        badge_files: list[Path] = []

        def badge_icon_for(count: int) -> Any:
            if count <= 0 or self.icon_path is None:
                return None
            try:
                target = self._write_badge_icon_file(count)
                if target is None:
                    return None
                if target not in badge_files:
                    badge_files.append(target)
                return user32.LoadImageW(None, str(target), IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE) or None
            except Exception:
                LOG.warning("MacRunner could not draw the tray badge icon.", exc_info=True)
                return None

        hinstance = kernel32.GetModuleHandleW(None)
        base_icon = None
        base_icon_owned = False
        if self.icon_path is not None and Path(self.icon_path).is_file():
            base_icon = user32.LoadImageW(None, str(self.icon_path), IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE)
            base_icon_owned = bool(base_icon)
        if not base_icon:
            base_icon = user32.LoadIconW(None, ctypes.c_void_p(32512))
        initial_custom = badge_icon_for(self.badge)
        state.custom_icon = initial_custom
        state.icon = initial_custom or base_icon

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
            self._post_update = lambda: user32.PostMessageW(hwnd, WM_UPDATE, 0, 0)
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
                    self._post_update = None
                self._post_close = None
            custom_icons: list[Any] = []
            for custom in (state.custom_icon, state.shown_custom):
                if custom and custom not in custom_icons:
                    custom_icons.append(custom)
            for custom in custom_icons:
                user32.DestroyIcon(custom)
            if base_icon_owned and base_icon:
                user32.DestroyIcon(base_icon)
            for badge_file in badge_files:
                try:
                    badge_file.unlink(missing_ok=True)
                except OSError:
                    pass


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

    def sync(self, enabled: bool, failed_count: Any = 0) -> bool:
        want = self._supported and (self._forced or bool(enabled))
        count = tray_failed_count(failed_count)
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
                    setter = getattr(tray, "set_badge", None)
                    if callable(setter):
                        setter(count)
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
            elif self._tray is not None:
                setter = getattr(self._tray, "set_badge", None)
                if callable(setter):
                    try:
                        setter(count)
                    except Exception:
                        LOG.warning("MacRunner could not update the tray badge.", exc_info=True)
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
