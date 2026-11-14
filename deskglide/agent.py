"""Core agent execution loop: perceive → plan → guard → act → verify, with mid-task steering & offline demo."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from deskglide.config import Settings, add_memory, load_memory, save_run
from deskglide.chess_skill import (
    board_region_hash,
    extract_san_tokens_from_uia,
    is_chess_command,
    is_self_play_command,
    parse_named_move,
    pick_best_move,
    read_game_state,
    reconstruct_board_from_moves,
    square_to_screen,
)
from deskglide.guard import evaluate_action
from deskglide.overlay import ScreenOverlay
from deskglide.providers import build_user_prompt, call_vision_model
from deskglide.screen import capture_screen, get_screen_context, img_xy_to_screen, read_ui_elements
from deskglide.skills import resolve_app_target, try_parse_math, verify_target_element
from deskglide.voice import speak_async
from deskglide.win32_core import (
    click_at,
    drag_between,
    focus_window,
    get_foreground_window_info,
    open_target,
    press_hotkey,
    press_key,
    scroll_at,
    type_text,
)


class DesktopAgent:
    """Thread-safe autonomous Windows agent with safety guardrails and live UI events."""

    def __init__(
