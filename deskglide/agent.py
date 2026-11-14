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
        self,
        *,
        get_settings: Callable[[], Settings],
        on_event: Callable[[dict[str, Any]], None],
        overlay: ScreenOverlay | None = None,
    ) -> None:
        self.get_settings = get_settings
        self.on_event = on_event
        self.overlay = overlay

        self._worker: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._confirm_event = threading.Event()
        self._confirm_result = False
        self._steering: list[str] = []
        self._lock = threading.Lock()

        self.running = False
        self.paused = False

    def start_task(self, goal: str, *, demo: bool = False) -> bool:
        goal = (goal or "").strip()
        if not goal:
            return False
        with self._lock:
            if self.running:
                # Mid-task steering: steer the current run instead of starting a second one
                self._steering.append(goal)
                self.on_event({"type": "step", "step": {"kind": "steer", "summary": f"Steering: {goal}"}})
                return True
            self.running = True
            self.paused = False
            self._stop_event.clear()
            self._pause_event.clear()
            self._steering = []

        target = self._run_demo if demo else self._run_task
        self._worker = threading.Thread(target=target, args=(goal,), name="DeskGlideAgent", daemon=True)
        self._worker.start()
        return True

    def stop(self, reason: str = "Stopped by user") -> None:
        self._stop_event.set()
        self._pause_event.clear()
        self._confirm_result = False
        self._confirm_event.set()
        self.paused = False
        if self.overlay:
            self.overlay.clear()
        self.on_event({"type": "status", "status": "stopping", "message": reason})

    def pause(self, reason: str = "Paused (mouse moved)") -> None:
        if self.running and not self.paused:
            self.paused = True
            self._pause_event.set()
            self.on_event({"type": "status", "status": "paused", "message": reason})

    def resume(self) -> None:
        if self.running and self.paused:
            self.paused = False
            self._pause_event.clear()
            self.on_event({"type": "status", "status": "running", "message": "Resumed"})

    def respond_confirm(self, approved: bool) -> None:
        self._confirm_result = bool(approved)
        self._confirm_event.set()

    def steer(self, text: str) -> None:
        t = (text or "").strip()
        if t and self.running:
            with self._lock:
                self._steering.append(t)
            self.on_event({"type": "step", "step": {"kind": "steer", "summary": f"Updated goal: {t}"}})

    def _wait_if_paused(self) -> bool:
        while self._pause_event.is_set() and not self._stop_event.is_set():
            time.sleep(0.1)
        return not self._stop_event.is_set()

    def _ask_confirm(self, reason: str, action: dict[str, Any]) -> bool:
        self._confirm_event.clear()
        self._confirm_result = False
        self.on_event({"type": "confirm", "reason": reason, "action": action})
        while not self._confirm_event.wait(timeout=0.15):
            if self._stop_event.is_set():
                return False
        return self._confirm_result
