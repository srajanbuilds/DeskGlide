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
- Type text into the currently focused field:
  {"action":"type","text":"hello world","replace":true,"press_enter":false,"reason":"Type search query"}
  (ALWAYS set replace:true when replacing existing text in a search box or address bar. Never invent placeholder words like "query".)
- Press a single key:
  {"action":"press_key","key":"enter","reason":"Submit"}
- Press a hotkey combination:
  {"action":"hotkey","keys":"ctrl+s","reason":"Save file"}
- Scroll at screenshot coordinates:
  {"action":"scroll","x":640,"y":400,"dy":-4,"reason":"Scroll down"}
- Drag between screenshot coordinates:
  {"action":"drag","x1":200,"y1":200,"x2":500,"y2":200,"reason":"Drag slider"}
- Open an app, URL, or ms-settings: URI:
  {"action":"open_app","target":"notepad","reason":"Open Notepad"}
- Focus an open window by title/process substring:
  {"action":"focus_window","query":"Notepad","reason":"Bring Notepad to front"}
- Draw a visual annotation / highlight on screen (great for Teach/Preview mode):
  {"action":"annotate","shape":"box","x":400,"y":200,"w":180,"h":48,"label":"Click here","reason":"Highlight target"}
- Save a durable user preference to memory (only if user explicitly told you a preference):
  {"action":"remember","fact":"User prefers Chrome for browsing","reason":"Save preference"}
- Wait briefly for an app/page to load:
  {"action":"wait","seconds":1.0,"reason":"Wait for app to finish loading"}
- Task completed:
  {"action":"done","message":"Clear summary in the user's language (English, Hindi, or Hinglish)","reason":"Goal achieved"}
- Cannot proceed / need user input:
  {"action":"ask_user","message":"Question or explanation in the user's language","reason":"Need user help"}

Rules:
- Match the user's language (English, Hindi, or Hinglish) in `message` and `reason`.
- NEVER type passwords, OTPs, or payment card numbers.
- NEVER solve CAPTCHAs — use `ask_user` instead.
- Prefer `element_id` over raw coordinates whenever possible.
- Never repeat an identical action that just failed or had no effect; try another approach.
- Keep `reason` short and concrete (under 10 words).
"""

# Sarvam V2 model capability sets for vision & reasoning token control
_SARVAM_TEXT_ONLY_MODELS = {"sarvam-105b", "sarvam-105b-conversations", "glm5.3", "deepseekv4-pro"}
_SARVAM_DISABLE_REASONING_MODELS = {"qwen38-27b", "deepseekv4.1-flash-1214", "deepseekv4.1-flash-1017", "sarvam-105b"}
_SARVAM_ALWAYS_REASONING_MODELS = {"glm5.3", "glm5.3-flash", "kimi-k3.1-pro"}


# Shared keep-alive HTTP client avoids a fresh TLS handshake on every single step (~150-400ms saved/step)
_client_lock = threading.Lock()
_shared_client: httpx.Client | None = None
_custom_client_override: httpx.Client | None = None  # For tests using MockTransport


def get_http_client(timeout: float = 45.0) -> httpx.Client:
    if _custom_client_override is not None:
        return _custom_client_override
    global _shared_client
    with _client_lock:
        if _shared_client is None or _shared_client.is_closed:
            _shared_client = httpx.Client(
                timeout=httpx.Timeout(timeout, connect=10.0),
                limits=httpx.Limits(max_keepalive_connections=8, max_connections=16, keepalive_expiry=120.0),
            )
        return _shared_client


def close_http_client() -> None:
    global _shared_client
    with _client_lock:
        if _shared_client is not None:
            try:
                _shared_client.close()
            except Exception:
                pass
            _shared_client = None


def _extract_json(text: str) -> dict[str, Any]:
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"\s*```[\s\S]*$", "", raw).strip()
    elif "```" in raw:
        m = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", raw, flags=re.IGNORECASE)
        if m:
            raw = m.group(1).strip()
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            return obj
        # Reject top-level JSON arrays / scalars cleanly instead of grabbing an inner object
        return {"action": "ask_user", "message": "Model returned unexpected non-object JSON.", "reason": "Parse fallback"}
    except Exception:
        pass
    start = raw.find("{")
    if start != -1:
        try:
            obj, _ = json.JSONDecoder().raw_decode(raw[start:])
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return {"action": "ask_user", "message": raw[:300] or "Model did not return a valid action.", "reason": "Parse fallback"}


def _safe_json(resp: httpx.Response, provider_label: str) -> dict[str, Any]:
    try:
        data = resp.json()
    except Exception as exc:
        snippet = (resp.text or "")[:160].replace("\n", " ")
        raise RuntimeError(f"{provider_label} returned non-JSON response ({resp.status_code}): {snippet}") from exc
    if not isinstance(data, dict):
        raise RuntimeError(f"{provider_label} returned unexpected JSON type: {type(data).__name__}")
    return data


def build_user_prompt(
    *,
    goal: str,
    mode: str,
    language: str,
    context: dict[str, Any],
    history: list[dict[str, Any]],
    memory: list[str],
    steering: list[str],
) -> str:
    shot = context.get("screenshot") or {}
    fg = context.get("foreground") or {}
    elements = context.get("elements") or []
    windows = context.get("windows") or []

    compact_elems = []
    for e in elements[:60]:
        entry = f"[{e['id']}] {e['type']}"
        if e.get("name"):
            entry += f' "{e["name"]}"'
        if e.get("is_password"):
            entry += " (PASSWORD-BLOCKED)"
        entry += f" @({e['center'][0]},{e['center'][1]})"
        compact_elems.append(entry)

    win_lines = [f"- {w['title']} ({w['process_name']}){' [ADMIN]' if w.get('elevated') else ''}" for w in windows[:12]]
    hist_lines = [f"{i+1}. {h.get('summary','')}" for i, h in enumerate(history[-6:])]

    mode_note = {
        "act": "Execute the next concrete action to achieve the goal.",
        "preview": "PREVIEW MODE: Do NOT click/type destructive steps; use `annotate` to point out what to click, then `done`.",
        "teach": "TEACH MODE: Use `annotate` with clear `label` explaining each step to the user.",
    }.get(mode, "Execute the next concrete action.")

    lang_note = (
        "Reply in the same language the user used (English, Hindi, or Hinglish)."
        if language == "auto"
        else f"Reply in language code '{language}'."
    )

    parts = [
        f"GOAL: {goal}",
        f"MODE: {mode_note}",
        f"LANGUAGE: {lang_note}",
    ]
    if steering:
        parts.append("USER STEERING UPDATES (prioritize newest):\n" + "\n".join(f"- {s}" for s in steering))
    if memory:
        parts.append("USER MEMORY:\n" + "\n".join(f"- {m}" for m in memory[-10:]))
    parts.append(
        f"SCREENSHOT SIZE: {shot.get('width', '?')}x{shot.get('height', '?')} "
        f"(origin {shot.get('screen_left', 0)},{shot.get('screen_top', 0)}, "
        f"scale {float(shot.get('scale') or 1.0):.3f})"
    )
    parts.append(
        f"FOREGROUND: {fg.get('title', 'None')} ({fg.get('process_name', '')})"
        + (" [ADMIN/ELEVATED]" if fg.get("elevated") else "")
        + (" [BLOCKED-BY-PRIVACY]" if context.get("foreground_blocked") else "")
    )
    if win_lines:
        parts.append("WINDOWS:\n" + "\n".join(win_lines))
    if compact_elems:
        parts.append("UI ELEMENTS (screen coords):\n" + "\n".join(compact_elems))
    else:
        parts.append("UI ELEMENTS: (none exposed — use screenshot coordinates)")
    if hist_lines:
        parts.append("RECENT STEPS:\n" + "\n".join(hist_lines))
    parts.append("Return ONE JSON action object now.")
    return "\n\n".join(parts)


def get_effective_endpoint(settings: Settings) -> tuple[str, str, str]:
    preset = PROVIDER_PRESETS.get(settings.provider, PROVIDER_PRESETS["gemini"])
    kind = preset["kind"]
    base_url = (settings.custom_base_url.strip() or preset["base_url"]).rstrip("/")
    model = settings.model.strip() or preset["default_model"]
    return kind, base_url, model


def _model_candidates(settings: Settings) -> list[str]:
    """Build ordered fallback list starting with the user's selected model."""
    preset = PROVIDER_PRESETS.get(settings.provider, {})
    primary = settings.model.strip() or preset.get("default_model", "")
    candidates = [primary] if primary else []
    for m in preset.get("models", []):
        if m and m not in candidates:
            candidates.append(m)
    return candidates


def _sleep_cancelable(wait_s: float, stop_event: threading.Event | None) -> bool:
    """Sleep up to wait_s, returning False immediately if stop_event is set."""
    if stop_event is None:
        time.sleep(wait_s)
        return True
    return not stop_event.wait(timeout=wait_s)


def _post_with_retry(
    client: httpx.Client,
    url: str,
    *,
    headers: dict[str, str],
    json_payload: dict[str, Any],
    timeout: float,
    max_retries: int = 3,
    on_retry: Callable[[str], None] | None = None,
    stop_event: threading.Event | None = None,
) -> httpx.Response:
    """POST with automatic exponential backoff + Retry-After support on 429/5xx/timeouts."""
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        if stop_event is not None and stop_event.is_set():
            raise RuntimeError("Cancelled")
        try:
            resp = client.post(url, headers=headers, json=json_payload, timeout=timeout)
            if resp.status_code in {429, 500, 502, 503, 504} and attempt < max_retries:
                retry_after = resp.headers.get("retry-after", "")
                try:
                    wait_s = min(20.0, max(0.8, float(retry_after)))
                except Exception:
                    wait_s = min(12.0, 1.5 * (2 ** attempt))
                if on_retry:
                    reason = "Rate limited (429)" if resp.status_code == 429 else f"Server busy ({resp.status_code})"
                    on_retry(f"{reason} — retrying in {wait_s:.1f}s...")
                if not _sleep_cancelable(wait_s, stop_event):
                    raise RuntimeError("Cancelled")
                continue
            return resp
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_exc = exc
            if attempt < max_retries:
                wait_s = min(8.0, 1.0 * (2 ** attempt))
                if on_retry:
                    on_retry(f"Network hiccup — retrying in {wait_s:.1f}s...")
                if not _sleep_cancelable(wait_s, stop_event):
                    raise RuntimeError("Cancelled") from exc
                continue
            raise
    if last_exc:
        raise last_exc
    raise RuntimeError("Request failed after retries.")


def _gemini_thinking_config(model: str) -> dict[str, Any] | None:
    """Choose a compatible low-latency thinkingConfig for the target Gemini model."""
    m = model.lower()
    if "2.5" in m:
        return {"thinkingBudget": 0}
    if "flash-latest" in m and "lite" not in m:
        return {"thinkingLevel": "low"}
    if "3." in m or "3-" in m or "latest" in m:
        return {"thinkingLevel": "minimal"}
    return None


def _call_gemini(
    client: httpx.Client,
    base_url: str,
    model: str,
    api_key: str,
    prompt_text: str,
    b64_jpeg: str | None,
    timeout: float,
    on_retry: Callable[[str], None] | None,
    stop_event: threading.Event | None = None,
) -> tuple[int, str, str]:
    url = f"{base_url}/models/{model}:generateContent"
    parts: list[dict[str, Any]] = [{"text": prompt_text}]
    if b64_jpeg:
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": b64_jpeg}})
    thinking_cfg = _gemini_thinking_config(model)
    gen_cfg: dict[str, Any] = {
        "temperature": 0.1,
        "maxOutputTokens": 400 if thinking_cfg in (None, {"thinkingBudget": 0}, {"thinkingLevel": "minimal"}) else 1024,
        "responseMimeType": "application/json",
    }
    if thinking_cfg is not None:
        gen_cfg["thinkingConfig"] = thinking_cfg
    payload: dict[str, Any] = {
        "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": gen_cfg,
    }
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    resp = _post_with_retry(
        client, url, headers=headers, json_payload=payload, timeout=timeout, on_retry=on_retry, stop_event=stop_event
    )
    # Downgrade or strip thinkingConfig if this model rejects the requested thinking setting
    if resp.status_code == 400 and "thinkingConfig" in gen_cfg:
        err_l = resp.text.lower()
        if "minimal" in err_l and gen_cfg["thinkingConfig"].get("thinkingLevel") == "minimal":
            gen_cfg["thinkingConfig"] = {"thinkingLevel": "low"}
            gen_cfg["maxOutputTokens"] = 1024
            resp = _post_with_retry(
                client, url, headers=headers, json_payload=payload, timeout=timeout, on_retry=on_retry, stop_event=stop_event
            )
            err_l = resp.text.lower()
        if resp.status_code == 400 and (
            "thinking" in err_l or "invalid argument" in err_l or "invalid_argument" in err_l
        ):
            gen_cfg.pop("thinkingConfig", None)
            gen_cfg["maxOutputTokens"] = 1024
            resp = _post_with_retry(
                client, url, headers=headers, json_payload=payload, timeout=timeout, on_retry=on_retry, stop_event=stop_event
            )
    if resp.status_code >= 400:
        return resp.status_code, "", resp.text[:300]
    data = _safe_json(resp, "Gemini")
    cands = data.get("candidates")
    text = ""
    if isinstance(cands, list) and cands and isinstance(cands[0], dict):
        parts_list = (cands[0].get("content") or {}).get("parts")
        if isinstance(parts_list, list) and parts_list and isinstance(parts_list[0], dict):
            text = str(parts_list[0].get("text") or "")
    return resp.status_code, text, ""


def call_vision_model(
    settings: Settings,
    *,
    prompt_text: str,
    b64_jpeg: str | None = None,
    timeout: float = 35.0,
    on_retry: Callable[[str], None] | None = None,
    stop_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Send prompt + optional screenshot with pooling, retry/backoff, and automatic model fallback."""
    kind, base_url, _primary = get_effective_endpoint(settings)
    api_key = get_api_key(settings.provider)
    preset = PROVIDER_PRESETS.get(settings.provider, {})
    if preset.get("needs_key", False) and not api_key:
        raise RuntimeError(
            f"No API key configured for {preset.get('label', settings.provider)}. "
            "Open Settings → AI Provider and paste a key (or switch to Ollama / Demo mode)."
        )

    client = get_http_client(timeout=timeout)
    models = _model_candidates(settings)
    last_err = ""

    for idx, model in enumerate(models):
        if kind == "gemini":
            status, text, err = _call_gemini(
                client, base_url, model, api_key, prompt_text, b64_jpeg, timeout, on_retry, stop_event=stop_event
            )
            if status < 400:
                return _extract_json(text)
            last_err = f"Gemini API error ({status}) on {model}: {err}"
            if status in {404, 429, 503} and idx + 1 < len(models):
                if on_retry:
                    on_retry(f"Switching from {model} to {models[idx + 1]}...")
                continue
            raise RuntimeError(last_err)

        if kind == "anthropic":
            url = f"{base_url}/messages"
            content: list[dict[str, Any]] = []
            if b64_jpeg:
                content.append(
                    {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64_jpeg}}
                )
            content.append({"type": "text", "text": prompt_text})
            payload = {
                "model": model,
                "max_tokens": 400,
                "temperature": 0.1,
                "system": SYSTEM_PROMPT,
                "messages": [{"role": "user", "content": content}],
            }
            headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01", "Content-Type": "application/json"}
            resp = _post_with_retry(
                client, url, headers=headers, json_payload=payload, timeout=timeout, on_retry=on_retry, stop_event=stop_event
            )
            if resp.status_code < 400:
                data = _safe_json(resp, "Anthropic")
                blocks = data.get("content") if isinstance(data.get("content"), list) else []
                return _extract_json("".join(str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"))
            last_err = f"Anthropic API error ({resp.status_code}) on {model}: {resp.text[:300]}"
            if resp.status_code in {404, 429, 503} and idx + 1 < len(models):
                if on_retry:
                    on_retry(f"Switching from {model} to {models[idx + 1]}...")
                continue
            raise RuntimeError(last_err)

        # OpenAI-compatible & Sarvam V2 (Sarvam, OpenAI, Grok, OpenRouter, Groq, Mistral, DeepSeek, Ollama, LM Studio, custom)
        url = f"{base_url}/chat/completions"
        is_sarvam = kind == "sarvam" or "api.sarvam.ai" in base_url.lower()
        model_lower = model.lower()
        attach_image = bool(b64_jpeg) and not (is_sarvam and model_lower in _SARVAM_TEXT_ONLY_MODELS)
        effective_prompt = prompt_text
        if b64_jpeg and is_sarvam and not attach_image:
            effective_prompt += "\n\nNOTE: Selected model is text-only; screenshot omitted. Rely on UI ELEMENTS and WINDOWS."

        user_content: list[dict[str, Any]] = [{"type": "text", "text": effective_prompt}]
        if attach_image:
            img_url_obj: dict[str, Any] = {"url": f"data:image/jpeg;base64,{b64_jpeg}"}
            if not is_sarvam:
                img_url_obj["detail"] = "low"
            user_content.append({"type": "image_url", "image_url": img_url_obj})

        max_tokens = 400
        payload: dict[str, Any] = {
            "model": model,
            "temperature": 0.1,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_content},
            ],
        }
        if is_sarvam:
            payload["response_format"] = {"type": "json_object"}
            if model_lower in _SARVAM_DISABLE_REASONING_MODELS:
                payload["reasoning_effort"] = "none"
            elif model_lower in _SARVAM_ALWAYS_REASONING_MODELS:
                payload["reasoning_effort"] = "low"
                payload["max_tokens"] = 1500

        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
            if is_sarvam:
                headers["api-subscription-key"] = api_key
        resp = _post_with_retry(
            client, url, headers=headers, json_payload=payload, timeout=timeout, on_retry=on_retry, stop_event=stop_event
        )
        if is_sarvam and resp.status_code == 400 and "response_format" in resp.text.lower():
            payload.pop("response_format", None)
            resp = _post_with_retry(
                client, url, headers=headers, json_payload=payload, timeout=timeout, on_retry=on_retry, stop_event=stop_event
            )
        if resp.status_code < 400:
            data = _safe_json(resp, base_url)
            choices = data.get("choices")
            text = ""
            if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                text = str(((choices[0].get("message") or {}).get("content")) or "")
            return _extract_json(text)
        last_err = f"API error ({resp.status_code}) on {model} from {base_url}: {resp.text[:300]}"
        if resp.status_code in {404, 429, 503} and idx + 1 < len(models):
            if on_retry:
                on_retry(f"Switching from {model} to {models[idx + 1]}...")
            continue
        raise RuntimeError(last_err)

    raise RuntimeError(last_err or "No models available.")


def test_provider_connection(settings: Settings) -> dict[str, Any]:
    """Quick live latency & auth test for the currently configured AI provider."""
    t0 = time.perf_counter()
    try:
        res = call_vision_model(
            settings,
            prompt_text='Respond with exactly: {"action":"done","message":"pong"}',
            b64_jpeg=None,
            timeout=15.0,
        )
        ms = int((time.perf_counter() - t0) * 1000)
        return {"ok": True, "latency_ms": ms, "model": settings.model, "reply": str(res.get("message", "ok"))}
    except Exception as exc:
        ms = int((time.perf_counter() - t0) * 1000)
        return {"ok": False, "latency_ms": ms, "error": str(exc)}
