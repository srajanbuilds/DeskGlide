"""Built-in MCP server (stdio & loopback HTTP with Bearer token + Origin rejection)."""

from __future__ import annotations

import hmac
import json
import sys
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from deskglide import __version__
from deskglide.config import Settings, load_settings
from deskglide.guard import evaluate_action
from deskglide.overlay import ScreenOverlay
from deskglide.screen import capture_screen, read_ui_elements
from deskglide.skills import resolve_app_target
from deskglide.win32_core import (
    click_at,
    drag_between,
    enable_dpi_awareness,
    focus_window,
    get_foreground_window_info,
    list_visible_windows,
    open_target,
