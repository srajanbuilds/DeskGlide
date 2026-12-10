"""System tray icon for quick Show/Hide, Live mode, Stop, and Quit."""

from __future__ import annotations

import threading
from collections.abc import Callable

from PIL import Image, ImageDraw


def _make_icon_image() -> Image.Image:
    size = 64
