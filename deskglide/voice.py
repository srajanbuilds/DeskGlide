"""Voice pipeline: microphone recording (sounddevice), cloud/local Whisper STT, and Windows SAPI TTS."""

from __future__ import annotations

import base64
import io
import subprocess
import threading
import wave
from typing import Any

import numpy as np

from deskglide.config import PROVIDER_PRESETS, Settings, get_api_key
from deskglide.providers import _safe_json, get_http_client

SAMPLE_RATE = 16000


class VoiceRecorder:
    """Thread-safe push-to-talk audio recorder capturing 16 kHz mono PCM WAV."""

    def __init__(self, sample_rate: int = SAMPLE_RATE) -> None:
        self.sample_rate = sample_rate
        self._frames: list[np.ndarray] = []
        self._stream: Any = None
        self._lock = threading.Lock()
        self.recording = False

    def start(self) -> bool:
        with self._lock:
            if self.recording:
                return True
            try:
                import sounddevice as sd

                self._frames = []

                def _cb(indata: np.ndarray, _frames: int, _time: Any, _status: Any) -> None:
                    self._frames.append(indata.copy())

                self._stream = sd.InputStream(
                    samplerate=self.sample_rate,
                    channels=1,
                    dtype="int16",
                    callback=_cb,
                )
                self._stream.start()
                self.recording = True
                return True
            except Exception:
                self._stream = None
                self.recording = False
                return False

    def stop_wav(self) -> bytes:
        with self._lock:
            if not self.recording:
                return b""
            self.recording = False
            stream = self._stream
            self._stream = None
            frames = self._frames
            self._frames = []

        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

        if not frames:
            return b""
        audio = np.concatenate(frames, axis=0)
        # Skip ultra-short accidental taps (<0.2s)
        if len(audio) < int(self.sample_rate * 0.2):
            return b""

        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(self.sample_rate)
            wf.writeframes(audio.tobytes())
        return buf.getvalue()


def transcribe_wav(wav_bytes: bytes, settings: Settings) -> str:
    """Transcribe WAV audio via local whisper-server or the selected cloud AI provider."""
    if not wav_bytes or settings.stt_mode == "off":
        return ""

    if settings.stt_mode == "local_whisper":
        url = settings.whisper_url.rstrip("/") + "/audio/transcriptions"
        resp = get_http_client(timeout=25.0).post(
            url,
            files={"file": ("voice.wav", wav_bytes, "audio/wav")},
            data={"model": "whisper-1", "response_format": "json"},
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Local Whisper error ({resp.status_code}): {resp.text[:200]}")
        return str(_safe_json(resp, "Local Whisper").get("text", "")).strip()

    provider = settings.provider
    preset = PROVIDER_PRESETS.get(provider, {})
    api_key = get_api_key(provider)
    if not preset.get("supports_audio_stt", False) or not api_key:
        fallback_found = False
        for cand in ("gemini", "groq", "openai"):
            cand_key = get_api_key(cand)
            if cand_key:
                provider = cand
                preset = PROVIDER_PRESETS[cand]
                api_key = cand_key
                fallback_found = True
                break
        if not fallback_found:
            raise RuntimeError(
                f"Provider '{settings.provider}' does not support voice transcription. "
                "Add a Gemini, Groq, or OpenAI key, or switch Voice STT to Local Whisper."
            )

    if preset.get("kind") == "gemini":
        model = settings.model if provider == settings.provider and settings.model else "gemini-flash-lite-latest"
        base_url = preset["base_url"].rstrip("/")
        url = f"{base_url}/models/{model}:generateContent"
        b64 = base64.b64encode(wav_bytes).decode("ascii")
        payload = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {
                            "text": "Transcribe this voice command exactly as spoken, in its original language (English, Hindi, or Hinglish). Reply with the transcribed words only. If there is no speech, reply empty."
                        },
                        {"inline_data": {"mime_type": "audio/wav", "data": b64}},
                    ],
                }
            ],
            "generationConfig": {"temperature": 0.0, "maxOutputTokens": 200},
        }
        resp = get_http_client(timeout=25.0).post(url, headers={"x-goog-api-key": api_key}, json=payload)
        if resp.status_code >= 400:
            raise RuntimeError(f"Gemini STT error ({resp.status_code}): {resp.text[:200]}")
        data = _safe_json(resp, "Gemini STT")
        cands = data.get("candidates")
        text = ""
        if isinstance(cands, list) and cands and isinstance(cands[0], dict):
            parts_list = (cands[0].get("content") or {}).get("parts")
            if isinstance(parts_list, list) and parts_list and isinstance(parts_list[0], dict):
                text = str(parts_list[0].get("text") or "")
        return text.strip()

    # OpenAI / Groq Whisper transcription
    base_url = ((settings.custom_base_url if provider == settings.provider else "") or preset.get("base_url", "https://api.openai.com/v1")).rstrip("/")
    stt_model = preset.get("stt_model", "gpt-4o-mini-transcribe")
    url = f"{base_url}/audio/transcriptions"
    resp = get_http_client(timeout=25.0).post(
        url,
        headers={"Authorization": f"Bearer {api_key}"},
        files={"file": ("voice.wav", wav_bytes, "audio/wav")},
        data={"model": stt_model},
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"STT error ({resp.status_code}): {resp.text[:200]}")
    return str(_safe_json(resp, "STT").get("text", "")).strip()


_tts_lock = threading.Lock()


def speak_async(text: str) -> None:
    """Speak short status text via built-in Windows System.Speech using an env var (zero command injection)."""
    import os

    clean = (text or "").strip()[:280]
    if not clean:
        return

    def _run() -> None:
        if not _tts_lock.acquire(blocking=False):
            return
        try:
            env = os.environ.copy()
            env["DESKGLIDE_TTS"] = clean
            ps = (
                "Add-Type -AssemblyName System.Speech; "
                "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                "$s.Rate = 1; "
                "$s.Speak($env:DESKGLIDE_TTS)"
            )
            subprocess.run(
                ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=0x08000000,  # CREATE_NO_WINDOW
                timeout=15,
            )
        except Exception:
            pass
        finally:
            _tts_lock.release()

    threading.Thread(target=_run, name="DeskGlideTTS", daemon=True).start()
