"""Screen capture (mss) with privacy blackout/single-app scoping and Windows UI Automation."""

from __future__ import annotations

import base64
import io
import threading
import time
from typing import Any

import mss
from PIL import Image, ImageDraw

from deskglide.win32_core import (
    WindowInfo,
    get_foreground_window_info,
    list_visible_windows,
)

# Restrict UI Automation queries to interactive control types for compact, useful prompts
_INTERACTIVE_TYPES = {
    "ButtonControl",
    "EditControl",
    "DocumentControl",
    "HyperlinkControl",
    "MenuItemControl",
    "TabItemControl",
    "CheckBoxControl",
    "RadioButtonControl",
    "ComboBoxControl",
    "ListItemControl",
    "TreeItemControl",
    "SliderControl",
    "SplitButtonControl",
    "ToggleSwitchControl",
    "SpinnerControl",
}

_uia_lock = threading.Lock()
_mss_local = threading.local()


def _get_mss() -> mss.MSS:
    inst = getattr(_mss_local, "sct", None)
    if inst is None:
        inst = mss.MSS()
        _mss_local.sct = inst
    return inst


def capture_screen(
    *,
    blocked_apps: list[str] | None = None,
    shared_app: str = "",
    max_width: int = 1024,
    quality: int = 65,
    monitor_index: int = 1,
) -> dict[str, Any]:
    """Capture screen as JPEG base64 with privacy blackout and optional single-app crop/mask."""
    blocked_lower = [b.strip().lower() for b in (blocked_apps or []) if b.strip()]
    shared_lower = shared_app.strip().lower()

    sct = _get_mss()
    monitors = sct.monitors
    idx = monitor_index if 0 <= monitor_index < len(monitors) else 1
    mon = monitors[idx]
    raw = sct.grab(mon)
    img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

    mon_left, mon_top = mon["left"], mon["top"]
    orig_w, orig_h = img.size
    draw = ImageDraw.Draw(img)
