"""Native Win32 helpers: DPI awareness, SendInput mouse/keyboard, windows, and elevation checks."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import subprocess
import time
from dataclasses import dataclass
from typing import Any

import psutil

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
shcore = ctypes.WinDLL("shcore", use_last_error=True)

# Constants
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

WHEEL_DELTA = 120

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TokenElevation = 20

SW_RESTORE = 9
SW_SHOW = 5
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG),
        ("dy", wt.LONG),
        ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wt.DWORD),
        ("wParamL", wt.WORD),
        ("wParamH", wt.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _INPUT_UNION)]


class TOKEN_ELEVATION(ctypes.Structure):
    _fields_ = [("TokenIsElevated", wt.DWORD)]


# Set argtypes/restypes for safety on x64
user32.SendInput.argtypes = [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wt.UINT
user32.GetForegroundWindow.restype = wt.HWND
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.SetForegroundWindow.restype = wt.BOOL
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.IsWindowVisible.restype = wt.BOOL
user32.IsIconic.argtypes = [wt.HWND]
user32.IsIconic.restype = wt.BOOL
user32.GetWindowTextLengthW.argtypes = [wt.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.GetWindowRect.restype = wt.BOOL
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowThreadProcessId.restype = wt.DWORD
user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
user32.AttachThreadInput.restype = wt.BOOL
user32.BringWindowToTop.argtypes = [wt.HWND]
user32.BringWindowToTop.restype = wt.BOOL
user32.SetWindowDisplayAffinity.argtypes = [wt.HWND, wt.DWORD]
user32.SetWindowDisplayAffinity.restype = wt.BOOL
kernel32.GetCurrentThreadId.restype = wt.DWORD

WDA_EXCLUDEFROMCAPTURE = 0x00000011


def exclude_window_from_capture(hwnd: int) -> bool:
    if not hwnd:
        return False
    try:
        return bool(user32.SetWindowDisplayAffinity(int(hwnd), WDA_EXCLUDEFROMCAPTURE))
    except Exception:
        return False
user32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = wt.LONG
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]

kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.OpenProcess.restype = wt.HANDLE
kernel32.CloseHandle.argtypes = [wt.HANDLE]
advapi32.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
advapi32.OpenProcessToken.restype = wt.BOOL
advapi32.GetTokenInformation.argtypes = [
    wt.HANDLE,
    ctypes.c_int,
    ctypes.c_void_p,
    wt.DWORD,
    ctypes.POINTER(wt.DWORD),
]
advapi32.GetTokenInformation.restype = wt.BOOL

# Magic extraInfo tag so our mouse/keyboard hooks ignore synthetic events from DeskGlide itself
SYNTHETIC_TAG = 0x44474C44  # "DGLD"


def enable_dpi_awareness() -> None:
    try:
        user32.SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
        return
    except Exception:
        pass
    try:
        shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


def get_virtual_screen_rect() -> tuple[int, int, int, int]:
    """Return (left, top, width, height) of the full virtual desktop."""
    x = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    y = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    w = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
    h = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    return x, y, w, h


def get_cursor_pos() -> tuple[int, int]:
    pt = wt.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return int(pt.x), int(pt.y)


def _send_inputs(inputs: list[INPUT]) -> int:
    if not inputs:
        return 0
    arr = (INPUT * len(inputs))(*inputs)
    return int(user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)))


def _abs_coords(x: int, y: int) -> tuple[int, int]:
    vx, vy, vw, vh = get_virtual_screen_rect()
    vw = max(1, vw - 1)
    vh = max(1, vh - 1)
    ax = int(round((x - vx) * 65535 / vw))
    ay = int(round((y - vy) * 65535 / vh))
    return max(0, min(65535, ax)), max(0, min(65535, ay))


def move_mouse(x: int, y: int, *, glide: bool = True, duration: float = 0.22) -> None:
    x, y = int(x), int(y)
    if glide and duration > 0.02:
        sx, sy = get_cursor_pos()
        dist = ((x - sx) ** 2 + (y - sy) ** 2) ** 0.5
        if dist > 12:
            steps = max(8, min(28, int(dist / 35)))
            sleep_s = duration / steps
            for i in range(1, steps + 1):
                t = i / steps
                # Smooth ease-out cubic
                e = 1 - (1 - t) ** 3
                cx = int(round(sx + (x - sx) * e))
                cy = int(round(sy + (y - sy) * e))
                ax, ay = _abs_coords(cx, cy)
                inp = INPUT(
                    type=INPUT_MOUSE,
                    u=_INPUT_UNION(
                        mi=MOUSEINPUT(
                            dx=ax,
                            dy=ay,
                            dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
                            dwExtraInfo=SYNTHETIC_TAG,
                        )
                    ),
                )
                _send_inputs([inp])
                time.sleep(sleep_s)
    ax, ay = _abs_coords(x, y)
    inp = INPUT(
        type=INPUT_MOUSE,
        u=_INPUT_UNION(
            mi=MOUSEINPUT(
                dx=ax,
                dy=ay,
                dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
                dwExtraInfo=SYNTHETIC_TAG,
            )
        ),
    )
    _send_inputs([inp])


def click_at(x: int, y: int, button: str = "left", clicks: int = 1, glide: bool = True) -> None:
    move_mouse(x, y, glide=glide)
    time.sleep(0.04)
    if button == "right":
        down, up = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
    elif button == "middle":
        down, up = MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
    else:
        down, up = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
    for i in range(max(1, clicks)):
        _send_inputs(
            [
                INPUT(type=INPUT_MOUSE, u=_INPUT_UNION(mi=MOUSEINPUT(dwFlags=down, dwExtraInfo=SYNTHETIC_TAG))),
                INPUT(type=INPUT_MOUSE, u=_INPUT_UNION(mi=MOUSEINPUT(dwFlags=up, dwExtraInfo=SYNTHETIC_TAG))),
            ]
        )
        if i + 1 < clicks:
            time.sleep(0.06)


def drag_between(x1: int, y1: int, x2: int, y2: int, glide: bool = True) -> None:
    move_mouse(x1, y1, glide=glide)
    time.sleep(0.05)
    _send_inputs(
        [INPUT(type=INPUT_MOUSE, u=_INPUT_UNION(mi=MOUSEINPUT(dwFlags=MOUSEEVENTF_LEFTDOWN, dwExtraInfo=SYNTHETIC_TAG)))]
    )
    time.sleep(0.06)
    move_mouse(x2, y2, glide=True, duration=0.35)
    time.sleep(0.05)
    _send_inputs(
        [INPUT(type=INPUT_MOUSE, u=_INPUT_UNION(mi=MOUSEINPUT(dwFlags=MOUSEEVENTF_LEFTUP, dwExtraInfo=SYNTHETIC_TAG)))]
    )


def scroll_at(x: int, y: int, dy: int = -3, dx: int = 0) -> None:
    move_mouse(x, y, glide=False)
    time.sleep(0.02)
    events: list[INPUT] = []
    if dy:
        events.append(
            INPUT(
                type=INPUT_MOUSE,
                u=_INPUT_UNION(
                    mi=MOUSEINPUT(
                        mouseData=ctypes.c_uint32(int(dy * WHEEL_DELTA)).value,
                        dwFlags=MOUSEEVENTF_WHEEL,
                        dwExtraInfo=SYNTHETIC_TAG,
                    )
                ),
            )
        )
    if dx:
        events.append(
            INPUT(
                type=INPUT_MOUSE,
                u=_INPUT_UNION(
                    mi=MOUSEINPUT(
                        mouseData=ctypes.c_uint32(int(dx * WHEEL_DELTA)).value,
                        dwFlags=MOUSEEVENTF_HWHEEL,
                        dwExtraInfo=SYNTHETIC_TAG,
                    )
                ),
            )
        )
    _send_inputs(events)


# Virtual-key lookup table
VK_MAP: dict[str, int] = {
    "backspace": 0x08,
    "bksp": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "shift": 0x10,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "pause": 0x13,
    "capslock": 0x14,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "printscreen": 0x2C,
    "prtsc": 0x2C,
    "insert": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
    "win": 0x5B,
    "windows": 0x5B,
    "super": 0x5B,
    "meta": 0x5B,
    "apps": 0x5D,
    "menu": 0x5D,
    "plus": 0xBB,
    "equal": 0xBB,
    "equals": 0xBB,
    "comma": 0xBC,
    "minus": 0xBD,
    "period": 0xBE,
    "slash": 0xBF,
    "tilde": 0xC0,
    "backtick": 0xC0,
}
for _i in range(1, 13):
    VK_MAP[f"f{_i}"] = 0x6F + _i
for _c in "abcdefghijklmnopqrstuvwxyz":
    VK_MAP[_c] = ord(_c.upper())
for _d in "0123456789":
    VK_MAP[_d] = ord(_d)

EXTENDED_VKS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D}


def _vk_from_name(name: str) -> int | None:
    k = name.strip().lower()
    if k in VK_MAP:
        return VK_MAP[k]
    if len(k) == 1:
        res = user32.VkKeyScanW(ord(k))
        if res != -1:
            return res & 0xFF
    return None


def press_key(name: str) -> bool:
    vk = _vk_from_name(name)
    if vk is None:
        return False
    ext = KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0
    _send_inputs(
        [
            INPUT(type=INPUT_KEYBOARD, u=_INPUT_UNION(ki=KEYBDINPUT(wVk=vk, dwFlags=ext, dwExtraInfo=SYNTHETIC_TAG))),
            INPUT(
                type=INPUT_KEYBOARD,
                u=_INPUT_UNION(ki=KEYBDINPUT(wVk=vk, dwFlags=ext | KEYEVENTF_KEYUP, dwExtraInfo=SYNTHETIC_TAG)),
            ),
        ]
    )
    return True


def press_hotkey(keys: str | list[str]) -> bool:
    if isinstance(keys, str):
        parts = [p.strip() for p in keys.replace("-", "+").split("+") if p.strip()]
    else:
        parts = [str(p).strip() for p in keys if str(p).strip()]
    vks = [_vk_from_name(p) for p in parts]
    if not vks or any(v is None for v in vks):
        return False
    downs = []
    ups = []
    for vk in vks:
        assert vk is not None
        ext = KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0
        downs.append(INPUT(type=INPUT_KEYBOARD, u=_INPUT_UNION(ki=KEYBDINPUT(wVk=vk, dwFlags=ext, dwExtraInfo=SYNTHETIC_TAG))))
        ups.insert(
            0,
            INPUT(
                type=INPUT_KEYBOARD,
                u=_INPUT_UNION(ki=KEYBDINPUT(wVk=vk, dwFlags=ext | KEYEVENTF_KEYUP, dwExtraInfo=SYNTHETIC_TAG)),
            ),
        )
    _send_inputs(downs)
    time.sleep(0.03)
    _send_inputs(ups)
    return True


def type_text(text: str, *, replace: bool = False, press_enter: bool = False) -> None:
    if replace:
        press_hotkey("ctrl+a")
        time.sleep(0.04)
        press_key("backspace")
        time.sleep(0.04)

    # Chunk Unicode characters into UTF-16 code units for SendInput(KEYEVENTF_UNICODE)
    encoded = text.encode("utf-16-le")
    code_units = [int.from_bytes(encoded[i : i + 2], "little") for i in range(0, len(encoded), 2)]
    chunk_size = 40
    for i in range(0, len(code_units), chunk_size):
        inputs: list[INPUT] = []
        for u in code_units[i : i + chunk_size]:
            if u == 0x000D:  # CR -> ignore before LF
                continue
            if u == 0x000A:  # LF -> real Enter key
                inputs.append(
                    INPUT(type=INPUT_KEYBOARD, u=_INPUT_UNION(ki=KEYBDINPUT(wVk=0x0D, dwExtraInfo=SYNTHETIC_TAG)))
                )
                inputs.append(
                    INPUT(
                        type=INPUT_KEYBOARD,
                        u=_INPUT_UNION(ki=KEYBDINPUT(wVk=0x0D, dwFlags=KEYEVENTF_KEYUP, dwExtraInfo=SYNTHETIC_TAG)),
                    )
                )
            else:
                inputs.append(
                    INPUT(
                        type=INPUT_KEYBOARD,
                        u=_INPUT_UNION(ki=KEYBDINPUT(wScan=u, dwFlags=KEYEVENTF_UNICODE, dwExtraInfo=SYNTHETIC_TAG)),
                    )
                )
                inputs.append(
                    INPUT(
                        type=INPUT_KEYBOARD,
                        u=_INPUT_UNION(
                            ki=KEYBDINPUT(
                                wScan=u, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, dwExtraInfo=SYNTHETIC_TAG
                            )
                        ),
                    )
                )
        _send_inputs(inputs)
        if i + chunk_size < len(code_units):
            time.sleep(0.015)

    if press_enter:
        time.sleep(0.04)
        press_key("enter")


# --- Window enumeration & elevation checks ---


@dataclass
class WindowInfo:
    hwnd: int
    title: str
    pid: int
    process_name: str
    rect: tuple[int, int, int, int]  # left, top, right, bottom
    elevated: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "hwnd": self.hwnd,
            "title": self.title,
            "pid": self.pid,
            "process_name": self.process_name,
            "rect": list(self.rect),
            "elevated": self.elevated,
        }


def is_pid_elevated(pid: int) -> bool:
    if pid <= 0:
        return False
    hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not hproc:
        # Access denied when querying a higher-integrity/system process
        err = ctypes.get_last_error()
        return err == 5  # ERROR_ACCESS_DENIED
    try:
        htok = wt.HANDLE()
        if not advapi32.OpenProcessToken(hproc, TOKEN_QUERY, ctypes.byref(htok)):
            return False
        try:
            elev = TOKEN_ELEVATION()
            ret_len = wt.DWORD(0)
            if advapi32.GetTokenInformation(
                htok, TokenElevation, ctypes.byref(elev), ctypes.sizeof(elev), ctypes.byref(ret_len)
            ):
                return bool(elev.TokenIsElevated)
            return False
        finally:
            kernel32.CloseHandle(htok)
    finally:
        kernel32.CloseHandle(hproc)


def get_window_info(hwnd: int) -> WindowInfo | None:
    if not hwnd:
        return None
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    title = buf.value.strip()
    rect = wt.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    pid_dw = wt.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_dw))
    pid = int(pid_dw.value)
    pname = ""
    try:
        pname = psutil.Process(pid).name()
    except Exception:
        pass
    elev = is_pid_elevated(pid)
    return WindowInfo(
        hwnd=int(hwnd),
        title=title,
        pid=pid,
        process_name=pname,
        rect=(rect.left, rect.top, rect.right, rect.bottom),
        elevated=elev,
    )


def get_foreground_window_info() -> WindowInfo | None:
    return get_window_info(int(user32.GetForegroundWindow() or 0))


def list_visible_windows(*, include_minimized: bool = False, include_toolwindows: bool = False) -> list[WindowInfo]:
    results: list[WindowInfo] = []
    EnumWindowsProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def _cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        iconic = bool(user32.IsIconic(hwnd))
        if iconic and not include_minimized:
            return True
        if not include_toolwindows:
            exstyle = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            if exstyle & WS_EX_TOOLWINDOW:
                return True
        info = get_window_info(hwnd)
        if not info or not info.title:
            return True
        if not iconic:
            l, t, r, b = info.rect
            if (r - l) < 80 or (b - t) < 50:
                return True
        results.append(info)
        return True

    user32.EnumWindows(EnumWindowsProc(_cb), 0)
    return results


def focus_window(query: str | int) -> WindowInfo | None:
    target: WindowInfo | None = None
    windows = list_visible_windows(include_minimized=True)
    if isinstance(query, int):
        target = next((w for w in windows if w.hwnd == query), None)
    else:
        q = query.strip().lower()
        target = next(
            (w for w in windows if q in w.title.lower() or q in w.process_name.lower()),
            None,
        )
    if not target:
        return None
    fg_hwnd = int(user32.GetForegroundWindow() or 0)
    cur_tid = int(kernel32.GetCurrentThreadId())
    fg_tid = int(user32.GetWindowThreadProcessId(fg_hwnd, ctypes.byref(wt.DWORD(0)))) if fg_hwnd else 0
    attached = False
    try:
        if fg_tid and fg_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        if user32.IsIconic(target.hwnd):
            user32.ShowWindow(target.hwnd, SW_RESTORE)
        else:
            user32.ShowWindow(target.hwnd, SW_SHOW)
        user32.BringWindowToTop(target.hwnd)
        user32.SetForegroundWindow(target.hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(cur_tid, fg_tid, False)
    time.sleep(0.12)
    return target


def open_target(target: str) -> str:
    """Launch an app, URL, or Windows Settings ms-settings: URI safely."""
    import threading

    t = (target or "").strip()
    if not t:
        raise ValueError("Empty launch target.")
    tl = t.lower()
    if tl.startswith(("\\\\", "//", "javascript:", "vbscript:", "file:", "data:", "ms-msdt:", "search-ms:", "ms-appinstaller:", "smb:")):
        raise ValueError(f"Blocked unsafe launch target: {t}")
    if tl.startswith(("http://", "https://", "ms-settings:")):
        os.startfile(t)
        return f"Opened {t}"
    try:
        proc = subprocess.Popen([t], shell=False, close_fds=True, creationflags=0x00000008)
        threading.Thread(target=proc.wait, name="DeskGlideReap", daemon=True).start()
        return f"Launched {t}"
    except Exception:
        os.startfile(t)
        return f"Started {t}"
