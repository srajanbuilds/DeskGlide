"""Non-destructive unit & integration tests for DeskGlide."""

from __future__ import annotations

import json
import urllib.error
import urllib.request

from deskglide.config import PROVIDER_PRESETS, Settings, get_api_key, set_api_key
from deskglide.guard import contains_card_number, evaluate_action
from deskglide.mcp_server import McpHttpServer, handle_jsonrpc
from deskglide.providers import _extract_json, build_user_prompt
from deskglide.screen import capture_screen, read_ui_elements
from deskglide.skills import resolve_app_target, try_parse_math, verify_target_element
