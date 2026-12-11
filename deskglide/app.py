"""pywebview (Edge WebView2) desktop application host & Python↔JS bridge."""

from __future__ import annotations

import json
import threading
import webbrowser
from dataclasses import asdict
from pathlib import Path
from typing import Any

from deskglide import APP_NAME, __version__
from deskglide.agent import DesktopAgent
from deskglide.config import (
    PROVIDER_PRESETS,
    Settings,
    add_memory,
    clear_memory,
    clear_runs,
    has_api_key,
    list_runs,
    load_memory,
    load_settings,
    save_settings,
    set_api_key,
)
from deskglide.hooks import GlobalHooks
from deskglide.live import LiveSession
from deskglide.mcp_server import McpHttpServer
from deskglide.overlay import ScreenOverlay
from deskglide.providers import test_provider_connection
from deskglide.tray import TrayIcon
from deskglide.voice import VoiceRecorder, transcribe_wav
from deskglide.win32_core import enable_dpi_awareness, list_visible_windows

UI_DIR = Path(__file__).parent / "ui"


class DeskGlideBridge:
    """JavaScript API exposed to the WebView2 UI via window.pywebview.api."""

    def __init__(self, app: DeskGlideApp) -> None:
        self._app = app

    def get_bootstrap(self) -> dict[str, Any]:
        s = self._app.settings
        providers = []
        for pid, meta in PROVIDER_PRESETS.items():
            providers.append(
                {
                    "id": pid,
                    "label": meta["label"],
                    "default_model": meta["default_model"],
                    "models": meta.get("models", [meta["default_model"]]),
                    "base_url": meta["base_url"],
                    "key_url": meta["key_url"],
                    "needs_key": meta["needs_key"],
                    "supports_live": meta["supports_live"],
                    "has_key": has_api_key(pid),
                }
            )
        return {
            "app_name": APP_NAME,
            "version": __version__,
            "settings": asdict(s),
            "providers": providers,
            "memory": load_memory(),
