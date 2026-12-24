"""Gemini Live bidirectional WebSocket voice + screen session."""

from __future__ import annotations

import asyncio
import base64
import json
import threading
import time
from collections.abc import Callable
from typing import Any

from deskglide.config import Settings, get_api_key
from deskglide.screen import capture_screen
from deskglide.voice import speak_async

LIVE_WS_BASE = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
)


class LiveSession:
    """Streams mic audio & screen frames to Gemini Live and forwards spoken instructions to the agent."""

    def __init__(
        self,
        settings: Settings,
        *,
        on_event: Callable[[dict[str, Any]], None],
        on_command: Callable[[str], None],
    ) -> None:
        self.settings = settings
        self.on_event = on_event
        self.on_command = on_command
        self.active = False
        self.muted = False
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ws: Any = None

    def start(self) -> None:
        with self._lock:
            if self.active:
                return
            api_key = get_api_key("gemini")
            if not api_key:
                self.on_event(
                    {
                        "type": "error",
                        "message": "Live mode requires a Google Gemini API key (free at aistudio.google.com/apikey).",
                    }
                )
                return
            self._stop.clear()
            self.active = True
            self._thread = threading.Thread(target=self._run_thread, args=(api_key,), name="DeskGlideLive", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.active = False
        loop = self._loop
        ws = self._ws
        if loop is not None and ws is not None:
            try:
                asyncio.run_coroutine_threadsafe(ws.close(), loop)
            except Exception:
                pass
        t = self._thread
        if t and t.is_alive() and threading.current_thread() is not t:
            t.join(timeout=2.0)
        self.on_event({"type": "live_state", "active": False})

    def set_muted(self, muted: bool) -> None:
        self.muted = bool(muted)
        self.on_event({"type": "live_state", "active": self.active, "muted": self.muted})

    def _run_thread(self, api_key: str) -> None:
        try:
            asyncio.run(self._session_loop(api_key))
        except Exception as exc:
            if not self._stop.is_set():
                self.on_event({"type": "error", "message": f"Live session ended: {exc}"})
        finally:
            self._ws = None
            self._loop = None
            self.active = False
            self.on_event({"type": "live_state", "active": False})

    async def _session_loop(self, api_key: str) -> None:
        import sounddevice as sd
        import websockets

        url = f"{LIVE_WS_BASE}?key={api_key}"
        model = self.settings.live_model or "gemini-3.1-flash-live-preview"
        self._loop = asyncio.get_running_loop()

        async with websockets.connect(url, max_size=8 * 1024 * 1024, open_timeout=15.0) as ws:
            self._ws = ws
            setup = {
                "setup": {
                    "model": f"models/{model}",
                    "generationConfig": {
                        "responseModalities": ["TEXT"],
                    },
                    "systemInstruction": {
                        "parts": [
                            {
                                "text": (
                                    "You are DeskGlide Live, watching the user's Windows screen and listening to their voice. "
                                    "Reply concisely in the user's language (English, Hindi, or Hinglish). "
                                    "When the user asks you to perform a desktop action, call `run_desktop_task` with a clear goal."
                                )
                            }
                        ]
                    },
                    "tools": [
                        {
                            "functionDeclarations": [
                                {
                                    "name": "run_desktop_task",
                                    "description": "Execute a task on the user's Windows desktop.",
                                    "parameters": {
                                        "type": "OBJECT",
                                        "properties": {
                                            "goal": {
                                                "type": "STRING",
                                                "description": "Clear instruction for the desktop agent to execute.",
                                            }
                                        },
                                        "required": ["goal"],
                                    },
                                }
                            ]
                        }
                    ],
                }
            }
            await ws.send(json.dumps(setup))
            self.on_event({"type": "live_state", "active": True, "muted": self.muted})

            loop = asyncio.get_running_loop()
            audio_q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=40)

            def _enqueue_pcm(pcm: bytes) -> None:
                try:
                    audio_q.put_nowait(pcm)
                except asyncio.QueueFull:
                    pass

            def _mic_cb(indata: Any, _frames: int, _t: Any, _status: Any) -> None:
                if self.muted or self._stop.is_set():
                    return
                pcm = bytes(indata)
                try:
                    loop.call_soon_threadsafe(_enqueue_pcm, pcm)
                except RuntimeError:
                    pass

            stream = sd.RawInputStream(samplerate=16000, channels=1, dtype="int16", blocksize=1600, callback=_mic_cb)
            stream.start()

            async def _send_audio() -> None:
                while not self._stop.is_set():
                    try:
                        pcm = await asyncio.wait_for(audio_q.get(), timeout=0.25)
                    except asyncio.TimeoutError:
                        continue
                    msg = {
                        "realtimeInput": {
                            "mediaChunks": [
                                {"mimeType": "audio/pcm;rate=16000", "data": base64.b64encode(pcm).decode("ascii")}
                            ]
                        }
                    }
                    await ws.send(json.dumps(msg))

            async def _send_screen() -> None:
                last = 0.0
                while not self._stop.is_set():
                    if time.monotonic() - last >= 2.0:
                        last = time.monotonic()
                        try:
                            shot = await asyncio.to_thread(
                                capture_screen,
                                blocked_apps=self.settings.blocked_apps,
                                shared_app=self.settings.shared_app,
                                max_width=960,
                                quality=60,
                            )
                            await ws.send(
                                json.dumps(
                                    {
                                        "realtimeInput": {
                                            "mediaChunks": [{"mimeType": "image/jpeg", "data": shot["b64_jpeg"]}]
                                        }
                                    }
                                )
                            )
                        except Exception:
                            pass
                    await asyncio.sleep(0.3)

            async def _recv() -> None:
                turn_buf: list[str] = []
                while not self._stop.is_set():
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=0.5)
                    except asyncio.TimeoutError:
                        continue
                    except websockets.ConnectionClosed:
                        break
                    data = json.loads(raw)
                    sc = data.get("serverContent") or {}
                    for part in (sc.get("modelTurn") or {}).get("parts", []):
                        if part.get("text"):
                            turn_buf.append(part["text"])
                            self.on_event({"type": "live_text", "text": part["text"]})
                    if sc.get("turnComplete") and turn_buf:
                        spoken = "".join(turn_buf).strip()
                        turn_buf.clear()
                        if spoken and self.settings.tts_enabled:
                            speak_async(spoken, settings=self.settings)
                    tc = data.get("toolCall") or {}
                    responses = []
                    for fn in tc.get("functionCalls", []):
                        if fn.get("name") == "run_desktop_task":
                            goal = str((fn.get("args") or {}).get("goal", "")).strip()
                            if goal:
                                self.on_command(goal)
                            responses.append(
                                {
                                    "id": fn.get("id", ""),
                                    "name": "run_desktop_task",
                                    "response": {"status": "started", "goal": goal},
                                }
                            )
                    if responses:
                        await ws.send(json.dumps({"toolResponse": {"functionResponses": responses}}))

            try:
                await asyncio.gather(_send_audio(), _send_screen(), _recv())
            finally:
                stream.stop()
                stream.close()
