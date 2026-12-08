"""Transparent click-through annotation overlay (excluded from screenshots & hidden when idle)."""

from __future__ import annotations

import ctypes
import queue
import threading
import time
from typing import Any

user32 = ctypes.WinDLL("user32", use_last_error=True)

GWL_EXSTYLE = -20
