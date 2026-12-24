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


def _select_monitor_index(monitors: list[dict[str, int]], monitor_index: int | None) -> int:
    if monitor_index is not None:
        return monitor_index if 0 <= monitor_index < len(monitors) else 1
    if len(monitors) > 2:
        try:
            fg = get_foreground_window_info()
            if fg:
                cx = (fg.rect[0] + fg.rect[2]) // 2
                cy = (fg.rect[1] + fg.rect[3]) // 2
                for i in range(1, len(monitors)):
                    m = monitors[i]
                    if m["left"] <= cx < m["left"] + m["width"] and m["top"] <= cy < m["top"] + m["height"]:
                        return i
        except Exception:
            pass
    return 1 if len(monitors) > 1 else 0


def capture_screen(
    *,
    blocked_apps: list[str] | None = None,
    shared_app: str = "",
    max_width: int = 1024,
    quality: int = 65,
    monitor_index: int | None = None,
) -> dict[str, Any]:
    """Capture screen as JPEG base64 with privacy blackout and optional single-app crop/mask."""
    blocked_lower = [b.strip().lower() for b in (blocked_apps or []) if b.strip()]
    shared_lower = shared_app.strip().lower()

    sct = _get_mss()
    monitors = sct.monitors
    idx = _select_monitor_index(monitors, monitor_index)
    mon = monitors[idx]
    raw = sct.grab(mon)
    img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

    mon_left, mon_top = mon["left"], mon["top"]
    orig_w, orig_h = img.size
    draw = ImageDraw.Draw(img)

    try:
        windows = list_visible_windows(include_toolwindows=True)
    except TypeError:
        windows = list_visible_windows()
    redacted_count = 0

    if shared_lower:
        # Single-app mode: black out everything outside matching app's windows
        mask = Image.new("RGB", img.size, (0, 0, 0))
        matched = False
        for w in windows:
            hay = f"{w.title} {w.process_name}".lower()
            if shared_lower in hay:
                l = max(0, w.rect[0] - mon_left)
                t = max(0, w.rect[1] - mon_top)
                r = min(orig_w, w.rect[2] - mon_left)
                b = min(orig_h, w.rect[3] - mon_top)
                if r > l and b > t:
                    mask.paste(img.crop((l, t, r, b)), (l, t))
                    matched = True
        img = mask
        draw = ImageDraw.Draw(img)
        if not matched:
            redacted_count = -1  # Signal that shared app isn't currently visible

    if blocked_lower:
        for w in windows:
            hay = f"{w.title} {w.process_name}".lower()
            if any(b in hay for b in blocked_lower):
                l = max(0, w.rect[0] - mon_left)
                t = max(0, w.rect[1] - mon_top)
                r = min(orig_w, w.rect[2] - mon_left)
                b = min(orig_h, w.rect[3] - mon_top)
                if r > l and b > t:
                    draw.rectangle([l, t, r, b], fill=(15, 15, 20))
                    redacted_count += 1

    # Fast BILINEAR resize saves ~40ms vs LANCZOS with virtually identical UI readability
    scale = 1.0
    if max_width > 0 and orig_w > max_width:
        scale = max_width / float(orig_w)
        new_size = (max_width, max(1, int(round(orig_h * scale))))
        send_img = img.resize(new_size, Image.Resampling.BILINEAR)
    else:
        send_img = img

    buf = io.BytesIO()
    send_img.save(buf, format="JPEG", quality=max(35, min(95, quality)))
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    return {
        "b64_jpeg": b64,
        "width": send_img.width,
        "height": send_img.height,
        "screen_left": mon_left,
        "screen_top": mon_top,
        "screen_width": orig_w,
        "screen_height": orig_h,
        "scale": scale,
        "redacted_windows": redacted_count,
        "timestamp": time.time(),
    }


def read_ui_elements(
    hwnd: int | None = None,
    *,
    max_elements: int = 80,
    max_depth: int = 7,
) -> list[dict[str, Any]]:
    """Inspect real Windows UI Automation elements for the foreground (or given) window."""
    if not _uia_lock.acquire(timeout=1.5):
        return []
    try:
        import uiautomation as auto

        with auto.UIAutomationInitializerInThread(debug=False):
            if hwnd:
                try:
                    root = auto.ControlFromHandle(int(hwnd))
                except Exception:
                    root = auto.GetForegroundControl()
            else:
                root = auto.GetForegroundControl()

            if not root:
                return []

            elements: list[dict[str, Any]] = []
            seen: set[tuple[str, int, int]] = set()
            stack: list[tuple[Any, int]] = [(root, 0)]
            visited = 0

            while stack and len(elements) < max_elements and visited < 500:
                ctrl, depth = stack.pop(0)
                visited += 1
                try:
                    ctype = ctrl.ControlTypeName or ""
                    if ctype in _INTERACTIVE_TYPES:
                        rect = ctrl.BoundingRectangle
                        if rect and rect.width() >= 6 and rect.height() >= 6:
                            name = (ctrl.Name or "").strip().replace("\n", " ")[:80]
                            auto_id = (ctrl.AutomationId or "").strip()[:50]
                            is_pwd = False
                            try:
                                is_pwd = bool(ctrl.IsPassword)
                            except Exception:
                                pass
                            cx = int((rect.left + rect.right) / 2)
                            cy = int((rect.top + rect.bottom) / 2)
                            key = (name, cx // 4, cy // 4)
                            if key not in seen and (name or auto_id or ctype in {"EditControl", "DocumentControl"}):
                                seen.add(key)
                                item: dict[str, Any] = {
                                    "id": len(elements) + 1,
                                    "type": ctype.replace("Control", ""),
                                    "name": name,
                                    "rect": [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)],
                                    "center": [cx, cy],
                                }
                                if auto_id:
                                    item["automation_id"] = auto_id
                                if is_pwd:
                                    item["is_password"] = True
                                elements.append(item)
                    if depth < max_depth:
                        for child in ctrl.GetChildren():
                            stack.append((child, depth + 1))
                except Exception:
                    continue
            return elements
    except Exception:
        return []
    finally:
        _uia_lock.release()


def get_focused_element_info() -> dict[str, Any] | None:
    """Inspect the currently focused UI Automation control (used to detect password fields)."""
    if not _uia_lock.acquire(timeout=0.5):
        return None
    try:
        import uiautomation as auto

        with auto.UIAutomationInitializerInThread(debug=False):
            ctrl = auto.GetFocusedControl()
            if not ctrl:
                return None
            is_pwd = False
            try:
                is_pwd = bool(ctrl.IsPassword)
            except Exception:
                pass
            return {
                "type": (ctrl.ControlTypeName or "").replace("Control", ""),
                "name": (ctrl.Name or "").strip().replace("\n", " ")[:80],
                "is_password": is_pwd,
            }
    except Exception:
        return None
    finally:
        _uia_lock.release()


def get_screen_context(
    *,
    blocked_apps: list[str] | None = None,
    shared_app: str = "",
    max_width: int = 1280,
    quality: int = 75,
    max_elements: int = 80,
    include_screenshot: bool = True,
) -> dict[str, Any]:
    """Gather foreground window info, open windows, UI Automation tree, and screenshot."""
    fg: WindowInfo | None = get_foreground_window_info()
    windows = list_visible_windows()
    blocked_lower = [b.strip().lower() for b in (blocked_apps or []) if b.strip()]
    fg_blocked = False
    if fg and blocked_lower:
        hay = f"{fg.title} {fg.process_name}".lower()
        fg_blocked = any(b in hay for b in blocked_lower)

    elements: list[dict[str, Any]] = []
    if fg and not fg_blocked:
        if not shared_app or shared_app.lower() in f"{fg.title} {fg.process_name}".lower():
            elements = read_ui_elements(fg.hwnd, max_elements=max_elements)

    shot = None
    if include_screenshot:
        shot = capture_screen(
            blocked_apps=blocked_apps,
            shared_app=shared_app,
            max_width=max_width,
            quality=quality,
        )

    return {
        "foreground": fg.to_dict() if fg else None,
        "foreground_blocked": fg_blocked,
        "windows": [w.to_dict() for w in windows[:25]],
        "elements": elements,
        "screenshot": shot,
    }


def img_xy_to_screen(x: float, y: float, shot: dict[str, Any]) -> tuple[int, int]:
    """Convert coordinates from the resized screenshot space (or 0..1000 normalized) to screen px."""
    scale = float(shot.get("scale", 1.0)) or 1.0
    sx = int(round(shot["screen_left"] + x / scale))
    sy = int(round(shot["screen_top"] + y / scale))
    return sx, sy
