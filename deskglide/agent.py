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
from deskglide.screen import capture_screen, get_focused_element_info, get_screen_context, img_xy_to_screen, read_ui_elements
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
        self._stopping = False

    def start_task(self, goal: str, *, demo: bool = False) -> bool:
        goal = (goal or "").strip()
        if not goal:
            return False
        worker_to_join: threading.Thread | None = None
        with self._lock:
            if self.running and self._stopping:
                worker_to_join = self._worker
        if worker_to_join is not None and worker_to_join.is_alive():
            worker_to_join.join(timeout=1.5)

        with self._lock:
            if self.running:
                if self._stopping:
                    return False
                # Mid-task steering: steer the current run instead of starting a second one
                self._steering.append(goal)
                self.on_event({"type": "step", "step": {"kind": "steer", "summary": f"Steering: {goal}"}})
                return True
            self.running = True
            self.paused = False
            self._stopping = False
            self._stop_event.clear()
            self._pause_event.clear()
            self._steering = []

        target = self._run_demo if demo else self._run_task
        self._worker = threading.Thread(target=target, args=(goal,), name="DeskGlideAgent", daemon=True)
        self._worker.start()
        return True

    def stop(self, reason: str = "Stopped by user") -> None:
        with self._lock:
            if self.running:
                self._stopping = True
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

    def _run_demo(self, goal: str) -> None:
        t0 = time.time()
        steps = []
        self.on_event({"type": "status", "status": "running", "message": "Running offline demo..."})
        try:
            demo_plan = [
                ("annotate", {"x": 420, "y": 240, "w": 240, "h": 54, "label": "1. Reading UI elements"}),
                ("glide", {"x": 540, "y": 267, "summary": "Glided pointer to demo target"}),
                ("annotate", {"x": 520, "y": 360, "w": 260, "h": 58, "label": "2. Ready for your API key or Ollama"}),
            ]
            for kind, info in demo_plan:
                if not self._wait_if_paused():
                    break
                if kind == "annotate":
                    if self.overlay:
                        self.overlay.show_box(info["x"], info["y"], info["w"], info["h"], info["label"], duration=1.8)
                    summary = info["label"]
                elif kind == "glide":
                    if self.overlay:
                        self.overlay.show_pointer_pulse(info["x"], info["y"], "Demo click (dry run)", duration=1.4)
                    summary = info["summary"]
                else:
                    summary = str(info)
                step = {"kind": kind, "summary": summary, "ms": 600}
                steps.append(step)
                self.on_event({"type": "step", "step": step})
                time.sleep(1.3)

            msg = f"Demo finished for '{goal}'. Add a free Gemini key or select Ollama in Settings to run real tasks!"
            self.on_event({"type": "done", "status": "ok", "message": msg})
            save_run({"goal": goal, "mode": "demo", "provider": "demo", "ok": True, "duration_s": round(time.time() - t0, 2), "steps": steps, "message": msg})
        finally:
            if self.overlay:
                self.overlay.clear()
            with self._lock:
                self.running = False
                self.paused = False
                self._stopping = False

    def _run_task(self, goal: str) -> None:
        settings = self.get_settings()
        t0 = time.time()
        history: list[dict[str, Any]] = []
        recent_sigs: list[str] = []
        final_ok = False
        final_msg = ""

        self.on_event({"type": "status", "status": "running", "message": f"Working on: {goal}"})
        try:
            # Smart Calculator fast-path: compute + type expression directly instead of clicking digits one by one
            math_hit = try_parse_math(goal)
            if math_hit and settings.mode == "act":
                calc_expr, calc_res = math_hit
                self.on_event({"type": "step", "step": {"kind": "math", "summary": f"Computed {calc_expr} = {calc_res}"}})
                open_target("calc.exe")
                calc_win = None
                for _ in range(10):
                    if self._stop_event.is_set():
                        final_msg = "Stopped."
                        self.on_event({"type": "done", "status": "cancelled", "message": final_msg})
                        return
                    calc_win = focus_window("Calculator")
                    if calc_win:
                        break
                    time.sleep(0.25)
                if calc_win:
                    time.sleep(0.15)
                    type_text(calc_expr, press_enter=True)
                    history.append({"summary": f"Opened Calculator, typed {calc_expr}="})
                    final_msg = f"{calc_expr} = {calc_res} (typed into Calculator)"
                else:
                    history.append({"summary": f"Computed {calc_expr} = {calc_res} (Calculator window did not appear in time)"})
                    final_msg = f"{calc_expr} = {calc_res} (Calculator didn't focus, skipped typing)"
                final_ok = True
                self.on_event({"type": "done", "status": "ok", "message": final_msg})
                if settings.tts_enabled:
                    speak_async(f"The answer is {calc_res}", settings=settings)
                return

            # Smart Chess mode: legal-move tracking, built-in engine (+ optional Stockfish), and self-play loop
            if is_chess_command(goal) and settings.mode == "act":
                final_ok = self._run_chess_loop(goal, settings, history)
                final_msg = history[-1]["summary"] if history else "Chess session ended."
                return

            memory = load_memory()
            for step_idx in range(1, max(1, settings.max_steps) + 1):
                if not self._wait_if_paused():
                    final_msg = "Stopped."
                    break

                step_t0 = time.time()
                context = get_screen_context(
                    blocked_apps=settings.blocked_apps,
                    shared_app=settings.shared_app,
                    max_width=settings.screenshot_max_width,
                    quality=settings.screenshot_quality,
                    max_elements=80,
                )
                shot = context["screenshot"]
                fg = context["foreground"] or {}
                elements = context["elements"]

                with self._lock:
                    steering_copy = list(self._steering)

                prompt = build_user_prompt(
                    goal=goal,
                    mode=settings.mode,
                    language=settings.language,
                    context=context,
                    history=history,
                    memory=memory,
                    steering=steering_copy,
                )

                action = call_vision_model(
                    settings,
                    prompt_text=prompt,
                    b64_jpeg=shot["b64_jpeg"] if shot else None,
                    on_retry=lambda msg: self.on_event({"type": "status", "status": "running", "message": msg}),
                    stop_event=self._stop_event,
                )

                kind = str(action.get("action", "")).lower().strip()
                reason = str(action.get("reason", "") or "").strip()

                # Duplicate-action loop breaker
                sig = f"{kind}:{action.get('element_id')}:{action.get('x')}:{action.get('y')}:{action.get('text')}:{action.get('keys')}:{action.get('target')}"
                if len(recent_sigs) >= 2 and recent_sigs[-1] == sig and recent_sigs[-2] == sig:
                    final_msg = f"Stopped repeating the same action ({kind}) with no progress."
                    self.on_event({"type": "done", "status": "warn", "message": final_msg})
                    break
                recent_sigs.append(sig)

                if kind == "done":
                    final_ok = True
                    final_msg = str(action.get("message", "Done."))
                    self.on_event({"type": "done", "status": "ok", "message": final_msg})
                    if settings.tts_enabled:
                        speak_async(final_msg, settings=settings)
                    break

                if kind == "ask_user":
                    final_msg = str(action.get("message", "I need your input to continue."))
                    self.on_event({"type": "done", "status": "ask", "message": final_msg})
                    if settings.tts_enabled:
                        speak_async(final_msg, settings=settings)
                    break

                # Resolve target UI element + pre-click verification (and focused element for type guardrails)
                target_elem = None
                if kind == "click" and action.get("element_id") is not None:
                    try:
                        eid = int(action["element_id"])
                    except (TypeError, ValueError):
                        eid = None
                    if eid is not None:
                        expected_name = str(action.get("element_name", "") or "")
                        fresh_fg = get_foreground_window_info()
                        fresh_elems = read_ui_elements(fresh_fg.hwnd if fresh_fg else None, max_elements=80) or elements
                        target_elem = verify_target_element(eid, expected_name, fresh_elems)
                        if not target_elem:
                            target_elem = next((e for e in elements if e.get("id") == eid), None)
                elif kind == "type":
                    target_elem = get_focused_element_info()

                # Safety guardrails check
                decision = evaluate_action(
                    action,
                    target_element=target_elem,
                    foreground_title=str(fg.get("title", "")),
                    foreground_elevated=bool(fg.get("elevated", False)),
                    confirm_risky=settings.confirm_risky,
                )
                if not decision.allowed:
                    final_msg = decision.blocked_reason
                    self.on_event({"type": "done", "status": "blocked", "message": final_msg})
                    if settings.tts_enabled:
                        speak_async(final_msg, settings=settings)
                    break

                # Enforce read-only Preview / Teach modes before confirm modals (no physical execution happens)
                if settings.mode in {"preview", "teach"} and kind not in {"annotate", "wait", "done", "ask_user", "remember"}:
                    if target_elem and self.overlay and settings.show_overlay:
                        r = target_elem.get("rect")
                        if r and len(r) == 4:
                            self.overlay.show_box(r[0], r[1], max(24, r[2] - r[0]), max(24, r[3] - r[1]), reason or str(target_elem.get("name", kind)), duration=2.5)
                        elif "center" in target_elem:
                            cx, cy = target_elem["center"]
                            self.overlay.show_box(cx - 60, cy - 24, 120, 48, reason or kind, duration=2.5)
                    elif shot is not None and action.get("x") is not None and action.get("y") is not None and self.overlay and settings.show_overlay:
                        try:
                            sx, sy = img_xy_to_screen(float(action["x"]), float(action["y"]), shot)
                            self.overlay.show_box(sx - 60, sy - 24, 120, 48, reason or kind, duration=2.5)
                        except (TypeError, ValueError):
                            pass
                    summary = f"[{settings.mode.title()} blocked {kind}] {reason or action.get('target') or action.get('text') or ''}".strip()
                    elapsed_ms = int((time.time() - step_t0) * 1000)
                    step_rec = {"index": step_idx, "kind": "annotate", "summary": summary, "reason": reason, "ms": elapsed_ms}
                    history.append(step_rec)
                    self.on_event({"type": "step", "step": step_rec})
                    continue

                if decision.requires_confirm:
                    if not self._ask_confirm(decision.risk_reason, action):
                        final_msg = "Action declined by user."
                        self.on_event({"type": "done", "status": "cancelled", "message": final_msg})
                        break

                if not self._wait_if_paused():
                    final_msg = "Stopped."
                    break

                # Re-check live foreground elevation/privacy before physical execution (focus may have shifted)
                if kind in {"click", "double_click", "right_click", "type", "press_key", "hotkey", "drag", "scroll"}:
                    live_fg = get_foreground_window_info()
                    if live_fg:
                        live_hay = f"{live_fg.title} {live_fg.process_name}".lower()
                        blocked_l = [b.strip().lower() for b in (settings.blocked_apps or []) if b.strip()]
                        if any(b in live_hay for b in blocked_l):
                            final_msg = f"Blocked: '{live_fg.title}' is on the privacy blocklist."
                            self.on_event({"type": "done", "status": "blocked", "message": final_msg})
                            break
                        live_focused = get_focused_element_info() if kind == "type" else target_elem
                        recheck = evaluate_action(
                            action,
                            target_element=live_focused,
                            foreground_title=live_fg.title,
                            foreground_elevated=live_fg.elevated,
                            confirm_risky=False,
                        )
                        if not recheck.allowed:
                            final_msg = recheck.blocked_reason
                            self.on_event({"type": "done", "status": "blocked", "message": final_msg})
                            if settings.tts_enabled:
                                speak_async(final_msg, settings=settings)
                            break

                # Execute action
                summary = self._execute_action(kind, action, target_elem, shot, settings)
                elapsed_ms = int((time.time() - step_t0) * 1000)
                step_rec = {
                    "index": step_idx,
                    "kind": kind,
                    "summary": summary,
                    "reason": reason,
                    "ms": elapsed_ms,
                }
                history.append(step_rec)
                self.on_event({"type": "step", "step": step_rec})

                # Smart adaptive settle delay (faster for typing/keys, slightly longer for clicks)
                if kind in {"type", "press_key", "hotkey", "scroll"}:
                    time.sleep(0.15)
                elif kind in {"click", "drag", "focus_window"}:
                    time.sleep(0.30)
            else:
                final_msg = f"Reached step limit ({settings.max_steps})."
                self.on_event({"type": "done", "status": "warn", "message": final_msg})
        except Exception as exc:
            final_msg = f"Error: {exc}"
            self.on_event({"type": "error", "message": final_msg})
        finally:
            if self.overlay:
                self.overlay.clear()
            save_run(
                {
                    "goal": goal,
                    "mode": settings.mode,
                    "provider": settings.provider,
                    "model": settings.model,
                    "ok": final_ok,
                    "duration_s": round(time.time() - t0, 2),
                    "steps": history,
                    "message": final_msg,
                }
            )
            with self._lock:
                self.running = False
                self.paused = False
                self._stopping = False

    def _run_chess_loop(self, goal: str, settings: Settings, history: list[dict[str, Any]]) -> bool:
        self.on_event({"type": "step", "step": {"kind": "chess", "summary": "Scanning screen for chess board..."}})
        state = read_game_state(settings)
        if not state:
            msg = "No chess board detected on screen. Open a game on chess.com, lichess.org, or another chess site."
            self.on_event({"type": "done", "status": "warn", "message": msg})
            history.append({"summary": msg})
            return False

        bbox = state["bbox"]
        orientation = state["orientation"]
        board = state["board"]
        our_color = state["our_color"]
        self_play = is_self_play_command(goal)
        played_count = 0

        if self.overlay and settings.show_overlay:
            self.overlay.show_box(bbox[0], bbox[1], bbox[2] - bbox[0], bbox[3] - bbox[1], f"Chess ({orientation})", duration=2.0)

        while not self._stop_event.is_set():
            if not self._wait_if_paused():
                break

            if board.is_game_over():
                res = board.result()
                msg = f"Game over! Result: {res} ({played_count} moves played)."
                self.on_event({"type": "done", "status": "ok", "message": msg})
                history.append({"summary": msg})
                if settings.tts_enabled:
                    speak_async(msg, settings=settings)
                return True

            # If it's not our turn in self-play, wait for the opponent's move
            if self_play and board.turn != our_color:
                self.on_event({"type": "status", "status": "running", "message": "Waiting for opponent's move..."})
                before_hash = board_region_hash(
                    bbox,
                    capture_screen(
                        blocked_apps=settings.blocked_apps,
                        shared_app=settings.shared_app,
                        max_width=settings.screenshot_max_width,
                        quality=settings.screenshot_quality,
                    ),
                )
                changed = False
                for _ in range(90):  # up to ~90s wait per opponent move
                    if self._stop_event.is_set() or not self._wait_if_paused():
                        return False
                    time.sleep(1.0)
                    fresh_shot = capture_screen(
                        blocked_apps=settings.blocked_apps,
                        shared_app=settings.shared_app,
                        max_width=settings.screenshot_max_width,
                        quality=settings.screenshot_quality,
                    )
                    if board_region_hash(bbox, fresh_shot) != before_hash:
                        changed = True
                        # Fast path: try UIA move list first (avoids a slow vision API call!)
                        try:
                            uia_tokens = extract_san_tokens_from_uia(read_ui_elements(max_elements=120, max_depth=8))
                            if uia_tokens:
                                uia_board, played = reconstruct_board_from_moves(uia_tokens)
                                if played > len(board.move_stack):
                                    board = uia_board
                                    break
                        except Exception:
                            pass
                        updated = read_game_state(settings, shot=fresh_shot)
                        if updated:
                            board = updated["board"]
                            bbox = updated["bbox"]
                            orientation = updated["orientation"]
                        break
                if not changed:
                    msg = "Timed out waiting for opponent's move."
                    self.on_event({"type": "done", "status": "warn", "message": msg})
                    history.append({"summary": msg})
                    return False
                continue

            # Pick move: honor explicit spoken move ("knight to f3", "castle") or run engine
            move = parse_named_move(goal, board) if played_count == 0 and not self_play else None
            if move is None:
                move = pick_best_move(board, time_limit=0.7, depth=3)

            if move not in board.legal_moves:
                msg = f"Skipped illegal move candidate: {move}"
                self.on_event({"type": "done", "status": "warn", "message": msg})
                history.append({"summary": msg})
                return False

            san = board.san(move)
            fx, fy = square_to_screen(move.from_square, bbox, orientation)
            tx, ty = square_to_screen(move.to_square, bbox, orientation)

            before_shot = capture_screen(
                blocked_apps=settings.blocked_apps,
                shared_app=settings.shared_app,
                max_width=settings.screenshot_max_width,
                quality=settings.screenshot_quality,
            )
            before_hash = board_region_hash(bbox, before_shot)

            if self.overlay and settings.show_overlay:
                self.overlay.show_pointer_pulse(fx, fy, f"Move {san}", duration=0.55)
            click_at(fx, fy, glide=settings.glide_cursor)
            time.sleep(0.14)
            if self.overlay and settings.show_overlay:
                self.overlay.show_pointer_pulse(tx, ty, san, duration=0.55)
            click_at(tx, ty, glide=settings.glide_cursor)
            time.sleep(0.35)

            after_shot = capture_screen(
                blocked_apps=settings.blocked_apps,
                shared_app=settings.shared_app,
                max_width=settings.screenshot_max_width,
                quality=settings.screenshot_quality,
            )
            after_hash = board_region_hash(bbox, after_shot)
            if after_hash == before_hash:
                # Fallback: drag piece if click-click didn't register
                drag_between(fx, fy, tx, ty, glide=settings.glide_cursor)
                time.sleep(0.35)
                after_shot = capture_screen(
                    blocked_apps=settings.blocked_apps,
                    shared_app=settings.shared_app,
                    max_width=settings.screenshot_max_width,
                    quality=settings.screenshot_quality,
                )
                if board_region_hash(bbox, after_shot) == before_hash:
                    msg = f"Move {san} did not register on board. Stopping instead of repeating."
                    self.on_event({"type": "done", "status": "warn", "message": msg})
                    history.append({"summary": msg})
                    return False

            board.push(move)
            played_count += 1
            step_msg = f"Played {san} ({move.uci()})"
            history.append({"index": played_count, "kind": "chess", "summary": step_msg, "ms": 700})
            self.on_event({"type": "step", "step": {"kind": "chess", "summary": step_msg}})

            if not self_play:
                self.on_event({"type": "done", "status": "ok", "message": step_msg})
                if settings.tts_enabled:
                    speak_async(f"Played {san}", settings=settings)
                return True

        msg = f"Chess self-play stopped after {played_count} moves."
        self.on_event({"type": "done", "status": "cancelled", "message": msg})
        history.append({"summary": msg})
        return False

    def _execute_action(
        self,
        kind: str,
        action: dict[str, Any],
        target_elem: dict[str, Any] | None,
        shot: dict[str, Any] | None,
        settings: Settings,
    ) -> str:
        def _f(key: str, default: float = 0.0) -> float:
            try:
                return float(action.get(key, default))
            except (TypeError, ValueError):
                return default

        def _i(key: str, default: int = 0) -> int:
            try:
                return int(float(action.get(key, default)))
            except (TypeError, ValueError):
                return default

        if kind == "click":
            if target_elem:
                sx, sy = target_elem["center"]
                label = target_elem.get("name") or target_elem.get("type") or "element"
            elif shot is not None:
                sx, sy = img_xy_to_screen(_f("x", 0), _f("y", 0), shot)
                label = str(action.get("reason") or f"({sx}, {sy})")
            else:
                sx, sy = _i("x", 0), _i("y", 0)
                label = f"({sx}, {sy})"

            button = str(action.get("button", "left")).lower()
            if button not in {"left", "right", "middle"}:
                button = "left"
            clicks = max(1, min(3, _i("clicks", 1)))
            if self.overlay and settings.show_overlay:
                self.overlay.show_pointer_pulse(sx, sy, label, duration=0.8)
            click_at(sx, sy, button=button, clicks=clicks, glide=settings.glide_cursor)
            return f"Clicked {label} at ({sx}, {sy})"

        if kind == "type":
            text = str(action.get("text", ""))
            replace = bool(action.get("replace", True))
            enter = bool(action.get("press_enter", False))
            type_text(text, replace=replace, press_enter=enter)
            preview = text if len(text) <= 40 else text[:37] + "..."
            return f"Typed '{preview}'" + (" + Enter" if enter else "")

        if kind == "press_key":
            key = str(action.get("key", ""))
            ok = press_key(key)
            return f"Pressed {key}" if ok else f"Unknown key: {key}"

        if kind == "hotkey":
            keys = action.get("keys", "")
            ok = press_hotkey(keys)
            return f"Pressed {keys}" if ok else f"Unknown hotkey: {keys}"

        if kind == "scroll":
            if shot is not None:
                sx, sy = img_xy_to_screen(_f("x", 500), _f("y", 400), shot)
            else:
                sx, sy = _i("x", 640), _i("y", 400)
            dy = _i("dy", -4)
            dx = _i("dx", 0)
            scroll_at(sx, sy, dy=dy, dx=dx)
            return f"Scrolled ({dx}, {dy}) at ({sx}, {sy})"

        if kind == "drag":
            if shot is not None:
                x1, y1 = img_xy_to_screen(_f("x1", 0), _f("y1", 0), shot)
                x2, y2 = img_xy_to_screen(_f("x2", 0), _f("y2", 0), shot)
            else:
                x1, y1 = _i("x1", 0), _i("y1", 0)
                x2, y2 = _i("x2", 0), _i("y2", 0)
            drag_between(x1, y1, x2, y2, glide=settings.glide_cursor)
            return f"Dragged ({x1},{y1}) → ({x2},{y2})"

        if kind == "open_app":
            raw = str(action.get("target", ""))
            target = resolve_app_target(raw)
            msg = open_target(target)
            time.sleep(0.8)
            return msg

        if kind == "focus_window":
            query = str(action.get("query", ""))
            win = focus_window(query)
            return f"Focused '{win.title}'" if win else f"Window not found: {query}"

        if kind == "annotate":
            if shot is not None:
                sx, sy = img_xy_to_screen(_f("x", 300), _f("y", 300), shot)
                scale = float(shot.get("scale", 1.0)) or 1.0
                w = int(round(_f("w", 160) / scale))
                h = int(round(_f("h", 48) / scale))
            else:
                sx, sy, w, h = _i("x", 300), _i("y", 300), _i("w", 160), _i("h", 48)
            label = str(action.get("label", ""))
            if self.overlay and settings.show_overlay:
                self.overlay.show_box(sx, sy, w, h, label, duration=3.0)
            return f"Highlighted '{label}'"

        if kind == "remember":
            fact = str(action.get("fact", "")).strip()
            if fact:
                add_memory(fact)
            return f"Remembered: {fact}"

        if kind == "wait":
            secs = max(0.2, min(5.0, _f("seconds", 1.0)))
            time.sleep(secs)
            return f"Waited {secs:.1f}s"

        return f"Ignored unknown action: {kind}"
