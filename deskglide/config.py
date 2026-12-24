"""Settings, persistent memory, run history, and Windows Credential Manager storage."""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

KEYRING_SERVICE = "DeskGlide"
DATA_DIR = Path(os.environ.get("USERPROFILE", str(Path.home()))) / ".deskglide"
SETTINGS_FILE = DATA_DIR / "settings.json"
MEMORY_FILE = DATA_DIR / "memory.json"
RUNS_DIR = DATA_DIR / "runs"
MODELS_DIR = DATA_DIR / "models"

PROVIDER_PRESETS: dict[str, dict[str, Any]] = {
    "gemini": {
        "label": "Google Gemini (Free key available)",
        "kind": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "default_model": "gemini-flash-lite-latest",
        "models": ["gemini-flash-lite-latest", "gemini-3.5-flash-lite", "gemini-flash-latest", "gemini-3.5-flash"],
        "live_model": "gemini-3.1-flash-live-preview",
        "key_url": "https://aistudio.google.com/apikey",
        "env_var": "GEMINI_API_KEY",
        "supports_audio_stt": True,
        "supports_live": True,
        "needs_key": True,
    },
    "sarvam": {
        "label": "Sarvam AI (Gemma 4 / GLM / DeepSeek / Indic)",
        "kind": "sarvam",
        "base_url": "https://api.sarvam.ai/v2",
        "default_model": "gemma4",
        "models": ["gemma4", "qwen38-27b", "deepseekv4.1-flash-1214", "glm5.3-flash"],
        "key_url": "https://dashboard.sarvam.ai",
        "env_var": "SARVAM_API_KEY",
        "supports_audio_stt": True,
        "supports_live": False,
        "needs_key": True,
    },
    "openai": {
        "label": "OpenAI",
        "kind": "openai",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4.1-mini",
        "models": ["gpt-4.1-mini", "gpt-4.1", "gpt-4o-mini"],
        "stt_model": "gpt-4o-mini-transcribe",
        "key_url": "https://platform.openai.com/api-keys",
        "env_var": "OPENAI_API_KEY",
        "supports_audio_stt": True,
        "supports_live": False,
        "needs_key": True,
    },
    "anthropic": {
        "label": "Anthropic Claude",
        "kind": "anthropic",
        "base_url": "https://api.anthropic.com/v1",
        "default_model": "claude-sonnet-4-20250514",
        "models": ["claude-sonnet-4-20250514", "claude-3-5-haiku-latest"],
        "key_url": "https://console.anthropic.com/settings/keys",
        "env_var": "ANTHROPIC_API_KEY",
        "supports_audio_stt": False,
        "supports_live": False,
        "needs_key": True,
    },
    "grok": {
        "label": "xAI Grok",
        "kind": "openai",
        "base_url": "https://api.x.ai/v1",
        "default_model": "grok-2-vision-1212",
        "key_url": "https://console.x.ai",
        "env_var": "XAI_API_KEY",
        "supports_audio_stt": False,
        "supports_live": False,
        "needs_key": True,
    },
    "openrouter": {
        "label": "OpenRouter",
        "kind": "openai",
        "base_url": "https://openrouter.ai/api/v1",
        "default_model": "google/gemini-2.5-flash",
        "key_url": "https://openrouter.ai/keys",
        "env_var": "OPENROUTER_API_KEY",
        "supports_audio_stt": False,
        "supports_live": False,
        "needs_key": True,
    },
    "groq": {
        "label": "Groq",
        "kind": "openai",
        "base_url": "https://api.groq.com/openai/v1",
        "default_model": "meta-llama/llama-4-scout-17b-16e-instruct",
        "stt_model": "whisper-large-v3-turbo",
        "key_url": "https://console.groq.com/keys",
        "env_var": "GROQ_API_KEY",
        "supports_audio_stt": True,
        "supports_live": False,
        "needs_key": True,
    },
    "mistral": {
        "label": "Mistral",
        "kind": "openai",
        "base_url": "https://api.mistral.ai/v1",
        "default_model": "pixtral-12b-2409",
        "key_url": "https://console.mistral.ai/api-keys",
        "env_var": "MISTRAL_API_KEY",
        "supports_audio_stt": False,
        "supports_live": False,
        "needs_key": True,
    },
    "deepseek": {
        "label": "DeepSeek",
        "kind": "openai",
        "base_url": "https://api.deepseek.com/v1",
        "default_model": "deepseek-chat",
        "key_url": "https://platform.deepseek.com/api_keys",
        "env_var": "DEEPSEEK_API_KEY",
        "supports_audio_stt": False,
        "supports_live": False,
        "needs_key": True,
    },
    "ollama": {
        "label": "Ollama (Local, Free)",
        "kind": "openai",
        "base_url": "http://127.0.0.1:11434/v1",
        "default_model": "qwen2.5vl",
        "key_url": "https://ollama.com/download",
        "env_var": "",
        "supports_audio_stt": False,
        "supports_live": False,
        "needs_key": False,
    },
    "lmstudio": {
        "label": "LM Studio (Local, Free)",
        "kind": "openai",
        "base_url": "http://127.0.0.1:1234/v1",
        "default_model": "local-model",
        "key_url": "https://lmstudio.ai",
        "env_var": "",
        "supports_audio_stt": False,
        "supports_live": False,
        "needs_key": False,
    },
    "custom": {
        "label": "Custom OpenAI-Compatible API",
        "kind": "openai",
        "base_url": "http://127.0.0.1:8000/v1",
        "default_model": "default",
        "key_url": "",
        "env_var": "DESKGLIDE_API_KEY",
        "supports_audio_stt": False,
        "supports_live": False,
        "needs_key": False,
    },
}


@dataclass
class Settings:
    provider: str = "gemini"
    model: str = "gemini-flash-lite-latest"
    custom_base_url: str = ""
    live_model: str = "gemini-3.1-flash-live-preview"
    stt_mode: str = "provider"  # "provider" | "local_whisper" | "off"
    whisper_url: str = "http://127.0.0.1:8178/v1"
    tts_enabled: bool = True
    language: str = "auto"  # "auto" | "en" | "hi" | "hinglish"
    mode: str = "act"  # "act" | "preview" | "teach"
    max_steps: int = 25
    confirm_risky: bool = True
    pause_on_mouse: bool = True
    glide_cursor: bool = True
    show_overlay: bool = True
    shared_app: str = ""  # Empty = entire screen; otherwise process/title filter
    blocked_apps: list[str] = field(
        default_factory=lambda: ["keepass", "1password", "bitwarden", "dashlane", "lastpass"]
    )
    screenshot_max_width: int = 1024
    screenshot_quality: int = 65
    mcp_http_enabled: bool = False
    mcp_http_port: int = 47821
    mcp_token: str = ""
    pinned_tasks: list[str] = field(default_factory=list)
    wake_word_enabled: bool = False
    wake_trigger: str = "double_snap"  # "double_snap" | "phrase"
    wake_phrase: str = "hey glide"
    wake_model_lang: str = "en-us"  # "en-us" | "en-in"
    wake_sensitivity: str = "balanced"  # "low" | "balanced" | "high"
    wake_silence_seconds: float = 1.4

    def ensure_defaults(self) -> None:
        if self.provider not in PROVIDER_PRESETS:
            self.provider = "gemini"
        if not self.model or (
            self.provider == "gemini" and self.model == "gemini-1.5-flash"
        ):
            self.model = PROVIDER_PRESETS[self.provider]["default_model"]
        if not self.live_model or self.live_model == "gemini-2.5-flash-native-audio-preview-12-2025":
            self.live_model = PROVIDER_PRESETS["gemini"]["live_model"]
        if not self.mcp_token:
            self.mcp_token = secrets.token_urlsafe(24)
        if self.wake_trigger not in {"double_snap", "phrase"}:
            self.wake_trigger = "double_snap"
        if self.wake_model_lang not in {"en-us", "en-in"}:
            self.wake_model_lang = "en-us"
        if self.wake_sensitivity not in {"low", "balanced", "high"}:
            self.wake_sensitivity = "balanced"
        if not self.wake_phrase.strip():
            self.wake_phrase = "hey glide"
        try:
            self.wake_silence_seconds = max(0.5, min(3.0, float(self.wake_silence_seconds)))
        except (TypeError, ValueError):
            self.wake_silence_seconds = 1.4
        try:
            self.max_steps = max(1, min(200, int(self.max_steps)))
        except (TypeError, ValueError):
            self.max_steps = 25
        try:
            self.screenshot_max_width = max(320, min(3840, int(self.screenshot_max_width)))
        except (TypeError, ValueError):
            self.screenshot_max_width = 1024
        try:
            self.screenshot_quality = max(35, min(95, int(self.screenshot_quality)))
        except (TypeError, ValueError):
            self.screenshot_quality = 65
        try:
            port = int(self.mcp_http_port)
            self.mcp_http_port = port if 1 <= port <= 65535 else 47821
        except (TypeError, ValueError):
            self.mcp_http_port = 47821


_lock = threading.RLock()


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    MODELS_DIR.mkdir(parents=True, exist_ok=True)


def load_settings() -> Settings:
    ensure_dirs()
    with _lock:
        if SETTINGS_FILE.exists():
            try:
                raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                known = {k: v for k, v in raw.items() if k in Settings.__dataclass_fields__}
                s = Settings(**known)
                s.ensure_defaults()
                return s
            except Exception:
                pass
        s = Settings()
        s.ensure_defaults()
        save_settings(s)
        return s


def _atomic_write_text(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def save_settings(settings: Settings) -> None:
    ensure_dirs()
    settings.ensure_defaults()
    with _lock:
        _atomic_write_text(SETTINGS_FILE, json.dumps(asdict(settings), indent=2))


# --- API Key storage via Windows Credential Manager (keyring) ---


def _clean_api_key(value: str) -> str:
    """Normalize pasted API keys by removing surrounding quotes, whitespace, or 'Bearer ' prefix."""
    k = (value or "").strip()
    if len(k) >= 2 and k[0] == k[-1] and k[0] in {'"', "'", "`"}:
        k = k[1:-1].strip()
    if k.lower().startswith("bearer "):
        k = k[7:].strip()
    return k


def get_api_key(provider: str) -> str:
    """Retrieve API key from Windows Credential Manager, falling back to env var."""
    key = ""
    try:
        import keyring

        val = keyring.get_password(KEYRING_SERVICE, f"api_key:{provider}")
        if val:
            key = _clean_api_key(val)
    except Exception:
        pass
    if not key:
        env_var = PROVIDER_PRESETS.get(provider, {}).get("env_var", "")
        if env_var:
            key = _clean_api_key(os.environ.get(env_var, ""))
    return key


def set_api_key(provider: str, value: str) -> bool:
    """Store or delete API key in Windows Credential Manager."""
    value = _clean_api_key(value)
    try:
        import keyring

        if value:
            keyring.set_password(KEYRING_SERVICE, f"api_key:{provider}", value)
        else:
            try:
                keyring.delete_password(KEYRING_SERVICE, f"api_key:{provider}")
            except Exception:
                pass
        return True
    except Exception:
        return False


def has_api_key(provider: str) -> bool:
    return bool(get_api_key(provider))


# --- Persistent memory ---


def load_memory() -> list[str]:
    ensure_dirs()
    with _lock:
        if MEMORY_FILE.exists():
            try:
                data = json.loads(MEMORY_FILE.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return [str(x) for x in data if str(x).strip()]
            except Exception:
                pass
        return []


def save_memory(facts: list[str]) -> None:
    ensure_dirs()
    cleaned = []
    seen = set()
    for f in facts:
        t = str(f).strip()
        if t and t.lower() not in seen:
            cleaned.append(t)
            seen.add(t.lower())
    with _lock:
        _atomic_write_text(MEMORY_FILE, json.dumps(cleaned[-100:], indent=2))


def add_memory(fact: str) -> list[str]:
    with _lock:
        facts = load_memory()
        facts.append(fact)
        save_memory(facts)
        return load_memory()


def clear_memory() -> None:
    save_memory([])


# --- Run History (never stores screenshots) ---


def save_run(run_record: dict[str, Any]) -> Path:
    ensure_dirs()
    ts = time.strftime("%Y%m%d_%H%M%S")
    rid = run_record.get("id") or f"{ts}_{secrets.token_hex(3)}"
    run_record["id"] = rid
    run_record.setdefault("timestamp", time.time())
    path = RUNS_DIR / f"{rid}.json"
    with _lock:
        _atomic_write_text(path, json.dumps(run_record, indent=2, ensure_ascii=False))
    return path


def list_runs(limit: int = 40) -> list[dict[str, Any]]:
    ensure_dirs()
    files = sorted(RUNS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    out = []
    for f in files[:limit]:
        try:
            out.append(json.loads(f.read_text(encoding="utf-8")))
        except Exception:
            continue
    return out


def clear_runs() -> None:
    ensure_dirs()
    with _lock:
        for f in RUNS_DIR.glob("*.json"):
            try:
                f.unlink()
            except Exception:
                pass
