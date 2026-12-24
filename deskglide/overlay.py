"""Pure Win32 transparent click-through annotation overlay (zero Tcl/Tk, hidden when idle, excluded from capture)."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import queue
import threading
import time
from typing import Any

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WS_POPUP = 0x80000000
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
LWA_COLORKEY = 0x00000001
WDA_EXCLUDEFROMCAPTURE = 0x00000011

SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
HWND_TOPMOST = wt.HWND(-1)
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040

WM_DESTROY = 0x0002
WM_PAINT = 0x000F
WM_TIMER = 0x0113
WM_APP_SYNC = 0x8001

PS_SOLID = 0
TRANSPARENT_BK = 1
DT_CENTER = 0x00000001
DT_VCENTER = 0x00000004
DT_SINGLELINE = 0x00000020

TRANS_COLORREF = 0x00030201  # BGR for #010203

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.UINT),
        ("style", wt.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
        ("hIconSm", wt.HICON),
    ]


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [
        ("hdc", wt.HDC),
        ("fErase", wt.BOOL),
        ("rcPaint", wt.RECT),
        ("fRestore", wt.BOOL),
        ("fIncUpdate", wt.BOOL),
        ("rgbReserved", ctypes.c_byte * 32),
    ]


kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
kernel32.GetModuleHandleW.restype = wt.HINSTANCE

user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
user32.GetMessageW.restype = wt.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
user32.TranslateMessage.restype = wt.BOOL
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
user32.RegisterClassExW.restype = wt.ATOM
user32.UnregisterClassW.argtypes = [wt.LPCWSTR, wt.HINSTANCE]
user32.UnregisterClassW.restype = wt.BOOL
user32.CreateWindowExW.argtypes = [
    wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
]
user32.CreateWindowExW.restype = wt.HWND
user32.DestroyWindow.argtypes = [wt.HWND]
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
user32.SetLayeredWindowAttributes.argtypes = [wt.HWND, wt.COLORREF, wt.BYTE, wt.DWORD]
user32.SetWindowDisplayAffinity.argtypes = [wt.HWND, wt.DWORD]
user32.BeginPaint.argtypes = [wt.HWND, ctypes.POINTER(PAINTSTRUCT)]
user32.BeginPaint.restype = wt.HDC
user32.EndPaint.argtypes = [wt.HWND, ctypes.POINTER(PAINTSTRUCT)]
user32.InvalidateRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT), wt.BOOL]
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p]
user32.KillTimer.argtypes = [wt.HWND, ctypes.c_size_t]
user32.FillRect.argtypes = [wt.HDC, ctypes.POINTER(wt.RECT), wt.HBRUSH]
user32.DrawTextW.argtypes = [wt.HDC, wt.LPCWSTR, ctypes.c_int, ctypes.POINTER(wt.RECT), wt.UINT]

gdi32.CreateSolidBrush.argtypes = [wt.COLORREF]
gdi32.CreateSolidBrush.restype = wt.HBRUSH
gdi32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wt.COLORREF]
gdi32.CreatePen.restype = wt.HPEN
gdi32.CreateFontW.argtypes = [
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD,
    wt.LPCWSTR,
]
gdi32.CreateFontW.restype = wt.HFONT
gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
gdi32.SelectObject.restype = wt.HGDIOBJ
gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
gdi32.Ellipse.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
gdi32.Rectangle.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
gdi32.GetStockObject.argtypes = [ctypes.c_int]
gdi32.GetStockObject.restype = wt.HGDIOBJ
gdi32.SetBkMode.argtypes = [wt.HDC, ctypes.c_int]
gdi32.SetTextColor.argtypes = [wt.HDC, wt.COLORREF]

NULL_BRUSH = 5


def _rgb(r: int, g: int, b: int) -> int:
    return (b << 16) | (g << 8) | r


class ScreenOverlay:
    """Thread-safe pure Win32 click-through overlay (no Tkinter/Tcl)."""

    def __init__(self) -> None:
        self._q: queue.Queue[dict[str, Any]] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._hwnd: int = 0
        self._started = False

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._stop.clear()
        self._ready.clear()
        self._thread = threading.Thread(target=self._run_win32, name="DeskGlideOverlay", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.0)

    def stop(self) -> None:
        self._stop.set()
        if self._started:
            self._ready.wait(timeout=0.5)
        self._q.put({"cmd": "quit"})
        if self._hwnd:
            try:
                user32.PostMessageW(self._hwnd, WM_APP_SYNC, 0, 0)
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._started = False

    def _enqueue(self, item: dict[str, Any]) -> None:
        self._q.put(item)
        if self._hwnd:
            try:
                user32.PostMessageW(self._hwnd, WM_APP_SYNC, 0, 0)
            except Exception:
                pass

    def show_pointer_pulse(self, x: int, y: int, label: str = "", duration: float = 0.9) -> None:
        self._enqueue({"cmd": "pulse", "x": int(x), "y": int(y), "label": str(label)[:48], "until": time.time() + duration})

    def show_box(self, x: int, y: int, w: int, h: int, label: str = "", duration: float = 2.5) -> None:
        self._enqueue(
            {
                "cmd": "box",
                "x": int(x),
                "y": int(y),
                "w": max(24, int(w)),
                "h": max(24, int(h)),
                "label": str(label)[:64],
                "until": time.time() + duration,
            }
        )

    def clear(self) -> None:
        self._enqueue({"cmd": "clear"})

    def _run_win32(self) -> None:
        hinst = kernel32.GetModuleHandleW(None)
        bg_brush = gdi32.CreateSolidBrush(TRANS_COLORREF)
        font = gdi32.CreateFontW(-14, 0, 0, 0, 700, 0, 0, 0, 1, 0, 0, 5, 0, "Segoe UI")
        class_name = f"DeskGlideOverlay_{threading.get_ident()}"

        state: dict[str, Any] = {
            "visible": False,
            "until": 0.0,
            "item": None,
            "geo": (0, 0, 100, 100),
        }

        def _hide(hwnd: int) -> None:
            if state["visible"]:
                state["visible"] = False
                state["item"] = None
                user32.ShowWindow(hwnd, SW_HIDE)

        def _show(hwnd: int, left: int, top: int, w: int, h: int, item: dict[str, Any]) -> None:
            state["item"] = item
            state["until"] = float(item["until"])
            state["geo"] = (left, top, w, h)
            state["visible"] = True
            user32.SetWindowPos(hwnd, HWND_TOPMOST, left, top, w, h, SWP_NOACTIVATE | SWP_SHOWWINDOW)
            user32.InvalidateRect(hwnd, None, True)

        def _drain(hwnd: int) -> None:
            try:
                while True:
                    msg = self._q.get_nowait()
                    cmd = msg.get("cmd")
                    if cmd == "quit":
                        user32.DestroyWindow(hwnd)
                        return
                    if cmd == "clear":
                        state["until"] = 0.0
                        _hide(hwnd)
                    elif cmd == "pulse":
                        x, y = msg["x"], msg["y"]
                        label = msg["label"]
                        pad_w = max(140, len(label) * 8 + 36)
                        box_w = pad_w * 2
                        box_h = 130
                        _show(hwnd, x - box_w // 2, y - 55, box_w, box_h, msg)
                    elif cmd == "box":
                        x, y, w, h = msg["x"], msg["y"], msg["w"], msg["h"]
                        label = msg["label"]
                        pad = 16
                        extra_top = 34 if label else 0
                        extra_w = max(0, len(label) * 8 + 20 - w)
                        _show(hwnd, x - pad, y - pad - extra_top, w + pad * 2 + extra_w, h + pad * 2 + extra_top, msg)
            except queue.Empty:
                pass

        def _paint(hwnd: int) -> None:
            ps = PAINTSTRUCT()
            hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
            try:
                _l, _t, w, h = state["geo"]
                rc = wt.RECT(0, 0, w, h)
                user32.FillRect(hdc, ctypes.byref(rc), bg_brush)
                item = state["item"]
                if not item:
                    return
                gdi32.SetBkMode(hdc, TRANSPARENT_BK)
                old_font = gdi32.SelectObject(hdc, font)
                null_br = gdi32.GetStockObject(NULL_BRUSH)

                if item["cmd"] == "pulse":
                    cx, cy = w // 2, 55
                    p1 = gdi32.CreatePen(PS_SOLID, 3, _rgb(255, 92, 77))
                    p2 = gdi32.CreatePen(PS_SOLID, 2, _rgb(255, 148, 136))
                    b_dot = gdi32.CreateSolidBrush(_rgb(255, 92, 77))
                    b_lbl = gdi32.CreateSolidBrush(_rgb(20, 24, 33))
                    old_br = gdi32.SelectObject(hdc, null_br)
                    old_p = gdi32.SelectObject(hdc, p1)
                    gdi32.Ellipse(hdc, cx - 26, cy - 26, cx + 26, cy + 26)
                    gdi32.SelectObject(hdc, p2)
                    gdi32.Ellipse(hdc, cx - 12, cy - 12, cx + 12, cy + 12)
                    gdi32.SelectObject(hdc, b_dot)
                    gdi32.SelectObject(hdc, p1)
                    gdi32.Ellipse(hdc, cx - 4, cy - 4, cx + 4, cy + 4)
                    label = item.get("label", "")
                    if label:
                        tw = max(70, len(label) * 7 + 20)
                        tx1, tx2 = cx - tw // 2, cx + tw // 2
                        gdi32.SelectObject(hdc, b_lbl)
                        gdi32.Rectangle(hdc, tx1, cy + 32, tx2, cy + 58)
                        gdi32.SetTextColor(hdc, _rgb(245, 247, 250))
                        trc = wt.RECT(tx1, cy + 32, tx2, cy + 58)
                        user32.DrawTextW(hdc, label, -1, ctypes.byref(trc), DT_CENTER | DT_VCENTER | DT_SINGLELINE)
                    gdi32.SelectObject(hdc, old_p)
                    gdi32.SelectObject(hdc, old_br)
                    for obj in (p1, p2, b_dot, b_lbl):
                        gdi32.DeleteObject(obj)

                elif item["cmd"] == "box":
                    bw, bh = item["w"], item["h"]
                    label = item.get("label", "")
                    pad = 16
                    extra_top = 34 if label else 0
                    bx1, by1 = pad, pad + extra_top
                    bx2, by2 = bx1 + bw, by1 + bh
                    p1 = gdi32.CreatePen(PS_SOLID, 3, _rgb(56, 189, 248))
                    b_lbl = gdi32.CreateSolidBrush(_rgb(15, 23, 42))
                    old_br = gdi32.SelectObject(hdc, null_br)
                    old_p = gdi32.SelectObject(hdc, p1)
                    gdi32.Rectangle(hdc, bx1, by1, bx2, by2)
                    if label:
                        tw = max(90, len(label) * 7 + 20)
                        gdi32.SelectObject(hdc, b_lbl)
                        gdi32.Rectangle(hdc, bx1, by1 - 28, bx1 + tw, by1 - 4)
                        gdi32.SetTextColor(hdc, _rgb(248, 250, 252))
                        trc = wt.RECT(bx1, by1 - 28, bx1 + tw, by1 - 4)
                        user32.DrawTextW(hdc, label, -1, ctypes.byref(trc), DT_CENTER | DT_VCENTER | DT_SINGLELINE)
                    gdi32.SelectObject(hdc, old_p)
                    gdi32.SelectObject(hdc, old_br)
                    for obj in (p1, b_lbl):
                        gdi32.DeleteObject(obj)

                gdi32.SelectObject(hdc, old_font)
            finally:
                user32.EndPaint(hwnd, ctypes.byref(ps))

        def _wnd_proc(hwnd: int, msg: int, w_param: int, l_param: int) -> int:
            if msg == WM_APP_SYNC:
                _drain(hwnd)
                return 0
            if msg == WM_TIMER:
                if state["visible"] and state["until"] and time.time() >= state["until"]:
                    state["until"] = 0.0
                    _hide(hwnd)
                return 0
            if msg == WM_PAINT:
                _paint(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.KillTimer(hwnd, 1)
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, w_param, l_param)

        self._wnd_proc_ref = WNDPROC(_wnd_proc)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._wnd_proc_ref
        wc.hInstance = hinst
        wc.hbrBackground = bg_brush
        wc.lpszClassName = class_name
        atom = user32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            self._ready.set()
            gdi32.DeleteObject(font)
            gdi32.DeleteObject(bg_brush)
            return

        ex_style = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        hwnd = user32.CreateWindowExW(ex_style, class_name, "DeskGlideOverlay", WS_POPUP, 0, 0, 100, 100, None, None, hinst, None)
        self._hwnd = int(hwnd or 0)
        if hwnd:
            user32.SetLayeredWindowAttributes(hwnd, TRANS_COLORREF, 255, LWA_COLORKEY)
            user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
            user32.SetTimer(hwnd, 1, 50, None)
        self._ready.set()

        try:
            msg = wt.MSG()
            while not self._stop.is_set():
                res = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if res <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            self._hwnd = 0
            try:
                user32.UnregisterClassW(class_name, hinst)
            except Exception:
                pass
            gdi32.DeleteObject(font)
            gdi32.DeleteObject(bg_brush)
