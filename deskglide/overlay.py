"""Transparent click-through annotation overlay (excluded from screenshots & hidden when idle)."""

from __future__ import annotations

import ctypes
import queue
import threading
import time
from typing import Any

user32 = ctypes.WinDLL("user32", use_last_error=True)

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011

TRANS_KEY = "#010203"


def _make_clickthrough_and_capture_excluded(hwnd: int) -> None:
    try:
        ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(
            hwnd,
            GWL_EXSTYLE,
            ex | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
        )
    except Exception:
        pass
    try:
        user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
    except Exception:
        pass


class ScreenOverlay:
    """Thread-safe floating click-through canvas for click pulses and annotation boxes."""

    def __init__(self) -> None:
        self._q: queue.Queue[dict[str, Any]] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._started = False

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._stop.clear()
        self._thread = threading.Thread(target=self._run_tk, name="DeskGlideOverlay", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._q.put({"cmd": "quit"})
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def show_pointer_pulse(self, x: int, y: int, label: str = "", duration: float = 0.9) -> None:
        self._q.put({"cmd": "pulse", "x": int(x), "y": int(y), "label": str(label)[:48], "until": time.time() + duration})

    def show_box(self, x: int, y: int, w: int, h: int, label: str = "", duration: float = 2.5) -> None:
        self._q.put(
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
        self._q.put({"cmd": "clear"})

    def _run_tk(self) -> None:
        try:
            import tkinter as tk
        except Exception:
            return

        root = tk.Tk()
        root.withdraw()
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(bg=TRANS_KEY)
        try:
            root.attributes("-transparentcolor", TRANS_KEY)
        except Exception:
            root.attributes("-alpha", 0.9)

        canvas = tk.Canvas(root, bg=TRANS_KEY, highlightthickness=0, bd=0)
        canvas.pack(fill="both", expand=True)

        visible = False
        active_until = 0.0
        styled_hwnd = 0

        def _ensure_styles() -> None:
            nonlocal styled_hwnd
            hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()
            if hwnd and hwnd != styled_hwnd:
                _make_clickthrough_and_capture_excluded(hwnd)
                styled_hwnd = hwnd

        def _hide() -> None:
            nonlocal visible
            if visible:
                canvas.delete("all")
                root.withdraw()
                visible = False

        def _show_geo(l: int, t: int, w: int, h: int) -> None:
            nonlocal visible
            root.geometry(f"{w}x{h}+{l}+{t}")
            if not visible:
                root.deiconify()
                visible = True
            root.update_idletasks()
            _ensure_styles()

        def _tick() -> None:
            nonlocal active_until
            if self._stop.is_set():
                root.destroy()
                return

            try:
                while True:
                    msg = self._q.get_nowait()
                    cmd = msg.get("cmd")
                    if cmd == "quit":
                        root.destroy()
                        return
                    if cmd == "clear":
                        active_until = 0.0
                        _hide()
                    elif cmd == "pulse":
                        x, y = msg["x"], msg["y"]
                        label = msg["label"]
                        pad_w = max(140, len(label) * 8 + 36)
                        box_w = pad_w * 2
                        box_h = 130
                        left = x - box_w // 2
                        top = y - 55
                        _show_geo(left, top, box_w, box_h)
                        canvas.delete("all")
                        cx, cy = box_w // 2, 55
                        canvas.create_oval(cx - 26, cy - 26, cx + 26, cy + 26, outline="#ff5c4d", width=3)
                        canvas.create_oval(cx - 12, cy - 12, cx + 12, cy + 12, outline="#ff9488", width=2)
                        canvas.create_oval(cx - 4, cy - 4, cx + 4, cy + 4, fill="#ff5c4d", outline="")
                        if label:
                            tw = max(70, len(label) * 7 + 20)
                            tx1 = cx - tw // 2
                            tx2 = cx + tw // 2
                            canvas.create_rectangle(tx1, cy + 32, tx2, cy + 58, fill="#141821", outline="#ff5c4d", width=1)
                            canvas.create_text(cx, cy + 45, text=label, fill="#f5f7fa", font=("Segoe UI", 9, "bold"))
                        active_until = float(msg["until"])
                    elif cmd == "box":
                        x, y, w, h = msg["x"], msg["y"], msg["w"], msg["h"]
                        label = msg["label"]
                        pad = 16
                        extra_top = 34 if label else 0
                        extra_w = max(0, len(label) * 8 + 20 - w)
                        win_w = w + pad * 2 + extra_w
                        win_h = h + pad * 2 + extra_top
                        _show_geo(x - pad, y - pad - extra_top, win_w, win_h)
                        canvas.delete("all")
                        bx1, by1 = pad, pad + extra_top
                        bx2, by2 = bx1 + w, by1 + h
                        canvas.create_rectangle(bx1, by1, bx2, by2, outline="#38bdf8", width=3)
                        canvas.create_rectangle(bx1 - 3, by1 - 3, bx2 + 3, by2 + 3, outline="#0ea5e9", width=1)
                        if label:
                            tw = max(90, len(label) * 7 + 20)
                            canvas.create_rectangle(bx1, by1 - 28, bx1 + tw, by1 - 4, fill="#0f172a", outline="#38bdf8", width=1)
                            canvas.create_text(bx1 + tw // 2, by1 - 16, text=label, fill="#f8fafc", font=("Segoe UI", 9, "bold"))
                        active_until = float(msg["until"])
            except queue.Empty:
                pass

            if visible and active_until and time.time() >= active_until:
                active_until = 0.0
                _hide()

            root.after(45, _tick)

        root.after(45, _tick)
        root.mainloop()
