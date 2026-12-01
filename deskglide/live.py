"""Gemini Live bidirectional WebSocket voice + screen session."""

from __future__ import annotations

import asyncio
import base64
import json
import threading
import time
from collections.abc import Callable
from typing import Any

from deskglide.config import Settings, get_api_key
from deskglide.screen import capture_screen

