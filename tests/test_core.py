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
    s = Settings(provider="gemini", model="gemini-2.5-flash", live_model="gemini-2.5-flash-native-audio-preview-12-2025")
    s.ensure_defaults()
    assert s.model == "gemini-flash-lite-latest"
    assert s.live_model == "gemini-3.1-flash-live-preview"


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

