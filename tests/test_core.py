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
from deskglide.win32_core import list_visible_windows


def test_math_fast_path() -> None:
    assert try_parse_math("52 plus 96") == ("52+96", "148")
    assert try_parse_math("12 percent of 250") == ("12/100*250", "30")
    assert try_parse_math("what is 15 times 4?") == ("15*4", "60")
    assert try_parse_math("open notepad and write hi") is None


def test_app_alias_resolution() -> None:
    assert resolve_app_target("Notepad") == "notepad.exe"
    assert resolve_app_target("night light") == "ms-settings:nightlight"
    assert resolve_app_target("custom_app.exe") == "custom_app.exe"
