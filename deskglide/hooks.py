"""Global Win32 low-level keyboard/mouse hooks: Ctrl+Space PTT, Esc×2 emergency stop, mouse pause."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import threading
import time
from collections.abc import Callable

from deskglide.win32_core import SYNTHETIC_TAG

user32 = ctypes.WinDLL("user32", use_last_error=True)
