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
