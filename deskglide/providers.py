"""Fast, resilient multi-provider vision AI client with HTTP pooling, retry/backoff, and model fallback."""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from typing import Any

import httpx

from deskglide.config import PROVIDER_PRESETS, Settings, get_api_key

SYSTEM_PROMPT = """You are DeskGlide, a careful, fast Windows desktop automation agent.
You see:
1. A screenshot of the user's screen (dimensions given).
2. A list of real UI Automation interactive elements with integer `id`, `type`, `name`, and screen `center`/`rect`.
3. The list of visible windows and the foreground window.
4. Any persistent memory facts about the user's preferences.
5. The user's goal, any mid-task steering updates, and recent steps already executed.

Reply with EXACTLY ONE valid JSON object (no prose outside JSON) matching one of these actions:
- Click an element by UIA id (PREFERRED whenever an element matches):
  {"action":"click","element_id":12,"element_name":"Save","reason":"Click Save button"}
- Click by screenshot pixel coordinates (when no UIA element matches):
  {"action":"click","x":640,"y":360,"button":"left","clicks":1,"reason":"Click the search bar"}
  (button: "left"|"right"|"middle", clicks: 1|2)
