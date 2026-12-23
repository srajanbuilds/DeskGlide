"""System tray icon for quick Show/Hide, Live mode, Stop, and Quit."""

from __future__ import annotations

import threading
from collections.abc import Callable

from PIL import Image, ImageDraw


def _make_icon_image() -> Image.Image:
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # Rounded emerald/coral badge — original geometric glide mark
    draw.rounded_rectangle([4, 4, 60, 60], radius=16, fill=(15, 23, 42, 255), outline=(56, 189, 248, 255), width=3)
    # Paper-plane / pointer chevron
    draw.polygon([(18, 44), (32, 16), (48, 44), (32, 36)], fill=(56, 189, 248, 255))
    return img


class TrayIcon:
    def __init__(
        self,
        *,
        on_show: Callable[[], None],
        on_stop: Callable[[], None],
        on_toggle_live: Callable[[], None],
        on_quit: Callable[[], None],
        on_toggle_wake: Callable[[], None] | None = None,
    ) -> None:
        self._on_show = on_show
        self._on_stop = on_stop
        self._on_toggle_live = on_toggle_live
        self._on_toggle_wake = on_toggle_wake
        self._on_quit = on_quit
        self._icon = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        try:
            import pystray

            items = [
                pystray.MenuItem("Show DeskGlide", lambda _i, _it: self._on_show(), default=True),
                pystray.MenuItem("Toggle Live Mode", lambda _i, _it: self._on_toggle_live()),
            ]
            if self._on_toggle_wake is not None:
                items.append(pystray.MenuItem("Toggle Wake Mode (Snap/Phrase)", lambda _i, _it: self._on_toggle_wake()))
            items.extend([
                pystray.MenuItem("Stop Current Task (Esc×2)", lambda _i, _it: self._on_stop()),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Quit", lambda _i, _it: self._on_quit()),
            ])
            menu = pystray.Menu(*items)
            self._icon = pystray.Icon("DeskGlide", _make_icon_image(), "DeskGlide (Ctrl+Space)", menu)
            self._thread = threading.Thread(target=self._icon.run, name="DeskGlideTray", daemon=True)
            self._thread.start()
        except Exception:
            self._icon = None

    def stop(self) -> None:
        if self._icon is not None:
            try:
                self._icon.stop()
            except Exception:
                pass
            self._icon = None
