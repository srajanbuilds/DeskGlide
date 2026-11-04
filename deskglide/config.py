"""Settings, persistent memory, run history, and Windows Credential Manager storage."""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

KEYRING_SERVICE = "DeskGlide"
DATA_DIR = Path(os.environ.get("USERPROFILE", str(Path.home()))) / ".deskglide"
SETTINGS_FILE = DATA_DIR / "settings.json"
MEMORY_FILE = DATA_DIR / "memory.json"
RUNS_DIR = DATA_DIR / "runs"

PROVIDER_PRESETS: dict[str, dict[str, Any]] = {
    "gemini": {
        "label": "Google Gemini (Free key available)",
        "kind": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
