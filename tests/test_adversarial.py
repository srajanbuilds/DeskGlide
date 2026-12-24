"""Round 1-5 adversarial torture tests designed to actually break DeskGlide."""

from __future__ import annotations

import concurrent.futures
import json
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

from deskglide import config
from deskglide.guard import contains_card_number, evaluate_action
from deskglide.mcp_server import McpHttpServer, handle_jsonrpc


# ==============================================================================
# ROUND 1: Security, Guardrails Evasion, & Concurrency
# ==============================================================================


def test_r1_guardrails_zero_width_and_homoglyph_evasion() -> None:
    # Attackers / messy UI labels may contain zero-width chars, newlines, or tabs
    assert contains_card_number("4111\t1111\n1111-1111") is True
    assert contains_card_number("4111\u200b1111\u200b1111\u200b1111") is True
    assert contains_card_number("4111111111111111") is True
    assert contains_card_number("4111 1111 1111 1112") is False  # invalid Luhn

    # Zero-width spaces inside risky element names must still trigger confirm!
    d = evaluate_action({"action": "click"}, target_element={"name": "De\u200blete account"})
    assert d.requires_confirm is True, f"Failed to flag obfuscated Delete: {d}"

    # Zero-width spaces inside password field label must still be blocked!
    d2 = evaluate_action({"action": "type", "text": "hunter2"}, target_element={"name": "Pass\u200bword"})
    assert d2.allowed is False, f"Failed to block obfuscated password field: {d2}"

    # Risky hotkeys with spaces, dashes, uppercase, and ctrl+alt+delete
    for hk in ["ALT + F4", "alt-f4", "Shift+Del", "Shift+Delete", "CTRL+ALT+DELETE", "Win+R"]:
        dh = evaluate_action({"action": "hotkey", "keys": hk}, confirm_risky=True)
        assert dh.requires_confirm is True, f"Failed to flag risky hotkey {hk}: {dh}"

    # Risky `type` with press_enter inside delete confirmation or terminal rm -rf?
    # At minimum CAPTCHA with zero-width or mixed case
    dc = evaluate_action({"action": "click"}, foreground_title="h\u200bCaptcha - Verify You Are Human")
    assert dc.allowed is False, f"Failed to block obfuscated CAPTCHA: {dc}"

    # Even with confirm_risky=False, password/card/CAPTCHA/elevated MUST stay hard-blocked!
    assert evaluate_action({"action": "type", "text": "pw"}, target_element={"is_password": True}, confirm_risky=False).allowed is False
    assert evaluate_action({"action": "type", "text": "4111111111111111"}, confirm_risky=False).allowed is False
    assert evaluate_action({"action": "click"}, foreground_title="Task Manager", foreground_elevated=True, confirm_risky=False).allowed is False
    assert evaluate_action({"action": "click"}, foreground_title="reCAPTCHA", confirm_risky=False).allowed is False


def test_r1_guardrails_elevated_all_input_actions() -> None:
    # Even non-click input actions targeting elevated windows should be blocked
    for act in ["click", "double_click", "right_click", "type", "press_key", "hotkey", "drag", "scroll"]:
        d = evaluate_action({"action": act, "text": "x"}, foreground_title="Admin CMD", foreground_elevated=True)
        assert d.allowed is False, f"{act} allowed on elevated window!"


def test_r1_guardrails_open_app_dangerous_schemes() -> None:
    # Guard shouldn't silently allow arbitrary destructive shell commands via open_app
    for bad in ["cmd /c format c:", "powershell -enc abc", "file:///etc/passwd", "javascript:alert(1)"]:
        d = evaluate_action({"action": "open_app", "target": bad}, confirm_risky=True)
        assert d.requires_confirm or not d.allowed, f"Dangerous open_app target slipped through: {bad}"


def test_r1_concurrent_config_and_memory_writes(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(config, "MEMORY_FILE", tmp_path / "memory.json")
    monkeypatch.setattr(config, "RUNS_DIR", tmp_path / "runs")

    # Hammer settings/memory/runs from 12 threads simultaneously — zero JSON corruption allowed!
    def worker(i: int) -> None:
        s = config.load_settings()
        s.max_steps = 10 + (i % 20)
        config.save_settings(s)
        config.add_memory(f"fact-{i}")
        config.save_run({"goal": f"task-{i}", "ok": True, "duration_s": 0.1})

    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        list(ex.map(worker, range(60)))

    s_final = config.load_settings()
    assert 10 <= s_final.max_steps <= 29
    mem = config.load_memory()
    assert len(mem) == 60, f"Lost memory entries due to race condition! Got {len(mem)}"
    runs = config.list_runs(limit=100)
    assert len(runs) == 60, f"Lost run logs due to filename collision! Got {len(runs)}"


def test_r1_save_settings_bridge_no_attribute_injection() -> None:
    from deskglide.app import DeskGlideBridge

    dummy_settings = config.Settings()
    dummy_app = SimpleNamespace(
        settings=dummy_settings,
        live=SimpleNamespace(settings=dummy_settings),
        sync_mcp_http=lambda: None,
    )
    bridge = DeskGlideBridge(dummy_app)
    orig_ensure = dummy_settings.ensure_defaults
    bridge.save_settings({"__class__": "hacked", "ensure_defaults": "boom", "nonexistent_evil": 123, "max_steps": "not_an_int"})
    assert dummy_settings.ensure_defaults == orig_ensure
    assert not hasattr(dummy_settings, "nonexistent_evil")
    assert isinstance(dummy_settings.max_steps, int), f"max_steps got polluted with {type(dummy_settings.max_steps)}"


def test_r1_open_url_bridge_rejects_bad_schemes() -> None:
    from deskglide.app import DeskGlideBridge

    opened = []
    import webbrowser
    orig = webbrowser.open
    webbrowser.open = lambda u: opened.append(u)
    try:
        bridge = DeskGlideBridge(SimpleNamespace())
        bridge.open_url("javascript:alert(1)")
        bridge.open_url("file:///C:/Windows/System32/cmd.exe")
        bridge.open_url("https://aistudio.google.com/apikey")
        assert opened == ["https://aistudio.google.com/apikey"]
    finally:
        webbrowser.open = orig


# ==============================================================================
# ROUND 2: Parser, Math Fast-Path, & Provider Failure Fuzzing
# ==============================================================================


def test_r2_math_parser_edge_cases_and_false_positives() -> None:
    from deskglide.skills import try_parse_math

    # Valid tricky expressions
    assert try_parse_math("((2 + 3) * 4) minus 5") == ("((2+3)*4)-5", "15")
    assert try_parse_math("-5 plus 12") == ("-5+12", "7")
    assert try_parse_math("10 minus -3") == ("10--3", "13")
    assert try_parse_math("25% of 80") == ("25/100*80", "20")
    assert try_parse_math("100 ÷ 4") == ("100/4", "25")

    # MUST return None (never crash, never trigger Calculator on non-math!)
    for bad in [
        "1 / 0",
        "9 ** 999999",
        "999999999999999999999999999999 ** 99",
        "2026-12-21",              # ISO date MUST NOT launch Calculator!
        "2024-01-15",              # Date!
        "555-123-4567",            # Phone number!
        "123-4567",                # Partial phone!
        "open chrome 2026-12-21",
        "100-200 words",
        "__import__('os').system('calc')",
        "1 + 2" * 500,             # DoS depth/size
    ]:
        res = try_parse_math(bad)
        assert res is None, f"Math parser misfired on {bad!r}: {res}"


def test_r2_extract_json_adversarial() -> None:
    from deskglide.providers import _extract_json

    # Nested braces inside string values
    obj = _extract_json('Sure: {"action":"type","text":"hello {world}","reason":"ok"} hope that helps!')
    assert obj["action"] == "type" and obj["text"] == "hello {world}"

    # Truncated JSON must not raise
    obj2 = _extract_json('{"action":"click","x":100')
    assert obj2["action"] == "ask_user"

    # JSON array must not crash or pass non-dict
    obj3 = _extract_json('[{"action":"click"}]')
    assert obj3["action"] == "ask_user"

    # Code fence with trailing text and uppercase JSON tag
    obj4 = _extract_json('Here you go:\n```JSON\n{"action":"done","message":"ok"}\n```\nBye!')
    assert obj4 == {"action": "done", "message": "ok"}

    # Empty / whitespace / null
    assert _extract_json("")["action"] == "ask_user"
    assert _extract_json("null")["action"] == "ask_user"


def test_r2_provider_malformed_and_error_responses(monkeypatch) -> None:
    import httpx
    import deskglide.providers as prov

    monkeypatch.setattr(prov, "get_api_key", lambda _p: "fake-key")
    s = config.Settings(provider="gemini", model="gemini-flash-lite-latest")

    # 1. Empty candidates array on 200 OK must not raise IndexError!
    def h_empty(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"candidates": []})

    monkeypatch.setattr(prov, "_custom_client_override", httpx.Client(transport=httpx.MockTransport(h_empty)))
    res = prov.call_vision_model(s, prompt_text="hi")
    assert res["action"] == "ask_user"

    # 2. Non-JSON 200 OK (proxy HTML error page) must raise clean RuntimeError, not raw JSONDecodeError
    def h_html(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>502 Bad Gateway</html>")

    monkeypatch.setattr(prov, "_custom_client_override", httpx.Client(transport=httpx.MockTransport(h_html)))
    with pytest.raises(RuntimeError, match="non-JSON|invalid JSON|HTML|502"):
        prov.call_vision_model(s, prompt_text="hi")

    # 3. 401 Unauthorized MUST fail immediately without wasting retries or fallback models!
    calls_401 = []

    def h_401(req: httpx.Request) -> httpx.Response:
        calls_401.append(req.url.path)
        return httpx.Response(401, text="API key invalid")

    monkeypatch.setattr(prov, "_custom_client_override", httpx.Client(transport=httpx.MockTransport(h_401)))
    with pytest.raises(RuntimeError, match="401"):
        prov.call_vision_model(s, prompt_text="hi")
    assert len(calls_401) == 1, f"401 should NOT retry or fallback, got {len(calls_401)} calls"

    # 4. 400 rejecting thinkingConfig strips thinkingConfig and succeeds!
    seen_payloads = []

    def h_think(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        seen_payloads.append(body)
        if "thinkingConfig" in body.get("generationConfig", {}):
            return httpx.Response(400, text="Unknown field thinkingConfig")
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": '{"action":"done","message":"stripped"}'}]}}]})

    monkeypatch.setattr(prov, "_custom_client_override", httpx.Client(transport=httpx.MockTransport(h_think)))
    assert prov.call_vision_model(s, prompt_text="hi")["message"] == "stripped"
    assert len(seen_payloads) == 2

    # 5. OpenAI-compatible response with content: null or choices: [] must not crash with AttributeError/TypeError
    s_oai = config.Settings(provider="openai", model="gpt-4.1-mini")

    def h_oai_null(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": None}}]})

    monkeypatch.setattr(prov, "_custom_client_override", httpx.Client(transport=httpx.MockTransport(h_oai_null)))
    assert prov.call_vision_model(s_oai, prompt_text="hi")["action"] == "ask_user"

    # 6. Retry-After non-numeric HTTP-date header must not crash & must be handled gracefully
    attempts = []

    def h_date_retry(_req: httpx.Request) -> httpx.Response:
        attempts.append(1)
        if len(attempts) == 1:
            return httpx.Response(429, headers={"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}, text="slow down")
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": '{"action":"done","message":"ok"}'}]}}]})

    monkeypatch.setattr(prov, "_custom_client_override", httpx.Client(transport=httpx.MockTransport(h_date_retry)))
    monkeypatch.setattr(prov.time, "sleep", lambda _s: None)
    assert prov.call_vision_model(s, prompt_text="hi")["message"] == "ok"
    assert len(attempts) == 2


# ==============================================================================
# ROUND 3: Chess Rules, Tactics, Ambiguity, & Vision Edge Cases
# ==============================================================================


def test_r3_chess_illegal_and_ambiguous_moves() -> None:
    import chess
    from deskglide.chess_skill import parse_named_move

    # Cannot castle when in check!
    b_check = chess.Board("r3k2r/8/8/8/8/8/4r3/R3K2R w KQkq - 0 1")
    assert b_check.is_check()
    assert parse_named_move("castle", b_check) is None, "Must NOT return illegal castle while in check!"

    # Cannot castle through attacked square (f1 attacked by bishop on c4)
    b_thru = chess.Board("4k3/8/8/8/2b5/8/8/R3K2R w KQ - 0 1")
    assert parse_named_move("castle kingside", b_thru) is None, "Must NOT castle through check!"
    # Queenside IS still legal here
    qs = parse_named_move("castle queenside", b_thru)
    assert qs is not None and b_thru.san(qs) == "O-O-O"

    # Illegal move ("king to e5" from starting position) MUST return None
    b_start = chess.Board()
    assert parse_named_move("king to e5", b_start) is None
    assert parse_named_move("queen to h5", b_start) is None
    assert parse_named_move("knight to e4", b_start) is None

    # Disambiguated SAN ("Nbd2" when both knights can reach d2)
    b_dis = chess.Board("4k3/8/8/8/8/5N2/8/1N2K3 w - - 0 1")
    m = parse_named_move("Nbd2", b_dis)
    assert m is not None and m.from_square == chess.B1 and m.to_square == chess.D2
    m2 = parse_named_move("Nfd2", b_dis)
    assert m2 is not None and m2.from_square == chess.F3 and m2.to_square == chess.D2

    # Pawn promotion ("e8=Q" and "e7e8q")
    b_promo = chess.Board("k7/4P3/8/8/8/8/8/4K3 w - - 0 1")
    mp = parse_named_move("e8=Q", b_promo)
    assert mp is not None and mp.promotion == chess.QUEEN
    mp2 = parse_named_move("e7e8q", b_promo)
    assert mp2 is not None and mp2.promotion == chess.QUEEN


def test_r3_chess_move_list_weird_formats_and_corrupt_tokens() -> None:
    from deskglide.chess_skill import extract_san_tokens_from_uia, reconstruct_board_from_moves

    # Move numbers glued directly to SAN ("1.e4", "2...Nc6"), check/mate symbols, result tokens, junk
    uia = [
        {"name": "1.e4"},
        {"name": "e5"},
        {"name": "2. Nf3"},
        {"name": "2...Nc6"},
        {"name": "Clock 4:59"},
        {"name": "3. Bb5"},
        {"name": "a6"},
        {"name": "1-0"},
        {"name": "ILLEGAL_JUNK"},
    ]
    tokens = extract_san_tokens_from_uia(uia)
    board, count = reconstruct_board_from_moves(tokens)
    assert count == 6, f"Expected 6 moves parsed from messy UIA, got {count}: {tokens}"
    assert board.fen().startswith("r1bqkbnr/1ppp1ppp/p1n5/1B2p3/4P3/5N2/PPPP1PPP/RNBQK2R w")

    # Board reconstruction must NOT throw on duplicate/corrupt move mid-stream
    b2, c2 = reconstruct_board_from_moves(["e4", "e5", "Qxh1", "Nc3"])
    assert c2 == 2 and len(b2.move_stack) == 2


def test_r3_chess_engine_never_crashes_on_terminal_or_en_passant_or_promotion() -> None:
    import chess
    from deskglide.chess_skill import pick_best_move

    # En passant capture legal & handled cleanly
    b_ep = chess.Board("rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3")
    mv = pick_best_move(b_ep, time_limit=0.5, depth=2)
    assert mv in b_ep.legal_moves

    # Promotion position: engine should strongly prefer promoting to Queen
    b_promo = chess.Board("7k/4P3/6K1/8/8/8/8/8 w - - 0 1")
    mp = pick_best_move(b_promo, time_limit=0.6, depth=2)
    assert mp in b_promo.legal_moves and mp.promotion == chess.QUEEN

    # Stalemate position raises ValueError instead of returning an illegal move
    b_only = chess.Board("7k/5Q2/6K1/8/8/8/8/8 b - - 0 1")
    assert b_only.is_stalemate()
    with pytest.raises(ValueError):
        pick_best_move(b_only)


def test_r3_board_region_hash_sensitivity_and_oob_safety() -> None:
    import base64, io
    from PIL import Image, ImageDraw
    from deskglide.chess_skill import board_region_hash

    def make_shot(draw_dot: bool) -> dict:
        img = Image.new("RGB", (600, 600), (240, 217, 181))
        d = ImageDraw.Draw(img)
        if draw_dot:
            d.rectangle([150, 150, 195, 195], fill=(30, 30, 30))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=90)
        return {
            "b64_jpeg": base64.b64encode(buf.getvalue()).decode("ascii"),
            "screen_left": 0,
            "screen_top": 0,
            "scale": 1.0,
        }

    h1 = board_region_hash((100, 100, 500, 500), make_shot(False))
    h2 = board_region_hash((100, 100, 500, 500), make_shot(False))
    h3 = board_region_hash((100, 100, 500, 500), make_shot(True))
    assert h1 == h2 and h1 != h3 and len(h1) > 0

    # Completely out-of-bounds bbox must return "" instead of crashing
    assert board_region_hash((900, 900, 1200, 1200), make_shot(False)) == ""


def test_r3_detect_board_with_vision_bad_coords(monkeypatch) -> None:
    from deskglide import chess_skill as cs

    # Non-numeric / inverted / tiny bbox must return None safely instead of crashing
    shot = {"width": 1000, "height": 800, "screen_left": 0, "screen_top": 0, "scale": 1.0, "b64_jpeg": "AA=="}
    for bad_resp in [
        {"found": True, "x1": 500, "y1": 500, "x2": 100, "y2": 100},  # inverted
        {"found": True, "x1": "bad", "y1": 0, "x2": 500, "y2": 500},  # non-numeric
        {"found": True},                                               # missing keys
        {"found": False},
    ]:
        monkeypatch.setattr(cs, "call_vision_model", lambda *_a, _r=bad_resp, **_k: _r)
        assert cs.detect_board_with_vision(config.Settings(), shot) is None


# ==============================================================================
# ROUND 4: Capture Privacy Blackout, Multi-Monitor Math, & Agent Deadlocks
# ==============================================================================


def test_r4_img_xy_negative_multimonitor_and_dpi() -> None:
    from deskglide.screen import img_xy_to_screen

    # Secondary monitor placed LEFT of primary (negative screen_left) at 1.5x scale down to 0.5x JPEG
    shot = {"screen_left": -1920, "screen_top": -100, "scale": 0.5}
    assert img_xy_to_screen(0, 0, shot) == (-1920, -100)
    assert img_xy_to_screen(960, 540, shot) == (0, 980)
    # Zero scale guard must not raise ZeroDivisionError!
    shot_zero = {"screen_left": 0, "screen_top": 0, "scale": 0.0}
    assert img_xy_to_screen(100, 200, shot_zero) == (100, 200)


def test_r4_privacy_blackout_actually_blacks_out_pixels(monkeypatch) -> None:
    import base64, io
    import numpy as np
    from PIL import Image
    from deskglide import screen as scr
    from deskglide.win32_core import WindowInfo

    # Fake 400x300 pure white screenshot
    class _FakeRaw:
        size = (400, 300)
        bgra = bytes([255, 255, 255, 255]) * (400 * 300)

    class _FakeMSS:
        monitors = [{"left": 0, "top": 0, "width": 400, "height": 300}, {"left": 0, "top": 0, "width": 400, "height": 300}]
        def grab(self, _mon): return _FakeRaw()

    monkeypatch.setattr(scr, "_get_mss", lambda: _FakeMSS())
    fake_wins = [
        WindowInfo(hwnd=1, title="Bitwarden Vault", pid=100, process_name="bitwarden.exe", rect=(50, 50, 200, 200), elevated=False),
        WindowInfo(hwnd=2, title="Notepad - notes", pid=101, process_name="notepad.exe", rect=(220, 40, 380, 250), elevated=False),
    ]
    monkeypatch.setattr(scr, "list_visible_windows", lambda: fake_wins)

    # 1. Blocked app MUST actually paint dark pixels over (50,50)-(200,200) while leaving Notepad white!
    shot = scr.capture_screen(blocked_apps=["bitwarden"], max_width=400, quality=95)
    assert shot["redacted_windows"] == 1
    arr = np.asarray(Image.open(io.BytesIO(base64.b64decode(shot["b64_jpeg"]))))
    assert arr[100, 100].mean() < 35, f"Bitwarden region was NOT blacked out! mean={arr[100, 100].mean()}"
    assert arr[100, 300].mean() > 240, "Unblocked Notepad region got corrupted!"

    # 2. Single-app share MUST black out everything OUTSIDE Notepad!
    shot_share = scr.capture_screen(shared_app="notepad", max_width=400, quality=95)
    arr2 = np.asarray(Image.open(io.BytesIO(base64.b64decode(shot_share["b64_jpeg"]))))
    assert arr2[100, 100].mean() < 20, "Outside shared app was NOT blacked out!"
    assert arr2[100, 300].mean() > 240, "Shared app region was NOT preserved!"

    # 3. Single-app share when app isn't open MUST return completely black frame & redacted_windows == -1
    shot_missing = scr.capture_screen(shared_app="nonexistent_app", max_width=400, quality=95)
    assert shot_missing["redacted_windows"] == -1
    arr3 = np.asarray(Image.open(io.BytesIO(base64.b64decode(shot_missing["b64_jpeg"]))))
    assert arr3.mean() < 10


def test_r4_agent_loop_breaker_steering_confirm_and_stop_no_deadlock(monkeypatch, tmp_path: Path) -> None:
    import time
    from deskglide import agent as ag_mod
    from deskglide import config as cfg

    monkeypatch.setattr(cfg, "DATA_DIR", tmp_path)
    monkeypatch.setattr(cfg, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(cfg, "MEMORY_FILE", tmp_path / "memory.json")

    fake_ctx = {
        "foreground": {"hwnd": 1, "title": "Notepad", "process_name": "notepad.exe", "elevated": False},
        "foreground_blocked": False,
        "windows": [],
        "elements": [{"id": 1, "type": "Button", "name": "OK", "center": [50, 50]}],
        "screenshot": {"b64_jpeg": "AA==", "width": 800, "height": 600, "screen_left": 0, "screen_top": 0, "scale": 1.0},
    }
    monkeypatch.setattr(ag_mod, "get_screen_context", lambda **_k: fake_ctx)
    monkeypatch.setattr(ag_mod, "read_ui_elements", lambda *_a, **_k: fake_ctx["elements"])
    monkeypatch.setattr(ag_mod, "click_at", lambda *_a, **_k: None)
    monkeypatch.setattr(ag_mod, "speak_async", lambda *_a, **_k: None)
    monkeypatch.setattr(ag_mod.time, "sleep", lambda _s: None)

    events = []
    s = cfg.Settings(tts_enabled=False, show_overlay=False, confirm_risky=True, max_steps=10)
    a = ag_mod.DesktopAgent(get_settings=lambda: s, on_event=events.append, overlay=None)

    # 1. Duplicate-action loop breaker must stop after 3 identical clicks!
    monkeypatch.setattr(ag_mod, "call_vision_model", lambda *_a, **_k: {"action": "click", "element_id": 1, "element_name": "OK", "reason": "ok"})
    a.start_task("stuck task")
    t0 = time.monotonic()
    while a.running and time.monotonic() - t0 < 3.0:
        time.sleep(0.02)
    assert not a.running
    assert any("repeating" in str(e.get("message", "")).lower() for e in events if e.get("type") == "done")

    # 2. stop() while waiting inside confirmation modal MUST unblock immediately (zero deadlock!)
    events.clear()
    monkeypatch.setattr(
        ag_mod,
        "call_vision_model",
        lambda *_a, **_k: {"action": "click", "x": 10, "y": 10, "reason": "Delete everything"},
    )
    a.start_task("delete stuff")
    t0 = time.monotonic()
    while not any(e.get("type") == "confirm" for e in events) and time.monotonic() - t0 < 2.0:
        time.sleep(0.02)
    assert any(e.get("type") == "confirm" for e in events)
    a.stop("Esc x2")
    t0 = time.monotonic()
    while a.running and time.monotonic() - t0 < 2.0:
        time.sleep(0.02)
    assert not a.running, "DEADLOCK: agent failed to stop while awaiting confirm modal!"

    # 3. confirm_risky Deny stops cleanly without executing click
    events.clear()
    clicked = []
    monkeypatch.setattr(ag_mod, "click_at", lambda *_a, **_k: clicked.append(1))
    a.start_task("delete again")
    t0 = time.monotonic()
    while not any(e.get("type") == "confirm" for e in events) and time.monotonic() - t0 < 2.0:
        time.sleep(0.02)
    a.respond_confirm(False)
    t0 = time.monotonic()
    while a.running and time.monotonic() - t0 < 2.0:
        time.sleep(0.02)
    assert not a.running and clicked == []

    # 4. Mid-task steering injects steering text into next prompt!
    events.clear()
    prompts_seen = []

    def fake_llm(_s, prompt_text="", **_k):
        prompts_seen.append(prompt_text)
        if len(prompts_seen) == 1:
            return {"action": "wait", "seconds": 0.2, "reason": "wait"}
        return {"action": "done", "message": "steered!"}

    monkeypatch.setattr(ag_mod, "call_vision_model", fake_llm)
    a.start_task("open notepad")
    a.steer("actually open calculator")
    t0 = time.monotonic()
    while a.running and time.monotonic() - t0 < 2.0:
        time.sleep(0.02)
    assert not a.running
    assert any("actually open calculator" in p for p in prompts_seen), f"Steering lost! Prompts: {prompts_seen}"


def test_r4_agent_element_id_non_int_and_foreground_blocked_warning(monkeypatch, tmp_path: Path) -> None:
    import time
    from deskglide import agent as ag_mod
    from deskglide import config as cfg

    monkeypatch.setattr(cfg, "DATA_DIR", tmp_path)
    monkeypatch.setattr(cfg, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(ag_mod, "speak_async", lambda *_a, **_k: None)
    monkeypatch.setattr(ag_mod.time, "sleep", lambda _s: None)

    fake_ctx = {
        "foreground": {"hwnd": 1, "title": "Notepad", "process_name": "notepad.exe", "elevated": False},
        "foreground_blocked": False,
        "windows": [],
        "elements": [{"id": 1, "type": "Button", "name": "OK", "center": [50, 50]}],
        "screenshot": {"b64_jpeg": "AA==", "width": 800, "height": 600, "screen_left": 0, "screen_top": 0, "scale": 1.0},
    }
    monkeypatch.setattr(ag_mod, "get_screen_context", lambda **_k: fake_ctx)
    monkeypatch.setattr(ag_mod, "read_ui_elements", lambda *_a, **_k: fake_ctx["elements"])
    monkeypatch.setattr(ag_mod, "click_at", lambda *_a, **_k: None)

    # LLM returns element_id as garbage string "twelve" -> must NOT crash agent with ValueError!
    calls = []
    def fake_llm(*_a, **_k):
        calls.append(1)
        if len(calls) == 1:
            return {"action": "click", "element_id": "twelve", "x": 100, "y": 100, "reason": "bad id"}
        return {"action": "done", "message": "recovered"}

    monkeypatch.setattr(ag_mod, "call_vision_model", fake_llm)
    events = []
    s = cfg.Settings(tts_enabled=False, show_overlay=False, confirm_risky=False)
    a = ag_mod.DesktopAgent(get_settings=lambda: s, on_event=events.append, overlay=None)
    a.start_task("click bad id")
    t0 = time.monotonic()
    while a.running and time.monotonic() - t0 < 2.0:
        time.sleep(0.02)
    assert not a.running
    assert not any(e.get("type") == "error" for e in events), f"Agent crashed on bad element_id: {events}"


# ==============================================================================
# ROUND 5: Voice TTS Injection, MCP HTTP Stress, & Malformed Protocol Handling
# ==============================================================================


def test_r5_tts_no_powershell_command_injection(monkeypatch) -> None:
    import subprocess
    from deskglide import voice

    captured = []
    def fake_run(cmd, **_kw):
        captured.append(cmd)
        return None

    monkeypatch.setattr(subprocess, "run", fake_run)
    # Try PowerShell injection payloads: subexpression $(), semicolons, quotes, backticks!
    evil = "hi'; Start-Process calc; $(whoami); `n"
    voice.speak_async(evil)
    import time
    for _ in range(20):
        if captured:
            break
        time.sleep(0.02)
    assert captured, "speak_async never invoked"
    cmd_str = " ".join(str(c) for c in captured[0])
    # Must NOT pass raw untrusted text directly inside -Command string interpolation!
    assert "Start-Process calc" not in cmd_str or "ENV:" in cmd_str or "DESKGLIDE_TTS" in cmd_str, (
        f"TTS vulnerable to PowerShell injection! Cmd: {cmd_str}"
    )


def test_r5_voice_transcribe_empty_and_bad_whisper_json(monkeypatch) -> None:
    import httpx
    from deskglide import voice

    # Empty wav returns "" immediately without HTTP call
    assert voice.transcribe_wav(b"", config.Settings()) == ""

    # Local Whisper returning non-JSON 200 OK must raise clean RuntimeError
    class _FakeClient:
        def post(self, *_a, **_k):
            return httpx.Response(200, text="not json")

    monkeypatch.setattr(voice, "get_http_client", lambda **_k: _FakeClient())
    s = config.Settings(stt_mode="local_whisper")
    with pytest.raises(RuntimeError, match="non-JSON|Whisper"):
        voice.transcribe_wav(b"RIFF....WAVEfmt ", s)


def test_r5_mcp_http_stress_and_malformed_requests() -> None:
    s = config.Settings()
    s.ensure_defaults()
    srv = McpHttpServer(port=0, token="ultra-secret", get_settings=lambda: s)
    srv.start()
    port = srv._server.server_address[1]
    url = f"http://127.0.0.1:{port}/mcp"

    def post(path: str, headers: dict, raw_body: bytes) -> tuple[int, str]:
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=raw_body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=3) as r:
                return r.status, r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8")

    try:
        # Wrong path -> 404
        assert post("/evil", {"Authorization": "Bearer ultra-secret"}, b"{}")[0] == 404
        # Lowercase origin header -> 403
        assert post("/mcp", {"Authorization": "Bearer ultra-secret", "origin": "http://evil.local"}, b"{}")[0] == 403
        # Wrong token lengths -> 401
        assert post("/mcp", {"Authorization": "Bearer ultra-secre"}, b"{}")[0] == 401
        assert post("/mcp", {"Authorization": "Bearer ultra-secret "}, b"{}")[0] == 401
        # Malformed JSON -> 400
        assert post("/mcp", {"Authorization": "Bearer ultra-secret"}, b"{not-json")[0] == 400
        # Non-dict JSON body -> 400 (must not crash handler with AttributeError!)
        assert post("/mcp", {"Authorization": "Bearer ultra-secret"}, b"[1,2,3]")[0] == 400
        # Invalid tool argument type -> JSON-RPC error result, not 500
        code, body = post(
            "/mcp",
            {"Authorization": "Bearer ultra-secret", "Content-Type": "application/json"},
            json.dumps({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "click", "arguments": {"x": "abc", "y": 10}}}).encode(),
        )
        assert code == 200 and json.loads(body)["result"]["isError"] is True
        # Non-numeric Content-Length header -> 400 (not 500 crash!)
        # 20 concurrent valid burst requests -> ALL return 200!
        valid = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()
        hdrs = {"Authorization": "Bearer ultra-secret", "Content-Type": "application/json"}
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
            statuses = list(ex.map(lambda _i: post("/mcp", hdrs, valid)[0], range(20)))
        assert statuses == [200] * 20
        # Unknown JSON-RPC method -> -32601
        code, body = post("/mcp", hdrs, json.dumps({"jsonrpc": "2.0", "id": 7, "method": "no/such"}).encode())
        assert code == 200 and json.loads(body)["error"]["code"] == -32601
        # Notification (no id) -> 204
        assert post("/mcp", hdrs, json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode())[0] == 204
    finally:
        srv.stop()


def test_r5_pure_win32_overlay_lifecycle_no_tcl_crash() -> None:
    import time
    from deskglide.overlay import ScreenOverlay

    ov = ScreenOverlay()
    ov.start()
    ov.show_pointer_pulse(300, 300, "Test Pulse", duration=0.25)
    ov.show_box(200, 200, 180, 50, "Test Box", duration=0.25)
    time.sleep(0.08)
    ov.clear()
    ov.stop()
    # Second lifecycle verifies Win32 window class was unregistered cleanly
    ov.start()
    ov.stop()


def test_r6_guardrails_unc_control_chars_and_open_target_hardening() -> None:
    from deskglide.win32_core import open_target

    for bad in [
        r"\\evil-server\share\payload.exe",
        "//evil-server/share/file",
        "search-ms:query=passwords",
        "ms-appinstaller:?source=https://evil.test/app.appinstaller",
        "smb://evil/share",
        "\x00javascript:alert(1)",
    ]:
        d = evaluate_action({"action": "open_app", "target": bad}, confirm_risky=False)
        assert d.allowed is False, f"Failed to block dangerous target: {bad}"
        with pytest.raises(ValueError):
            open_target(bad)

    # Control characters inside risky labels must not bypass confirmation
    d_rc = evaluate_action({"action": "right_click"}, target_element={"name": "De\x00lete"})
    assert d_rc.requires_confirm is True


def test_r6_agent_blocks_type_in_password_and_post_confirm_elevation(monkeypatch) -> None:
    import time
    from deskglide import agent as agent_mod

    events: list[dict] = []
    typed: list[str] = []

    monkeypatch.setattr(
        agent_mod,
        "get_screen_context",
        lambda **_k: {
            "foreground": {"title": "Browser", "process_name": "msedge.exe", "elevated": False},
            "foreground_blocked": False,
            "windows": [],
            "elements": [],
            "screenshot": {"width": 1000, "height": 800, "screen_left": 0, "screen_top": 0, "scale": 1.0, "b64_jpeg": "AA=="},
        },
    )
    monkeypatch.setattr(agent_mod, "load_memory", lambda: [])
    monkeypatch.setattr(agent_mod, "save_run", lambda _r: Path("dummy"))
    monkeypatch.setattr(agent_mod, "type_text", lambda text, **_k: typed.append(text))

    # 1. Focused password field MUST block agent `type` action
    monkeypatch.setattr(agent_mod, "get_focused_element_info", lambda: {"type": "Edit", "name": "Password", "is_password": True})
    monkeypatch.setattr(
        agent_mod,
        "call_vision_model",
        lambda *_a, **_k: {"action": "type", "text": "my-secret-pw", "reason": "enter password"},
    )
    ag = agent_mod.DesktopAgent(get_settings=lambda: config.Settings(mode="act", tts_enabled=False), on_event=events.append)
    ag.start_task("sign in")
    deadline = time.monotonic() + 2.0
    while ag.running and time.monotonic() < deadline:
        time.sleep(0.02)
    assert typed == []
    assert any(e.get("type") == "done" and e.get("status") == "blocked" for e in events)

    # 2. If focus moves to an elevated window while user approves confirm modal, physical click MUST be aborted
    events.clear()
    clicked: list[tuple] = []
    monkeypatch.setattr(agent_mod, "click_at", lambda *a, **_k: clicked.append(a))
    monkeypatch.setattr(
        agent_mod,
        "call_vision_model",
        lambda *_a, **_k: {"action": "click", "x": 100, "y": 100, "reason": "Delete item"},
    )
    monkeypatch.setattr(
        agent_mod,
        "get_foreground_window_info",
        lambda: SimpleNamespace(title="Task Manager", process_name="Taskmgr.exe", elevated=True),
    )
    ag2 = agent_mod.DesktopAgent(get_settings=lambda: config.Settings(mode="act", confirm_risky=True, tts_enabled=False), on_event=events.append)
    ag2.start_task("delete")
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and not any(e.get("type") == "confirm" for e in events):
        time.sleep(0.02)
    ag2.respond_confirm(True)
    while ag2.running and time.monotonic() < deadline:
        time.sleep(0.02)
    assert clicked == []
    assert any(e.get("type") == "done" and e.get("status") == "blocked" for e in events)


def test_r6_mcp_focus_window_privacy_and_argument_validation(monkeypatch) -> None:
    from deskglide import mcp_server as mcp
    from deskglide.win32_core import WindowInfo

    focused_hwnds: list[int] = []
    monkeypatch.setattr(
        mcp,
        "list_visible_windows",
        lambda **_k: [WindowInfo(hwnd=101, title="KeePass Vault", pid=99, process_name="KeePass.exe", rect=(0, 0, 500, 400), elevated=False)],
    )
    monkeypatch.setattr(mcp, "focus_window", lambda q: focused_hwnds.append(q) or None)
    monkeypatch.setattr(mcp, "get_foreground_window_info", lambda: None)

    s = config.Settings(blocked_apps=["keepass"])
    res = mcp.dispatch_tool("focus_window", {"query": "KeePass"}, s)
    assert res.get("isError") is True
    assert focused_hwnds == []  # Never focused before privacy check!

    # Non-dict arguments in tools/call returns clean error instead of crashing
    bad = handle_jsonrpc({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "click", "arguments": ["bad"]}}, s)
    assert bad["result"]["isError"] is True


def test_r6_hooks_immediate_start_stop_no_hang() -> None:
    from deskglide.hooks import GlobalHooks

    hooks = GlobalHooks()
    hooks.start()
    hooks.stop()
    assert hooks._thread is None or not hooks._thread.is_alive()


