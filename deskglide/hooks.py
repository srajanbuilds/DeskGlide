"""Global Win32 low-level keyboard/mouse hooks: Ctrl+Space PTT, Esc×2 emergency stop, mouse pause."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import threading
import time
from collections.abc import Callable

from deskglide.win32_core import SYNTHETIC_TAG

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_RBUTTONDOWN = 0x0204
WM_QUIT = 0x0012

VK_ESCAPE = 0x1B
VK_SPACE = 0x20
VK_CONTROL = 0x11
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32
LRESULT = ctypes.c_ssize_t


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wt.DWORD),
        ("scanCode", wt.DWORD),
        ("flags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wt.POINT),
        ("mouseData", wt.DWORD),
        ("flags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)

kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
kernel32.GetModuleHandleW.restype = wt.HINSTANCE
kernel32.GetCurrentThreadId.restype = wt.DWORD

user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
user32.GetMessageW.restype = wt.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
user32.TranslateMessage.restype = wt.BOOL
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wt.HINSTANCE, wt.DWORD]
user32.SetWindowsHookExW.restype = wt.HHOOK
user32.CallNextHookEx.argtypes = [wt.HHOOK, ctypes.c_int, wt.WPARAM, wt.LPARAM]
user32.CallNextHookEx.restype = LRESULT
user32.UnhookWindowsHookEx.argtypes = [wt.HHOOK]
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]


class GlobalHooks:
    """Listens globally for Ctrl+Space, Esc×2 emergency stop, and physical mouse movement."""

    def __init__(
        self,
        *,
        on_ptt_down: Callable[[], None] | None = None,
        on_ptt_up: Callable[[], None] | None = None,
        on_emergency_stop: Callable[[], None] | None = None,
        on_user_mouse: Callable[[], None] | None = None,
    ) -> None:
        self.on_ptt_down = on_ptt_down
        self.on_ptt_up = on_ptt_up
        self.on_emergency_stop = on_emergency_stop
        self.on_user_mouse = on_user_mouse

        self._thread: threading.Thread | None = None
        self._thread_id: int = 0
        self._ready = threading.Event()
        self._stop_event = threading.Event()
        self._kb_hook = None
        self._ms_hook = None
        self._kb_proc = None
        self._ms_proc = None

        self._ptt_active = False
        self._last_esc_time = 0.0
        self._last_mouse_pt: tuple[int, int] | None = None
        self._last_mouse_notify = 0.0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name="DeskGlideHooks", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=1.0)

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._ready.wait(timeout=0.5)
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread_id = 0

    def _fire_async(self, cb: Callable[[], None] | None) -> None:
        if cb:
            threading.Thread(target=cb, daemon=True).start()

    def _run(self) -> None:
        self._thread_id = kernel32.GetCurrentThreadId()

        def _kb_handler(n_code: int, w_param: int, l_param: int) -> int:
            try:
                if n_code >= 0:
                    kb = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                    if kb.dwExtraInfo != SYNTHETIC_TAG:
                        vk = int(kb.vkCode)
                        is_down = w_param in (WM_KEYDOWN, WM_SYSKEYDOWN)
                        is_up = w_param in (WM_KEYUP, WM_SYSKEYUP)

                        if is_down and vk == VK_ESCAPE:
                            now = time.monotonic()
                            if now - self._last_esc_time < 0.65:
                                self._last_esc_time = 0.0
                                self._fire_async(self.on_emergency_stop)
                            else:
                                self._last_esc_time = now

                        # Release PTT cleanly if Ctrl is released before Space
                        if is_up and self._ptt_active and vk in (VK_CONTROL, VK_LCONTROL, VK_RCONTROL):
                            self._ptt_active = False
                            self._fire_async(self.on_ptt_up)

                        if vk == VK_SPACE:
                            ctrl_down = bool(
                                user32.GetAsyncKeyState(VK_CONTROL) & 0x8000
                                or user32.GetAsyncKeyState(VK_LCONTROL) & 0x8000
                                or user32.GetAsyncKeyState(VK_RCONTROL) & 0x8000
                            )
                            if is_down:
                                if self._ptt_active:
                                    if not ctrl_down:
                                        self._ptt_active = False
                                        self._fire_async(self.on_ptt_up)
                                    else:
                                        return 1  # Swallow OS key-repeat while talking
                                elif ctrl_down:
                                    self._ptt_active = True
                                    self._fire_async(self.on_ptt_down)
                                    return 1  # Swallow space while talking
                            elif is_up and self._ptt_active:
                                self._ptt_active = False
                                self._fire_async(self.on_ptt_up)
                                return 1
            except Exception:
                pass
            return user32.CallNextHookEx(self._kb_hook, n_code, w_param, l_param)

        def _ms_handler(n_code: int, w_param: int, l_param: int) -> int:
            try:
                if n_code >= 0 and self.on_user_mouse:
                    ms = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    if ms.dwExtraInfo != SYNTHETIC_TAG:
                        if w_param in (WM_LBUTTONDOWN, WM_RBUTTONDOWN):
                            now = time.monotonic()
                            if now - self._last_mouse_notify > 0.35:
                                self._last_mouse_notify = now
                                self._fire_async(self.on_user_mouse)
                        elif w_param == WM_MOUSEMOVE:
                            pt = (int(ms.pt.x), int(ms.pt.y))
                            if self._last_mouse_pt is not None:
                                dx = abs(pt[0] - self._last_mouse_pt[0])
                                dy = abs(pt[1] - self._last_mouse_pt[1])
                                if dx + dy > 22:
                                    now = time.monotonic()
                                    if now - self._last_mouse_notify > 0.5:
                                        self._last_mouse_notify = now
                                        self._fire_async(self.on_user_mouse)
                            self._last_mouse_pt = pt
            except Exception:
                pass
            return user32.CallNextHookEx(self._ms_hook, n_code, w_param, l_param)

        self._kb_proc = HOOKPROC(_kb_handler)
        self._ms_proc = HOOKPROC(_ms_handler)
        hmod = kernel32.GetModuleHandleW(None)
        self._kb_hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kb_proc, hmod, 0)
        self._ms_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._ms_proc, hmod, 0)
        self._ready.set()

        msg = wt.MSG()
        while not self._stop_event.is_set():
            res = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if res <= 0:
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        if self._kb_hook:
            user32.UnhookWindowsHookEx(self._kb_hook)
            self._kb_hook = None
        if self._ms_hook:
            user32.UnhookWindowsHookEx(self._ms_hook)
            self._ms_hook = None
