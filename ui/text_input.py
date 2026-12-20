"""
ui/text_input.py — dark, always-on-top text box that appears just below the
holographic capsule so you can type commands/answers to Jarvis.

Pure Win32 via ctypes (no Tk):
  * one hidden top-level popup window owning a prompt label + single-line EDIT
  * Enter submits, Esc cancels (edit control is subclassed to catch the keys)
  * `show(...)` / `hide()` are thread-safe (they post to the popup's own
    message-loop thread, which lives only for this widget)

Used by PillOverlay.ask_input()/close_input(); the agent never touches this
class directly.
"""

from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes
from typing import Callable, Optional

from ui.holo_window import enable_dpi_awareness, ui_scale

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
# second handle for wchar_t* messages (ctypes caches prototypes per DLL handle)
user32_text = ctypes.WinDLL("user32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

WS_POPUP = 0x80000000
WS_CHILD = 0x40000000
WS_VISIBLE = 0x10000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
ES_AUTOHSCROLL = 0x0080
ES_NOHIDESEL = 0x0100
SS_LEFT = 0x00000000

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_KEYDOWN = 0x0100
WM_CHAR = 0x0102
WM_CTLCOLOREDIT = 0x0133
WM_CTLCOLORSTATIC = 0x0138
EM_SETSEL = 0x00B1
EM_SETCUEBANNER = 0x1501
WM_APP_SHOW = 0x8001
WM_APP_HIDE = 0x8002
WM_APP_QUIT = 0x8003
GWLP_WNDPROC = -4
VK_RETURN = 0x0D
VK_ESCAPE = 0x1B
SW_HIDE = 0
SW_SHOW = 5
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010

# Colours (R, G, B)
_BG = (17, 19, 24)
_TEXT = (236, 239, 244)
_LABEL = (245, 204, 120)
_HINT = (140, 148, 160)


def _rgb(rgb: tuple[int, int, int]) -> int:
    return int(rgb[0]) | (int(rgb[1]) << 8) | (int(rgb[2]) << 16)


# ---------------------------------------------------------------------------
# Prototypes
# ---------------------------------------------------------------------------
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE

user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassExW.argtypes = [ctypes.c_void_p]
user32.RegisterClassExW.restype = wintypes.ATOM
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindow.restype = wintypes.BOOL
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.DestroyWindow.restype = wintypes.BOOL
user32.MoveWindow.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.BOOL]
user32.MoveWindow.restype = wintypes.BOOL
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.SetFocus.argtypes = [wintypes.HWND]
user32.SetFocus.restype = wintypes.HWND
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = wintypes.BOOL
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = ctypes.c_int
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.SendMessageW.restype = LRESULT
user32_text.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPCWSTR]
user32_text.SendMessageW.restype = LRESULT
user32.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
user32.SetWindowTextW.restype = wintypes.BOOL
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
gdi32.SetTextColor.restype = wintypes.COLORREF
gdi32.SetBkColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
gdi32.SetBkColor.restype = wintypes.COLORREF
user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
user32.SetWindowLongPtrW.restype = ctypes.c_void_p
user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.CallWindowProcW.restype = LRESULT
user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongPtrW.restype = ctypes.c_void_p

gdi32.CreateSolidBrush.argtypes = [wintypes.COLORREF]
gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
gdi32.CreateFontW.argtypes = [ctypes.c_int] * 5 + [wintypes.DWORD] * 8 + [wintypes.LPCWSTR]
gdi32.CreateFontW.restype = wintypes.HFONT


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


def _get_text(hwnd) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(max(1, n + 2))
    user32.GetWindowTextW(hwnd, buf, len(buf))
    return buf.value


class TextInputPopup:
    """Thread-safe popup text box. Callbacks fire on the popup's own thread."""

    def __init__(self, on_submit: Optional[Callable[[str], None]] = None,
                 on_cancel: Optional[Callable[[], None]] = None):
        self.on_submit = on_submit
        self.on_cancel = on_cancel
        self._ready = threading.Event()
        self._hwnd = None
        self._label = None
        self._edit = None
        self._old_edit_proc = None
        self._visible = False
        self._failed = ""
        self._lock = threading.Lock()
        self._pending: list[tuple] = []
        self._class_name = f"JarvisInput_{id(self)}"
        self._wndproc_ref = None
        self._edit_proc_ref = None
        self._brushes: list[int] = []
        self._font = None
        self._edit_brush = gdi32.CreateSolidBrush(_rgb(_BG))
        self._label_brush = gdi32.CreateSolidBrush(_rgb(_BG))
        self._thread = threading.Thread(target=self._run, name="jarvis-text-input", daemon=True)
        self._thread.start()
        self._ready.wait(4.0)

    # -- public (any thread) ----------------------------------------------
    @property
    def alive(self) -> bool:
        return bool(self._hwnd) and not self._failed

    def show(self, prompt: str = "", placeholder: str = "", x: int = 100, y: int = 100,
             width: int = 560, height: int = 72) -> None:
        if not self.alive:
            return
        with self._lock:
            self._pending.append(("show", dict(prompt=prompt, placeholder=placeholder, x=int(x), y=int(y), width=int(width), height=int(height))))
        user32.PostMessageW(self._hwnd, WM_APP_SHOW, 0, 0)

    def hide(self) -> None:
        if not self.alive:
            return
        user32.PostMessageW(self._hwnd, WM_APP_HIDE, 0, 0)

    def destroy(self) -> None:
        if self._hwnd:
            user32.PostMessageW(self._hwnd, WM_APP_QUIT, 0, 0)

    # -- popup thread -----------------------------------------------------
    def _run(self) -> None:
        try:
            enable_dpi_awareness()
            hinst = kernel32.GetModuleHandleW(None)
            self._wndproc_ref = WNDPROC(self._wndproc)
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = self._wndproc_ref
            wc.hInstance = hinst
            wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(32512))
            wc.hbrBackground = self._edit_brush
            wc.lpszClassName = self._class_name
            user32.RegisterClassExW(ctypes.byref(wc))

            ex = WS_EX_TOPMOST | WS_EX_TOOLWINDOW
            self._hwnd = user32.CreateWindowExW(ex, self._class_name, "Jarvis Input", WS_POPUP, 100, 100, 560, 72, None, None, hinst, None)
            if not self._hwnd:
                self._failed = "CreateWindowExW failed"
                self._ready.set()
                return
            s = max(1.0, ui_scale())
            self._font = gdi32.CreateFontW(-int(15 * s), 0, 0, 0, 500, 0, 0, 0, 1, 0, 0, 5, 0, "Segoe UI")
            self._label = user32.CreateWindowExW(0, "STATIC", "", WS_CHILD | WS_VISIBLE | SS_LEFT, 10, 8, 300, 22, self._hwnd, None, hinst, None)
            self._edit = user32.CreateWindowExW(0, "EDIT", "", WS_CHILD | WS_VISIBLE | ES_AUTOHSCROLL | ES_NOHIDESEL, 10, 30, 300, 28, self._hwnd, None, hinst, None)
            for h in (self._label, self._edit):
                user32.SendMessageW(h, 0x0030, int(self._font or 0), 0)  # WM_SETFONT
            self._edit_proc_ref = WNDPROC(self._edit_proc)
            self._old_edit_proc = user32.SetWindowLongPtrW(self._edit, GWLP_WNDPROC, ctypes.cast(self._edit_proc_ref, ctypes.c_void_p))
            self._ready.set()

            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as exc:  # noqa: BLE001
            self._failed = f"{type(exc).__name__}: {exc}"
            print(f"[TextInput] popup thread error: {self._failed}")
            self._ready.set()

    def _drain(self) -> None:
        while True:
            with self._lock:
                if not self._pending:
                    return
                action = self._pending.pop(0)
            if action[0] == "show":
                self._apply_show(**action[1])

    def _apply_show(self, prompt: str, placeholder: str, x: int, y: int, width: int, height: int) -> None:
        s = max(1.0, ui_scale())
        pad = int(9 * s)
        label_h = int(20 * s)
        gap = int(3 * s)
        edit_h = int(30 * s)
        width = max(int(260 * s), int(width))
        height = max(pad * 2 + label_h + gap + edit_h, int(height))
        user32.MoveWindow(self._hwnd, int(x), int(y), width, height, True)
        user32.MoveWindow(self._label, pad, pad, width - 2 * pad, label_h, True)
        user32.MoveWindow(self._edit, pad, pad + label_h + gap, width - 2 * pad, edit_h, True)
        user32.SetWindowTextW(self._label, str(prompt or "")[:400])
        user32.SetWindowTextW(self._edit, "")
        cue = str(placeholder or "")
        if cue:
            buf = ctypes.create_unicode_buffer(cue[:200])
            user32.SendMessageW(self._edit, EM_SETCUEBANNER, 1, ctypes.cast(buf, ctypes.c_void_p).value or 0)
        user32.ShowWindow(self._hwnd, SW_SHOW)
        user32.SetForegroundWindow(self._hwnd)
        user32.SetFocus(self._edit)
        user32.SendMessageW(self._edit, EM_SETSEL, 0, 0)
        self._visible = True

    def _apply_hide(self) -> None:
        if self._hwnd:
            user32.ShowWindow(self._hwnd, SW_HIDE)
        self._visible = False

    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_APP_SHOW:
                self._drain()
                return 0
            if msg == WM_APP_HIDE:
                self._apply_hide()
                return 0
            if msg == WM_APP_QUIT:
                self._apply_hide()
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_CLOSE:
                self._apply_hide()
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            if msg == WM_CTLCOLOREDIT:
                gdi32.SetTextColor(wparam, _rgb(_TEXT))
                gdi32.SetBkColor(wparam, _rgb(_BG))
                return int(self._edit_brush or 0)
            if msg == WM_CTLCOLORSTATIC:
                gdi32.SetTextColor(wparam, _rgb(_LABEL))
                gdi32.SetBkColor(wparam, _rgb(_BG))
                return int(self._label_brush or 0)
        except Exception as exc:  # noqa: BLE001
            print(f"[TextInput] wndproc error: {exc}")
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _edit_proc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_KEYDOWN and wparam == VK_RETURN:
                text = _get_text(hwnd).strip()
                self._apply_hide()
                if self.on_submit:
                    try:
                        self.on_submit(text)
                    except Exception as exc:  # noqa: BLE001
                        print(f"[TextInput] on_submit error: {exc}")
                return 0
            if msg == WM_KEYDOWN and wparam == VK_ESCAPE:
                self._apply_hide()
                if self.on_cancel:
                    try:
                        self.on_cancel()
                    except Exception as exc:  # noqa: BLE001
                        print(f"[TextInput] on_cancel error: {exc}")
                return 0
            if msg == WM_CHAR and wparam in (13, 27):
                return 0  # swallow beep / newline
        except Exception as exc:  # noqa: BLE001
            print(f"[TextInput] edit proc error: {exc}")
        return user32.CallWindowProcW(self._old_edit_proc, hwnd, msg, wparam, lparam)
