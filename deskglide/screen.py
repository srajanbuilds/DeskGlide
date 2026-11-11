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
