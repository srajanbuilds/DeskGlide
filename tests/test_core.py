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


def test_verify_target_element() -> None:
    fresh = [
        {"id": 1, "name": "Cancel", "center": [100, 100]},
        {"id": 2, "name": "Save File", "center": [220, 100]},
    ]
    assert verify_target_element(2, "Save", fresh)["name"] == "Save File"
    # If ID shifted to wrong element, finds right element by name
    assert verify_target_element(1, "Save File", fresh)["id"] == 2
    assert verify_target_element(99, "Nonexistent", fresh) is None


def test_guardrails_password_card_captcha_risk() -> None:
    assert contains_card_number("4111 1111 1111 1111") is True
    assert contains_card_number("order number 12345") is False

    # Password field blocked
    d = evaluate_action({"action": "type", "text": "secret"}, target_element={"name": "Password", "is_password": True})
    assert d.allowed is False

    # Card number blocked
    d = evaluate_action({"action": "type", "text": "4111-1111-1111-1111"}, target_element={"name": "Input"})
    assert d.allowed is False

    # CAPTCHA blocked
    d = evaluate_action({"action": "click"}, foreground_title="Verify you are human - reCAPTCHA")
    assert d.allowed is False

    # Elevated window blocked
    d = evaluate_action({"action": "click"}, foreground_title="Task Manager", foreground_elevated=True)
    assert d.allowed is False

    # Risky action triggers confirmation
    d = evaluate_action({"action": "click", "reason": "Click Delete"}, target_element={"name": "Delete All"})
    assert d.allowed is True and d.requires_confirm is True

    # Benign click allowed silently
    d = evaluate_action({"action": "click", "reason": "Open menu"}, target_element={"name": "File"})
    assert d.allowed is True and d.requires_confirm is False


def test_json_extractor() -> None:
    obj = _extract_json('```json\n{"action":"done","message":"All set"}\n```')
    assert obj == {"action": "done", "message": "All set"}
    obj2 = _extract_json('Sure! Here is the step: {"action":"wait","seconds":1}')
    assert obj2["action"] == "wait"


def test_prompt_builder_and_presets() -> None:
    assert "gemini" in PROVIDER_PRESETS and "ollama" in PROVIDER_PRESETS
    prompt = build_user_prompt(
        goal="Open Notepad",
        mode="act",
        language="auto",
        context={
            "screenshot": {"width": 1280, "height": 720, "screen_left": 0, "screen_top": 0, "scale": 0.667},
            "foreground": {"title": "Desktop", "process_name": "explorer.exe", "elevated": False},
            "windows": [],
            "elements": [{"id": 1, "type": "Button", "name": "Start", "center": [24, 1050]}],
        },
        history=[],
        memory=["User prefers Edge"],
        steering=["Actually open WordPad"],
    )
    assert "Open Notepad" in prompt and "Actually open WordPad" in prompt and "User prefers Edge" in prompt


def test_keyring_roundtrip() -> None:
    prov = "_deskglide_unit_test_"
    assert set_api_key(prov, "test-secret-123") is True
    assert get_api_key(prov) == "test-secret-123"
    assert set_api_key(prov, "") is True
    assert get_api_key(prov) == ""


def test_live_capture_and_windows() -> None:
    wins = list_visible_windows()
    assert isinstance(wins, list)
    shot = capture_screen(max_width=640, quality=60)
    assert shot["width"] > 0 and shot["height"] > 0 and len(shot["b64_jpeg"]) > 100
    elems = read_ui_elements(max_elements=10)
    assert isinstance(elems, list)


def test_mcp_jsonrpc_and_http_security() -> None:
    s = Settings()
    s.ensure_defaults()
    init_resp = handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "initialize"}, s)
    assert init_resp["result"]["serverInfo"]["name"] == "deskglide"

    list_resp = handle_jsonrpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, s)
    tool_names = {t["name"] for t in list_resp["result"]["tools"]}
    assert {"screenshot", "click", "type_text", "ui_elements", "annotate"}.issubset(tool_names)

    # HTTP server auth & Origin rejection
    srv = McpHttpServer(port=0, token="secret-tok", get_settings=lambda: s)
    srv.start()
    port = srv._server.server_address[1]
    url = f"http://127.0.0.1:{port}/mcp"
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode("utf-8")
    try:
        # 1. Missing token -> 401
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
        try:
            urllib.request.urlopen(req, timeout=3)
            assert False, "Expected 401"
        except urllib.error.HTTPError as e:
            assert e.code == 401

        # 2. Browser Origin header -> 403
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json", "Authorization": "Bearer secret-tok", "Origin": "https://evil.example"},
            method="POST",
        )
        try:
            urllib.request.urlopen(req, timeout=3)
            assert False, "Expected 403"
        except urllib.error.HTTPError as e:
            assert e.code == 403

        # 3. Valid Bearer token without Origin -> 200
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json", "Authorization": "Bearer secret-tok"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            assert resp.status == 200 and len(data["result"]["tools"]) >= 10
    finally:
        srv.stop()


def test_stale_model_auto_migration() -> None:
    s = Settings(provider="gemini", model="gemini-1.5-flash", live_model="gemini-2.5-flash-native-audio-preview-12-2025")
    s.ensure_defaults()
    assert s.model == "gemini-flash-lite-latest"
    assert s.live_model == "gemini-3.1-flash-live-preview"
    # Explicitly selecting gemini-2.5-flash must be preserved
    s2 = Settings(provider="gemini", model="gemini-2.5-flash")
    s2.ensure_defaults()
    assert s2.model == "gemini-2.5-flash"


def test_mcp_guardrails_all_mutating_tools(monkeypatch) -> None:
    from deskglide import mcp_server as ms
    from deskglide.win32_core import WindowInfo

    s = Settings()
    s.ensure_defaults()
    # Dangerous open_app targets must be blocked even in MCP mode
    for bad in ["javascript:alert(1)", "file:///etc/passwd", "cmd /c format c:"]:
        res = ms.dispatch_tool("open_app", {"target": bad}, s)
        assert res.get("isError") is True, f"MCP open_app allowed {bad}"

    # Elevated foreground window must block press_key, hotkey, scroll, and drag
    elev_win = WindowInfo(hwnd=1, title="Admin CMD", pid=99, process_name="cmd.exe", rect=(0, 0, 500, 500), elevated=True)
    monkeypatch.setattr(ms, "get_foreground_window_info", lambda: elev_win)
    assert ms.dispatch_tool("press_key", {"key": "enter"}, s).get("isError") is True
    assert ms.dispatch_tool("hotkey", {"keys": "ctrl+c"}, s).get("isError") is True
    assert ms.dispatch_tool("scroll", {"x": 100, "y": 100}, s).get("isError") is True
    assert ms.dispatch_tool("drag", {"x1": 10, "y1": 10, "x2": 50, "y2": 50}, s).get("isError") is True


def test_agent_enforces_preview_and_teach_modes(monkeypatch, tmp_path) -> None:
    import time
    from deskglide import agent as ag_mod
    from deskglide import config as cfg

    monkeypatch.setattr(cfg, "DATA_DIR", tmp_path)
    monkeypatch.setattr(cfg, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(cfg, "MEMORY_FILE", tmp_path / "memory.json")
    monkeypatch.setattr(ag_mod, "speak_async", lambda *_a, **_k: None)
    monkeypatch.setattr(ag_mod.time, "sleep", lambda _s: None)
    clicked = []
    monkeypatch.setattr(ag_mod, "click_at", lambda *_a, **_k: clicked.append(1))
    fake_ctx = {
        "foreground": {"hwnd": 1, "title": "Notepad", "process_name": "notepad.exe", "elevated": False},
        "foreground_blocked": False,
        "windows": [],
        "elements": [{"id": 1, "type": "Button", "name": "Save", "rect": [10, 10, 80, 40], "center": [45, 25]}],
        "screenshot": {"b64_jpeg": "AA==", "width": 800, "height": 600, "screen_left": 0, "screen_top": 0, "scale": 1.0},
    }
    monkeypatch.setattr(ag_mod, "get_screen_context", lambda **_k: fake_ctx)
    monkeypatch.setattr(ag_mod, "read_ui_elements", lambda *_a, **_k: fake_ctx["elements"])
    calls = []
    def fake_llm(*_a, **_k):
        calls.append(1)
        if len(calls) == 1:
            return {"action": "click", "element_id": 1, "element_name": "Save", "reason": "Save file"}
        return {"action": "done", "message": "done"}
    monkeypatch.setattr(ag_mod, "call_vision_model", fake_llm)

    s = cfg.Settings(mode="preview", tts_enabled=False, show_overlay=False, confirm_risky=False)
    a = ag_mod.DesktopAgent(get_settings=lambda: s, on_event=lambda _e: None, overlay=None)
    a.start_task("save file")
    t0 = time.monotonic()
    while a.running and time.monotonic() - t0 < 2.0:
        time.sleep(0.02)
    assert clicked == [], "Preview mode executed a physical click!"


def test_multimonitor_selection(monkeypatch) -> None:
    from deskglide import screen as scr
    from deskglide.win32_core import WindowInfo

    mons = [
        {"left": 0, "top": 0, "width": 3840, "height": 1080},
        {"left": 0, "top": 0, "width": 1920, "height": 1080},
        {"left": 1920, "top": 0, "width": 1920, "height": 1080},
    ]
    win_on_mon2 = WindowInfo(hwnd=1, title="Code", pid=1, process_name="code.exe", rect=(2100, 100, 3200, 900), elevated=False)
    monkeypatch.setattr(scr, "get_foreground_window_info", lambda: win_on_mon2)
    assert scr._select_monitor_index(mons, None) == 2
    assert scr._select_monitor_index(mons, 1) == 1


def test_provider_retry_and_fallback_mocked(monkeypatch) -> None:
    import httpx
    import deskglide.providers as prov

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        # First model returns 404 (deprecated/unavailable) -> triggers fallback to next model
        if "gemini-flash-lite-latest" in request.url.path:
            return httpx.Response(404, text="model not found")
        # Second model returns 429 once (with tiny Retry-After), then succeeds on retry!
        if len(calls) == 2:
            return httpx.Response(429, headers={"Retry-After": "0.1"}, text="rate limited")
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": '{"action":"done","message":"fast!"}'}]}}]},
        )

    mock_client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(prov, "_custom_client_override", mock_client)
    monkeypatch.setattr(prov, "get_api_key", lambda _p: "fake-key")
    retries: list[str] = []
    s = Settings(provider="gemini", model="gemini-flash-lite-latest")
    res = prov.call_vision_model(s, prompt_text="test", on_retry=retries.append)
    assert res == {"action": "done", "message": "fast!"}
    assert len(calls) == 3
    assert any("Switching" in r for r in retries)
    assert any("Rate limited" in r for r in retries)


def test_focus_window_includes_minimized(monkeypatch) -> None:
    from deskglide import win32_core as wc

    seen: list[bool] = []
    def fake_list(*, include_minimized: bool = False):
        seen.append(include_minimized)
        return []

    monkeypatch.setattr(wc, "list_visible_windows", fake_list)
    assert wc.focus_window("Notepad") is None
    assert seen == [True]


def test_voice_stt_fallback_for_non_stt_provider(monkeypatch) -> None:
    import httpx
    import pytest
    from deskglide import voice

    # Anthropic does not support audio STT -> falls back to Gemini key when available
    monkeypatch.setattr(voice, "get_api_key", lambda p: "gem-key" if p == "gemini" else ("ant-key" if p == "anthropic" else ""))
    seen_urls: list[str] = []

    class _FakeClient:
        def post(self, url, **_kw):
            seen_urls.append(url)
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "open notepad"}]}}]})

    monkeypatch.setattr(voice, "get_http_client", lambda **_k: _FakeClient())
    s = Settings(provider="anthropic", model="claude-sonnet-4-20250514", stt_mode="provider")
    assert voice.transcribe_wav(b"RIFF....WAVEfmt ", s) == "open notepad"
    assert seen_urls and "generativelanguage.googleapis.com" in seen_urls[0]

    # When no STT-capable provider has a key, raise a clear actionable error
    monkeypatch.setattr(voice, "get_api_key", lambda p: "ant-key" if p == "anthropic" else "")
    with pytest.raises(RuntimeError, match="does not support voice transcription"):
        voice.transcribe_wav(b"RIFF....WAVEfmt ", s)


def test_mcp_privacy_ui_elements_and_password_type(monkeypatch) -> None:
    from deskglide import mcp_server as ms
    from deskglide.win32_core import WindowInfo

    s = Settings(blocked_apps=["bitwarden"], shared_app="")
    s.ensure_defaults()
    bw = WindowInfo(hwnd=10, title="Bitwarden Vault", pid=1, process_name="bitwarden.exe", rect=(0, 0, 500, 500), elevated=False)
    monkeypatch.setattr(ms, "get_foreground_window_info", lambda: bw)
    assert ms.dispatch_tool("ui_elements", {}, s).get("isError") is True

    # Single-app privacy blocks ui_elements on non-shared windows
    np_win = WindowInfo(hwnd=11, title="Chrome", pid=2, process_name="chrome.exe", rect=(0, 0, 500, 500), elevated=False)
    monkeypatch.setattr(ms, "get_foreground_window_info", lambda: np_win)
    s_shared = Settings(shared_app="notepad", blocked_apps=[])
    assert ms.dispatch_tool("ui_elements", {}, s_shared).get("isError") is True

    # MCP type_text blocks typing when focused control is a password field
    monkeypatch.setattr(ms, "get_focused_element_info", lambda: {"type": "Edit", "name": "Password", "is_password": True})
    typed = []
    monkeypatch.setattr(ms, "type_text", lambda *_a, **_k: typed.append(1))
    assert ms.dispatch_tool("type_text", {"text": "hunter2"}, s).get("isError") is True
    assert typed == []


def test_preview_skips_confirm_and_safe_execute_action(monkeypatch, tmp_path) -> None:
    import time
    from deskglide import agent as ag_mod
    from deskglide import config as cfg

    monkeypatch.setattr(cfg, "DATA_DIR", tmp_path)
    monkeypatch.setattr(cfg, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(cfg, "MEMORY_FILE", tmp_path / "memory.json")
    monkeypatch.setattr(ag_mod, "speak_async", lambda *_a, **_k: None)
    monkeypatch.setattr(ag_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(ag_mod, "click_at", lambda *_a, **_k: None)
    monkeypatch.setattr(ag_mod, "scroll_at", lambda *_a, **_k: None)
    monkeypatch.setattr(ag_mod, "drag_between", lambda *_a, **_k: None)

    fake_ctx = {
        "foreground": {"hwnd": 1, "title": "Notepad", "process_name": "notepad.exe", "elevated": False},
        "foreground_blocked": False,
        "windows": [],
        "elements": [],
        "screenshot": {"b64_jpeg": "AA==", "width": 800, "height": 600, "screen_left": 0, "screen_top": 0, "scale": 1.0},
    }
    monkeypatch.setattr(ag_mod, "get_screen_context", lambda **_k: fake_ctx)
    calls = []
    def fake_llm(*_a, **_k):
        calls.append(1)
        if len(calls) == 1:
            return {"action": "click", "x": 100, "y": 100, "reason": "Delete everything"}
        return {"action": "done", "message": "previewed"}
    monkeypatch.setattr(ag_mod, "call_vision_model", fake_llm)

    events = []
    s = cfg.Settings(mode="preview", tts_enabled=False, show_overlay=False, confirm_risky=True)
    a = ag_mod.DesktopAgent(get_settings=lambda: s, on_event=events.append, overlay=None)
    a.start_task("delete everything")
    t0 = time.monotonic()
    while a.running and time.monotonic() - t0 < 2.0:
        time.sleep(0.02)
    assert not any(e.get("type") == "confirm" for e in events)

    # Malformed numeric args in scroll/drag/annotate/wait must not raise
    shot = fake_ctx["screenshot"]
    assert "Scrolled" in a._execute_action("scroll", {"x": None, "y": "bad", "dy": "nope", "dx": None}, None, shot, s)
    assert "Dragged" in a._execute_action("drag", {"x1": "a", "y1": None, "x2": "b", "y2": None}, None, shot, s)
    assert "Highlighted" in a._execute_action("annotate", {"x": None, "y": "x", "w": "bad", "h": None, "label": "hi"}, None, shot, s)
    assert "Waited" in a._execute_action("wait", {"seconds": "1s"}, None, shot, s)


def test_bridge_test_connection_uses_unsaved_custom_url(monkeypatch) -> None:
    from types import SimpleNamespace
    from deskglide import app as app_mod

    captured = {}
    def fake_test(s):
        captured["url"] = s.custom_base_url
        captured["provider"] = s.provider
        captured["model"] = s.model
        return {"ok": True, "latency_ms": 10}

    monkeypatch.setattr(app_mod, "test_provider_connection", fake_test)
    bridge = app_mod.DeskGlideBridge(SimpleNamespace(settings=Settings()))
    res = bridge.test_connection("custom", "local-vlm", "http://127.0.0.1:9999/v1")
    assert res["ok"] is True
    assert captured == {"url": "http://127.0.0.1:9999/v1", "provider": "custom", "model": "local-vlm"}


def test_sarvam_preset_definition() -> None:
    sarvam = PROVIDER_PRESETS["sarvam"]
    assert sarvam["base_url"] == "https://api.sarvam.ai/v2"
    assert sarvam["default_model"] == "gemma4"
    assert sarvam["env_var"] == "SARVAM_API_KEY"
    assert sarvam["supports_audio_stt"] is True
    assert "gemma4" in sarvam["models"] and "glm5.3-flash" in sarvam["models"]


def test_sarvam_vision_reasoning_and_fallback_mocked(monkeypatch) -> None:
    import httpx
    import deskglide.providers as prov

    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen.append({"headers": dict(request.headers), "body": body, "url": str(request.url)})
        if body["model"] == "gemma4" and len(seen) == 1:
            return httpx.Response(429, headers={"Retry-After": "0.05"}, text="rate limited")
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"action":"done","message":"namaste"}'}}]},
        )

    mock_client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(prov, "_custom_client_override", mock_client)
    monkeypatch.setattr(prov, "get_api_key", lambda _p: "sk-sarvam-test")

    # 1. gemma4 attaches image without detail, sends api-subscription-key, and retries on 429
    s_gemma = Settings(provider="sarvam", model="gemma4")
    res = prov.call_vision_model(s_gemma, prompt_text="click save", b64_jpeg="AA==")
    assert res == {"action": "done", "message": "namaste"}
    first = seen[0]
    assert first["url"] == "https://api.sarvam.ai/v2/chat/completions"
    assert first["headers"]["api-subscription-key"] == "sk-sarvam-test"
    assert first["headers"]["authorization"] == "Bearer sk-sarvam-test"
    assert first["body"]["response_format"] == {"type": "json_object"}
    assert "reasoning_effort" not in first["body"]
    img_part = first["body"]["messages"][1]["content"][1]
    assert img_part == {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AA=="}}

    # 2. qwen38-27b disables reasoning for fast JSON actions
    seen.clear()
    prov.call_vision_model(Settings(provider="sarvam", model="qwen38-27b"), prompt_text="click", b64_jpeg="AA==")
    assert seen[0]["body"]["reasoning_effort"] == "none"

    # 3. glm5.3-flash lowers reasoning effort and raises max_tokens
    seen.clear()
    prov.call_vision_model(Settings(provider="sarvam", model="glm5.3-flash"), prompt_text="click", b64_jpeg="AA==")
    assert seen[0]["body"]["reasoning_effort"] == "low"
    assert seen[0]["body"]["max_tokens"] == 1500

    # 4. sarvam-105b is text-only: omits image_url cleanly
    seen.clear()
    prov.call_vision_model(Settings(provider="sarvam", model="sarvam-105b"), prompt_text="plan", b64_jpeg="AA==")
    assert len(seen[0]["body"]["messages"][1]["content"]) == 1
    assert seen[0]["body"]["reasoning_effort"] == "none"


    assert _extract_json('{"action":"annotate","x":1}\n{"action":"done","message":"ok"}') == {
        "action": "annotate",
        "x": 1,
    }


def test_sarvam_stt_and_tts_mocked(monkeypatch) -> None:
    import base64
    import sys
    from types import SimpleNamespace
    import httpx
    from deskglide import voice

    monkeypatch.setattr(voice, "get_api_key", lambda p: "sk-sarvam-test" if p == "sarvam" else "")
    calls: list[dict] = []

    class _FakeClient:
        def post(self, url, **kw):
            calls.append({"url": url, **kw})
            if "speech-to-text" in url:
                return httpx.Response(200, json={"transcript": "Notepad kholo"})
            wav_b64 = base64.b64encode(b"RIFF....WAVEfmt ").decode("ascii")
            return httpx.Response(200, json={"audios": [wav_b64]})

    monkeypatch.setattr(voice, "get_http_client", lambda **_k: _FakeClient())

    # STT in hinglish mode uses saaras:v4 + codemix
    txt = voice.transcribe_wav(b"RIFF....WAVEfmt ", Settings(provider="sarvam", language="hinglish"))
    assert txt == "Notepad kholo"
    assert calls[0]["url"] == "https://api.sarvam.ai/speech-to-text"
    assert calls[0]["headers"]["api-subscription-key"] == "sk-sarvam-test"
    assert calls[0]["data"] == {"model": "saaras:v4", "mode": "codemix", "language_code": "unknown"}

    # TTS detects Devanagari -> hi-IN and plays via winsound
    played: list[tuple[bytes, int]] = []
    monkeypatch.setitem(
        sys.modules,
        "winsound",
        SimpleNamespace(SND_MEMORY=4, PlaySound=lambda data, flags: played.append((data, flags))),
    )
    ok = voice._speak_sarvam_tts("नमस्ते", Settings(provider="sarvam", language="auto"))
    assert ok is True
    assert calls[1]["url"] == "https://api.sarvam.ai/text-to-speech"
    assert calls[1]["json"]["model"] == "bulbul:v4-flash"
    assert calls[1]["json"]["language_code"] == "hi-IN"
    assert played and played[0][0] == b"RIFF....WAVEfmt "


def test_clean_api_key_and_gemini_thinking_fallback(monkeypatch) -> None:
    import httpx
    import deskglide.providers as prov
    from deskglide.config import _clean_api_key

    assert _clean_api_key('  "AIzaTest123"  ') == "AIzaTest123"
    assert _clean_api_key("Bearer sk-abc-123") == "sk-abc-123"
    assert _clean_api_key("`AQ.KeyValue`") == "AQ.KeyValue"

    assert prov._gemini_thinking_config("gemini-flash-lite-latest") == {"thinkingLevel": "minimal"}
    assert prov._gemini_thinking_config("gemini-flash-latest") == {"thinkingLevel": "low"}
    assert prov._gemini_thinking_config("gemini-2.5-flash") == {"thinkingBudget": 0}

    seen_cfgs: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        gc = json.loads(req.content.decode("utf-8"))["generationConfig"]
        seen_cfgs.append(gc)
        if gc.get("thinkingConfig", {}).get("thinkingLevel") == "minimal":
            return httpx.Response(400, text="Thinking level MINIMAL is not supported for this model.")
        if "thinkingConfig" in gc:
            return httpx.Response(400, json={"error": {"code": 400, "message": "Request contains an invalid argument.", "status": "INVALID_ARGUMENT"}})
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": '{"action":"done","message":"ok"}'}]}}]})

    monkeypatch.setattr(prov, "_custom_client_override", httpx.Client(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(prov, "get_api_key", lambda _p: "fake-key")
    res = prov.call_vision_model(Settings(provider="gemini", model="gemini-3.5-flash-lite"), prompt_text="hi")
    assert res == {"action": "done", "message": "ok"}
    assert [c.get("thinkingConfig") for c in seen_cfgs] == [
        {"thinkingLevel": "minimal"},
        {"thinkingLevel": "low"},
        None,
    ]
    assert seen_cfgs[-1]["maxOutputTokens"] == 1024


def test_settings_clamping_and_app_shutdown_idempotent(monkeypatch) -> None:
    from types import SimpleNamespace
    from deskglide import app as app_mod

    s = Settings(max_steps=-5, screenshot_max_width=50, screenshot_quality=200, mcp_http_port=99999)
    s.ensure_defaults()
    assert s.max_steps == 1
    assert s.screenshot_max_width == 320
    assert s.screenshot_quality == 95
    assert s.mcp_http_port == 47821

    # DeskGlideApp.emit escapes U+2028/U+2029 cleanly via ensure_ascii=True, and shutdown() is idempotent
    js_calls: list[str] = []
    stop_calls: list[str] = []
    fake_app = SimpleNamespace(
        _shutdown_lock=app_mod.threading.Lock(),
        _shutting_down=False,
        window=SimpleNamespace(evaluate_js=lambda code: js_calls.append(code)),
        agent=SimpleNamespace(stop=lambda r: stop_calls.append(f"agent:{r}")),
        live=SimpleNamespace(stop=lambda: stop_calls.append("live")),
        wake=SimpleNamespace(stop=lambda: stop_calls.append("wake")),
        hooks=SimpleNamespace(stop=lambda: stop_calls.append("hooks")),
        overlay=SimpleNamespace(stop=lambda: stop_calls.append("overlay")),
        tray=SimpleNamespace(stop=lambda: stop_calls.append("tray")),
        mcp_http=SimpleNamespace(stop=lambda: stop_calls.append("mcp")),
    )
    app_mod.DeskGlideApp.emit(fake_app, {"type": "status", "message": "line\u2028sep"})
    assert "\\u2028" in js_calls[0]

    monkeypatch.setattr(app_mod, "close_http_client", lambda: stop_calls.append("http"))
    app_mod.DeskGlideApp.shutdown(fake_app)
    app_mod.DeskGlideApp.shutdown(fake_app)
    assert stop_calls == ["agent:Shutting down", "live", "wake", "hooks", "overlay", "tray", "mcp", "http"]


def test_providers_cancelable_retry_and_none_scale() -> None:
    import threading
    import httpx
    import pytest
    import deskglide.providers as prov

    prompt = prov.build_user_prompt(
        goal="test",
        mode="act",
        language="auto",
        context={"screenshot": {"width": 100, "height": 100, "scale": None}},
        history=[],
        memory=[],
        steering=[],
    )
    assert "scale 1.000" in prompt

    stop = threading.Event()
    stop.set()
    client = httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(200)))
    with pytest.raises(RuntimeError, match="Cancelled"):
        prov._post_with_retry(client, "https://example.invalid", headers={}, json_payload={}, timeout=5.0, stop_event=stop)


def test_capture_screen_redacts_toolwindows(monkeypatch) -> None:
    import base64
    import io
    from PIL import Image
    from deskglide import screen as scr
    from deskglide.win32_core import WindowInfo

    class _FakeRaw:
        size = (200, 150)
        bgra = bytes([255, 255, 255, 255] * (200 * 150))

    class _FakeSct:
        monitors = [{"left": 0, "top": 0, "width": 200, "height": 150}, {"left": 0, "top": 0, "width": 200, "height": 150}]

        def grab(self, _mon):
            return _FakeRaw()

    seen_flags: list[bool] = []
    monkeypatch.setattr(scr, "_get_mss", lambda: _FakeSct())
    monkeypatch.setattr(
        scr,
        "list_visible_windows",
        lambda **kw: seen_flags.append(bool(kw.get("include_toolwindows"))) or [
            WindowInfo(hwnd=1, title="Bitwarden Quick", pid=1, process_name="Bitwarden.exe", rect=(20, 20, 120, 100), elevated=False)
        ],
    )
    shot = scr.capture_screen(blocked_apps=["bitwarden"], max_width=200, quality=95)
    assert seen_flags == [True]
    assert shot["redacted_windows"] == 1
    img = Image.open(io.BytesIO(base64.b64decode(shot["b64_jpeg"])))
    assert img.getpixel((60, 60))[0] < 40



