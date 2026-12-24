"""pywebview (Edge WebView2) desktop application host & Python↔JS bridge."""

from __future__ import annotations

import json
import os
import threading
import time
import webbrowser
from dataclasses import asdict
from pathlib import Path
from typing import Any

from deskglide import APP_NAME, __version__
from deskglide.agent import DesktopAgent
from deskglide.config import (
    PROVIDER_PRESETS,
    Settings,
    add_memory,
    clear_memory,
    clear_runs,
    has_api_key,
    list_runs,
    load_memory,
    load_settings,
    save_settings,
    set_api_key,
)
from deskglide.hooks import GlobalHooks
from deskglide.live import LiveSession
from deskglide.mcp_server import McpHttpServer
from deskglide.overlay import ScreenOverlay
from deskglide.providers import close_http_client, test_provider_connection
from deskglide.tray import TrayIcon
from deskglide.voice import VoiceRecorder, strip_wake_phrase, transcribe_wav
from deskglide.wake import WakeListener, validate_wake_phrase
from deskglide.win32_core import enable_dpi_awareness, exclude_window_from_capture, list_visible_windows

UI_DIR = Path(__file__).parent / "ui"


class DeskGlideBridge:
    """JavaScript API exposed to the WebView2 UI via window.pywebview.api."""

    def __init__(self, app: DeskGlideApp) -> None:
        self._app = app

    def get_bootstrap(self) -> dict[str, Any]:
        s = self._app.settings
        providers = []
        for pid, meta in PROVIDER_PRESETS.items():
            providers.append(
                {
                    "id": pid,
                    "label": meta["label"],
                    "default_model": meta["default_model"],
                    "models": meta.get("models", [meta["default_model"]]),
                    "base_url": meta["base_url"],
                    "key_url": meta["key_url"],
                    "needs_key": meta["needs_key"],
                    "supports_live": meta["supports_live"],
                    "has_key": has_api_key(pid),
                }
            )
        return {
            "app_name": APP_NAME,
            "version": __version__,
            "settings": asdict(s),
            "providers": providers,
            "memory": load_memory(),
            "runs": list_runs(30),
            "running": self._app.agent.running,
            "paused": self._app.agent.paused,
            "live_active": self._app.live.active,
            "wake_active": self._app.wake.active,
            "mcp_url": f"http://127.0.0.1:{s.mcp_http_port}/mcp" if s.mcp_http_enabled else "",
        }

    def save_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        s = self._app.settings
        allowed = set(Settings.__dataclass_fields__.keys())
        for k, v in (patch or {}).items():
            if k not in allowed:
                continue
            cur = getattr(s, k)
            if isinstance(cur, bool):
                setattr(s, k, bool(v))
            elif isinstance(cur, int):
                try:
                    setattr(s, k, int(v))
                except (ValueError, TypeError):
                    continue
            elif isinstance(cur, float):
                try:
                    setattr(s, k, float(v))
                except (ValueError, TypeError):
                    continue
            elif isinstance(cur, list):
                if isinstance(v, list):
                    setattr(s, k, [str(x).strip() for x in v if str(x).strip()])
            elif isinstance(cur, str):
                setattr(s, k, str(v))
        s.ensure_defaults()
        save_settings(s)
        self._app.live.settings = s
        self._app.sync_mcp_http()
        if hasattr(self._app, "sync_wake_word"):
            self._app.sync_wake_word()
        return {"ok": True, "settings": asdict(s)}

    def save_api_key(self, provider: str, value: str) -> dict[str, Any]:
        ok = set_api_key(provider, value)
        return {"ok": ok, "has_key": has_api_key(provider)}

    def test_connection(self, provider: str = "", model: str = "", custom_base_url: str | None = None) -> dict[str, Any]:
        import copy

        tmp = copy.deepcopy(self._app.settings)
        if provider:
            tmp.provider = provider
        if model:
            tmp.model = model
        if custom_base_url is not None:
            tmp.custom_base_url = custom_base_url.strip()
        return test_provider_connection(tmp)

    def list_windows(self) -> list[dict[str, Any]]:
        return [w.to_dict() for w in list_visible_windows()[:30]]

    def toggle_pin_task(self, goal: str) -> list[str]:
        g = (goal or "").strip()
        s = self._app.settings
        if not g:
            return list(s.pinned_tasks)
        if g in s.pinned_tasks:
            s.pinned_tasks = [x for x in s.pinned_tasks if x != g]
        else:
            s.pinned_tasks = ([g] + [x for x in s.pinned_tasks if x != g])[:12]
        save_settings(s)
        return list(s.pinned_tasks)

    def run_task(self, goal: str, demo: bool = False) -> dict[str, Any]:
        ok = self._app.agent.start_task(goal, demo=demo)
        return {"ok": ok, "steering": self._app.agent.running and not demo}

    def stop_task(self) -> dict[str, Any]:
        self._app.agent.stop("Stopped from HUD")
        return {"ok": True}

    def pause_or_resume(self) -> dict[str, Any]:
        if self._app.agent.paused:
            self._app.agent.resume()
        elif self._app.agent.running:
            self._app.agent.pause("Paused from HUD")
        return {"ok": True, "paused": self._app.agent.paused}

    def respond_confirm(self, approved: bool) -> dict[str, Any]:
        self._app.agent.respond_confirm(bool(approved))
        return {"ok": True}

    def toggle_mic(self) -> dict[str, Any]:
        if self._app.recorder.recording:
            wav = self._app.recorder.stop_wav()
            self._app.wake.resume("ptt")
            self._app.emit({"type": "mic_state", "recording": False})
            if wav:
                threading.Thread(target=self._app.transcribe_and_run, args=(wav,), daemon=True).start()
            return {"recording": False}
        self._app.wake.pause("ptt")
        ok = self._app.recorder.start()
        if not ok:
            self._app.wake.resume("ptt")
        self._app.emit({"type": "mic_state", "recording": ok})
        if not ok:
            self._app.emit({"type": "error", "message": "Could not open microphone. Check Windows mic permissions."})
        return {"recording": ok}

    def toggle_wake_word(self) -> dict[str, Any]:
        s = self._app.settings
        s.wake_word_enabled = not s.wake_word_enabled
        save_settings(s)
        self._app.sync_wake_word()
        return {"enabled": s.wake_word_enabled, "active": self._app.wake.active}

    def validate_wake_phrase(self, phrase: str, lang: str = "en-us") -> dict[str, Any]:
        return validate_wake_phrase(phrase, lang=lang)

    def toggle_live(self) -> dict[str, Any]:
        self._app.toggle_live()
        return {"active": self._app.live.active}

    def toggle_live_mute(self) -> dict[str, Any]:
        self._app.live.set_muted(not self._app.live.muted)
        return {"muted": self._app.live.muted}

    def add_memory(self, fact: str) -> list[str]:
        return add_memory(fact)

    def clear_memory(self) -> list[str]:
        clear_memory()
        return []

    def get_runs(self) -> list[dict[str, Any]]:
        return list_runs(40)

    def clear_runs(self) -> list[dict[str, Any]]:
        clear_runs()
        return []

    def open_url(self, url: str) -> None:
        if url.startswith(("https://", "http://")):
            webbrowser.open(url)


class DeskGlideApp:
    def __init__(self) -> None:
        enable_dpi_awareness()
        self.settings: Settings = load_settings()
        self.overlay = ScreenOverlay()
        self.recorder = VoiceRecorder()
        self.agent = DesktopAgent(
            get_settings=lambda: self.settings,
            on_event=self.emit,
            overlay=self.overlay,
        )
        self.live = LiveSession(
            self.settings,
            on_event=self.emit,
            on_command=lambda goal: self.agent.start_task(goal),
        )
        self.wake = WakeListener(
            get_settings=lambda: self.settings,
            on_command_wav=lambda wav: self.transcribe_and_run(wav, from_wake=True),
            on_event=self.emit,
        )
        self.mcp_http: McpHttpServer | None = None
        self.window = None
        self._shutdown_lock = threading.Lock()
        self._shutting_down = False
        self.hooks = GlobalHooks(
            on_ptt_down=self._on_ptt_down,
            on_ptt_up=self._on_ptt_up,
            on_emergency_stop=self._on_emergency_stop,
            on_user_mouse=self._on_user_mouse,
        )
        self.tray = TrayIcon(
            on_show=self._show_window,
            on_stop=self._on_emergency_stop,
            on_toggle_live=self.toggle_live,
            on_toggle_wake=self._toggle_wake_from_tray,
            on_quit=self._quit,
        )

    def emit(self, event: dict[str, Any]) -> None:
        win = self.window
        if win is None or self._shutting_down:
            return
        try:
            payload = json.dumps(event, ensure_ascii=True)
            win.evaluate_js(f"window.__deskglideEvent && window.__deskglideEvent({payload});")
        except Exception:
            pass

    def _on_ptt_down(self) -> None:
        self.wake.pause("ptt")
        if self.recorder.start():
            self.emit({"type": "mic_state", "recording": True})
        else:
            self.wake.resume("ptt")

    def _on_ptt_up(self) -> None:
        wav = self.recorder.stop_wav()
        self.wake.resume("ptt")
        self.emit({"type": "mic_state", "recording": False})
        if wav:
            self.transcribe_and_run(wav)

    def toggle_live(self) -> None:
        if self.live.active:
            self.live.stop()
            self.wake.resume("live")
        else:
            self.wake.pause("live")
            self.live.start()
            if not self.live.active:
                self.wake.resume("live")

    def _toggle_wake_from_tray(self) -> None:
        self.settings.wake_word_enabled = not self.settings.wake_word_enabled
        save_settings(self.settings)
        self.sync_wake_word()

    def sync_wake_word(self) -> None:
        if self.settings.wake_word_enabled:
            if self.wake.active:
                self.wake.reload_settings()
            else:
                self.wake.start()
        elif self.wake.active:
            self.wake.stop()

    def transcribe_and_run(self, wav_bytes: bytes, *, from_wake: bool = False) -> None:
        self.emit({"type": "status", "status": "transcribing", "message": "Transcribing voice..."})
        try:
            text = transcribe_wav(wav_bytes, self.settings)
            if from_wake and self.settings.wake_trigger == "phrase":
                text = strip_wake_phrase(text, self.settings.wake_phrase)
            if not text:
                self.emit({"type": "status", "status": "idle", "message": "Didn't catch any speech."})
                return
            self.emit({"type": "transcript", "text": text})
            if from_wake and self.agent.running and text.lower().strip(" .!?") in {"stop", "cancel", "abort", "stop task"}:
                self.agent.stop("Stopped by voice command")
                return
            self.agent.start_task(text)
        except Exception as exc:
            self.emit({"type": "error", "message": f"Voice error: {exc}"})

    def _on_emergency_stop(self) -> None:
        if self.live.active:
            self.live.stop()
        if self.agent.running:
            self.agent.stop("Emergency stop (Esc×2)")

    def _on_user_mouse(self) -> None:
        if self.settings.pause_on_mouse and self.agent.running and not self.agent.paused:
            self.agent.pause("Paused — mouse moved (click Resume)")

    def sync_mcp_http(self) -> None:
        if self.settings.mcp_http_enabled:
            if self.mcp_http is None or self.mcp_http.port != self.settings.mcp_http_port:
                if self.mcp_http:
                    self.mcp_http.stop()
                self.mcp_http = McpHttpServer(
                    port=self.settings.mcp_http_port,
                    token=self.settings.mcp_token,
                    get_settings=lambda: self.settings,
                    overlay=self.overlay,
                )
                self.mcp_http.start()
        elif self.mcp_http:
            self.mcp_http.stop()
            self.mcp_http = None

    def _show_window(self) -> None:
        if self.window:
            try:
                self.window.show()
                self.window.restore()
            except Exception:
                pass

    def _quit(self) -> None:
        self.shutdown()
        if self.window:
            try:
                self.window.destroy()
            except Exception:
                pass

    def shutdown(self) -> None:
        with self._shutdown_lock:
            if self._shutting_down:
                return
            self._shutting_down = True
        self.agent.stop("Shutting down")
        self.live.stop()
        self.wake.stop()
        self.hooks.stop()
        self.overlay.stop()
        self.tray.stop()
        if self.mcp_http:
            self.mcp_http.stop()
            self.mcp_http = None
        close_http_client()

    def run(self) -> None:
        import webview

        self.overlay.start()
        self.hooks.start()
        self.tray.start()
        self.sync_mcp_http()
        self.sync_wake_word()

        bridge = DeskGlideBridge(self)
        html_path = (UI_DIR / "index.html").resolve().as_uri()
        self.window = webview.create_window(
            title="DeskGlide — Free Desktop AI Agent",
            url=html_path,
            js_api=bridge,
            width=460,
            height=640,
            min_size=(400, 480),
            resizable=True,
            on_top=True,
            background_color="#0b101b",
        )
        try:
            webview.start(self._exclude_hud_from_capture, gui="edgechromium", debug=False)
        finally:
            self.shutdown()

    def _exclude_hud_from_capture(self) -> None:
        my_pid = os.getpid()
        for _ in range(25):
            for w in list_visible_windows():
                if w.pid == my_pid and "DeskGlide" in w.title:
                    if exclude_window_from_capture(w.hwnd):
                        return
            time.sleep(0.2)
