"""
holo_window.py — Win32 per-pixel-alpha layered window.

Tkinter can only fake transparency with a single transparent color key, which
produces hard, aliased edges and cannot render soft glow. This window uses
UpdateLayeredWindow with a 32-bit premultiplied BGRA DIB, giving true
per-pixel alpha: smooth anti-aliased shapes, soft shadows and additive bloom
that blend correctly with whatever is behind the overlay.

No third-party dependencies beyond Pillow.
"""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes
from typing import Callable, Optional

from PIL import Image

# ----------------------------------------------------------------------------
# Win32 constants
# ----------------------------------------------------------------------------
WS_POPUP = 0x80000000
WS_EX_LAYERED = 0x00080000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000

CS_DBLCLKS = 0x0008
SW_SHOWNOACTIVATE = 4
ULW_ALPHA = 2

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_PAINT = 0x000F
WM_ERASEBKGND = 0x0014
WM_TIMER = 0x0113
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_HOTKEY = 0x0312
WM_NULL = 0x0000

SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010

TPM_RETURNCMD = 0x0100
TPM_RIGHTBUTTON = 0x0002
TPM_NONOTIFY = 0x0080

IDC_ARROW = 32512
IDC_HAND = 32649

DIB_RGB_COLORS = 0
BI_RGB = 0

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(
    LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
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
        ("hIconSm", wintypes.HICON),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [
        ("hdc", wintypes.HDC),
        ("fErase", wintypes.BOOL),
        ("rcPaint", wintypes.RECT),
        ("fRestore", wintypes.BOOL),
        ("fIncUpdate", wintypes.BOOL),
        ("rgbReserved", ctypes.c_byte * 32),
    ]


# Prototypes (64-bit safe)
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
user32.RegisterClassExW.restype = wintypes.ATOM
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, wintypes.LPVOID]
user32.LoadCursorW.restype = wintypes.HANDLE
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.DestroyMenu.argtypes = [wintypes.HMENU]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.SetCapture.argtypes = [wintypes.HWND]
user32.SetCapture.restype = wintypes.HWND
user32.ReleaseCapture.restype = wintypes.BOOL
user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.GetDpiForSystem.restype = wintypes.UINT
gdi32.GetDeviceCaps.argtypes = [wintypes.HDC, ctypes.c_int]
gdi32.GetDeviceCaps.restype = ctypes.c_int
user32.CreateWindowExW.restype = wintypes.HWND
user32.GetDC.restype = wintypes.HDC
user32.GetDC.argtypes = [wintypes.HWND]
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
user32.BeginPaint.restype = wintypes.HDC
user32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
user32.SetTimer.restype = ctypes.c_size_t
user32.SetWindowPos.argtypes = [
    wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT
]
user32.UpdateLayeredWindow.argtypes = [
    wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT), ctypes.POINTER(wintypes.SIZE),
    wintypes.HDC, ctypes.POINTER(wintypes.POINT), wintypes.COLORREF,
    ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD,
]
user32.UpdateLayeredWindow.restype = wintypes.BOOL
user32.CreatePopupMenu.restype = wintypes.HMENU
user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
user32.TrackPopupMenu.argtypes = [
    wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, ctypes.c_void_p
]
user32.TrackPopupMenu.restype = ctypes.c_int
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.RegisterHotKey.restype = wintypes.BOOL
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wintypes.BOOL
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.CreateDIBSection.argtypes = [
    wintypes.HDC, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]


def enable_dpi_awareness() -> None:
    """Per-monitor v2 DPI awareness so the overlay is crisp and correctly placed."""
    try:
        fn = user32.SetProcessDpiAwarenessContext
        fn.argtypes = [ctypes.c_void_p]
        fn.restype = wintypes.BOOL
        if fn(ctypes.c_void_p(-4)):  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
            return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


def screen_metrics() -> tuple[int, int]:
    return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def ui_scale() -> float:
    """Logical -> physical pixel scale for the primary monitor."""
    try:
        hdc = user32.GetDC(0)
        dpi = gdi32.GetDeviceCaps(hdc, 88)  # LOGPIXELSX
        user32.ReleaseDC(0, hdc)
        return max(1.0, dpi / 96.0)
    except Exception:
        return 1.0


def _premultiplied_bgra(img: Image.Image) -> bytes:
    """Pillow RGBA -> premultiplied BGRA bytes for UpdateLayeredWindow."""
    raw = img.convert("RGBa").tobytes()  # RGBa is premultiplied RGBA
    buf = bytearray(raw)
    # swap R and B channels (4-byte stride)
    buf[0::4], buf[2::4] = raw[2::4], raw[0::4]
    return bytes(buf)


class HoloWindow:
    """Borderless, always-on-top, per-pixel-alpha window driven by a timer."""

    def __init__(
        self,
        width: int,
        height: int,
        x: int = 0,
        y: int = 0,
        fps: int = 60,
        on_frame: Optional[Callable[[float], None]] = None,
        on_click: Optional[Callable[[int, int], None]] = None,
        on_double_click: Optional[Callable[[int, int], None]] = None,
        on_right_click: Optional[Callable[[int, int], None]] = None,
        on_menu: Optional[Callable[[int], None]] = None,
        on_drag_end: Optional[Callable[[int, int], None]] = None,
        on_hotkey: Optional[Callable[[int], None]] = None,
    ):
        self.width = int(width)
        self.height = int(height)
        self.x = int(x)
        self.y = int(y)
        self.fps = max(15, int(fps))

        self.on_frame = on_frame
        self.on_click = on_click
        self.on_double_click = on_double_click
        self.on_right_click = on_right_click
        self.on_menu = on_menu
        self.on_drag_end = on_drag_end
        self.on_hotkey = on_hotkey
        self._hotkey_ids: list[int] = []

        self.hwnd: Optional[int] = None
        self._class_name = f"JarvisHolo_{id(self)}"
        self._wndproc_ref = None
        self._screen_dc = None
        self._mem_dc = None
        self._dib = None
        self._bits = None
        self._blend = BLENDFUNCTION(0, 0, 255, 1)  # AC_SRC_OVER, AC_SRC_ALPHA
        self._running = False
        self._last_time = 0.0

        # drag state
        self._dragging = False
        self._drag_origin = (0, 0)
        self._drag_win_origin = (0, 0)
        self._moved = 0

        self._create_window()

    # ------------------------------------------------------------------
    # Creation
    # ------------------------------------------------------------------
    def _create_window(self) -> None:
        enable_dpi_awareness()
        hinst = kernel32.GetModuleHandleW(None)

        self._wndproc_ref = WNDPROC(self._wndproc)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.style = CS_DBLCLKS
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(IDC_ARROW))
        wc.hbrBackground = None
        wc.lpszClassName = self._class_name

        atom = user32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            raise OSError("RegisterClassExW failed", ctypes.get_last_error())

        ex_style = WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        self.hwnd = user32.CreateWindowExW(
            ex_style,
            self._class_name,
            "Jarvis",
            WS_POPUP,
            self.x,
            self.y,
            self.width,
            self.height,
            None,
            None,
            hinst,
            None,
        )
        if not self.hwnd:
            raise OSError("CreateWindowExW failed", ctypes.get_last_error())

        self._screen_dc = user32.GetDC(None)
        self._mem_dc = gdi32.CreateCompatibleDC(self._screen_dc)

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = self.width
        bmi.bmiHeader.biHeight = -self.height  # top-down rows
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB

        bits = ctypes.c_void_p()
        self._dib = gdi32.CreateDIBSection(
            self._mem_dc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0
        )
        if not self._dib:
            raise OSError("CreateDIBSection failed", ctypes.get_last_error())
        self._bits = bits
        gdi32.SelectObject(self._mem_dc, self._dib)

        self._dib_bytes = self.width * self.height * 4

    # ------------------------------------------------------------------
    # Window procedure
    # ------------------------------------------------------------------
    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TIMER:
                self._tick()
                return 0

            if msg == WM_PAINT:
                ps = PAINTSTRUCT()
                user32.BeginPaint(hwnd, ctypes.byref(ps))
                user32.EndPaint(hwnd, ctypes.byref(ps))
                return 0

            if msg == WM_ERASEBKGND:
                return 1

            if msg == WM_LBUTTONDOWN:
                self._on_lbutton_down(lparam)
                return 0

            if msg == WM_MOUSEMOVE:
                if self._dragging:
                    self._on_drag()
                return 0

            if msg == WM_LBUTTONUP:
                self._on_lbutton_up(lparam)
                return 0

            if msg == WM_LBUTTONDBLCLK:
                if self.on_double_click:
                    x, y = self._client_xy(lparam)
                    self.on_double_click(x, y)
                return 0

            if msg == WM_RBUTTONUP:
                if self.on_right_click:
                    # overlay menus want screen coordinates
                    pt = wintypes.POINT()
                    user32.GetCursorPos(ctypes.byref(pt))
                    self.on_right_click(pt.x, pt.y)
                return 0

            if msg == WM_HOTKEY:
                if self.on_hotkey:
                    self.on_hotkey(int(wparam))
                return 0

            if msg == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0

            if msg == WM_DESTROY:
                user32.KillTimer(hwnd, 1)
                for hid in self._hotkey_ids:
                    try:
                        user32.UnregisterHotKey(hwnd, hid)
                    except Exception:
                        pass
                self._hotkey_ids.clear()
                user32.PostQuitMessage(0)
                return 0
        except Exception as exc:  # never let an exception cross the ctypes boundary
            print(f"[HoloWindow] wndproc error: {exc}")

        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    @staticmethod
    def _client_xy(lparam: int) -> tuple[int, int]:
        x = ctypes.c_short(lparam & 0xFFFF).value
        y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
        return x, y

    # ------------------------------------------------------------------
    # Mouse handling
    # ------------------------------------------------------------------
    def _on_lbutton_down(self, lparam: int) -> None:
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        self._drag_origin = (pt.x, pt.y)
        self._drag_win_origin = (self.x, self.y)
        self._dragging = True
        self._moved = 0
        user32.SetCapture(self.hwnd)

    def _on_drag(self) -> None:
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        dx = pt.x - self._drag_origin[0]
        dy = pt.y - self._drag_origin[1]
        self._moved = max(self._moved, abs(dx) + abs(dy))
        self.move_to(self._drag_win_origin[0] + dx, self._drag_win_origin[1] + dy)

    def _on_lbutton_up(self, lparam: int) -> None:
        if not self._dragging:
            return
        self._dragging = False
        user32.ReleaseCapture()
        if self._moved < 5:
            if self.on_click:
                x, y = self._client_xy(lparam)
                self.on_click(x, y)
        elif self.on_drag_end:
            self.on_drag_end(self.x, self.y)

    # ------------------------------------------------------------------
    # Geometry
    # ------------------------------------------------------------------
    def move_to(self, x: int, y: int) -> None:
        # Keep the overlay window fully on-screen so the capsule can never be dragged out of reach.
        sw, sh = screen_metrics()
        self.x = max(0, min(int(x), max(0, sw - self.width)))
        self.y = max(0, min(int(y), max(0, sh - self.height)))
        user32.SetWindowPos(
            self.hwnd, None, self.x, self.y, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE
        )

    def clamp_to_screen(self, margin: int = 0) -> None:
        sw, sh = screen_metrics()
        x = min(max(self.x, -margin), sw - self.width + margin)
        y = min(max(self.y, -margin), sh - self.height + margin)
        self.move_to(x, y)

    # ------------------------------------------------------------------
    # Painting
    # ------------------------------------------------------------------
    def present(self, image: Image.Image) -> None:
        """Push an RGBA image (window-sized) to the layered window."""
        if image.size != (self.width, self.height):
            image = image.resize((self.width, self.height), Image.BILINEAR)
        data = _premultiplied_bgra(image)
        if len(data) != self._dib_bytes:
            return
        ctypes.memmove(self._bits, data, self._dib_bytes)

        dst = wintypes.POINT(self.x, self.y)
        size = wintypes.SIZE(self.width, self.height)
        src = wintypes.POINT(0, 0)
        user32.UpdateLayeredWindow(
            self.hwnd,
            self._screen_dc,
            ctypes.byref(dst),
            ctypes.byref(size),
            self._mem_dc,
            ctypes.byref(src),
            0,
            ctypes.byref(self._blend),
            ULW_ALPHA,
        )

    def _tick(self) -> None:
        now = time.perf_counter()
        dt = now - self._last_time if self._last_time else 1.0 / self.fps
        self._last_time = now
        dt = min(dt, 0.05)
        if self.on_frame:
            try:
                self.on_frame(dt)
            except Exception as exc:
                print(f"[HoloWindow] frame error: {exc}")

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def show(self) -> None:
        user32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
        user32.SetWindowPos(
            self.hwnd, wintypes.HWND(-1), self.x, self.y, 0, 0,
            SWP_NOSIZE | SWP_NOACTIVATE,
        )
        if not self._running:
            self._running = True
            self._last_time = 0.0
            user32.SetTimer(self.hwnd, 1, max(1, int(1000 / self.fps)), None)

    def hide(self) -> None:
        user32.ShowWindow(self.hwnd, 0)

    def run(self) -> None:
        """Message loop. Blocks until the window is destroyed."""
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def destroy(self) -> None:
        self._running = False
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)

    # ------------------------------------------------------------------
    # Global hotkeys
    # ------------------------------------------------------------------
    def register_hotkey(self, hotkey_id: int, mods: int, vk: int) -> bool:
        """Register a system-wide hotkey; fires on_hotkey(hotkey_id) via WM_HOTKEY."""
        if not self.hwnd:
            return False
        try:
            if user32.RegisterHotKey(self.hwnd, int(hotkey_id), int(mods), int(vk)):
                if int(hotkey_id) not in self._hotkey_ids:
                    self._hotkey_ids.append(int(hotkey_id))
                return True
        except Exception as exc:
            print(f"[HoloWindow] RegisterHotKey failed: {exc}")
        return False

    # ------------------------------------------------------------------
    # Context menu
    # ------------------------------------------------------------------
    def show_menu(self, screen_x: int, screen_y: int, items: list[tuple[int, str]]) -> Optional[int]:
        menu = user32.CreatePopupMenu()
        for cmd, label in items:
            user32.AppendMenuW(menu, 0, cmd, label)
        user32.SetForegroundWindow(self.hwnd)
        cmd = user32.TrackPopupMenu(
            menu, TPM_RETURNCMD | TPM_RIGHTBUTTON | TPM_NONOTIFY,
            screen_x, screen_y, 0, self.hwnd, None,
        )
        user32.DestroyMenu(menu)
        user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        return cmd or None
