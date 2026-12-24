"""Voice pipeline: microphone recording (sounddevice), cloud/local Whisper STT, and Windows SAPI TTS."""

from __future__ import annotations

import base64
import io
import re
import subprocess
import threading
import time
import wave
from typing import Any

import numpy as np

from deskglide.config import PROVIDER_PRESETS, Settings, get_api_key
from deskglide.providers import _gemini_thinking_config, _safe_json, get_http_client

SAMPLE_RATE = 16000

_EMPTY_STT_PHRASES = {
    "empty",
    "none",
    "null",
    "silence",
    "no speech",
    "no speech detected",
    "no audio",
    "[silence]",
    "[inaudible]",
    "(silence)",
    "(inaudible)",
}


class VoiceRecorder:
    """Thread-safe push-to-talk audio recorder capturing 16 kHz mono PCM WAV."""

    def __init__(self, sample_rate: int = SAMPLE_RATE) -> None:
        self.sample_rate = sample_rate
        self._frames: list[np.ndarray] = []
        self._frame_samples = 0
        self._max_samples = self.sample_rate * 90  # Cap at 90s to bound memory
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
                self._frame_samples = 0

                def _cb(indata: np.ndarray, frames: int, _time: Any, _status: Any) -> None:
                    if self._frame_samples < self._max_samples:
                        self._frames.append(indata.copy())
                        self._frame_samples += frames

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


def _preprocess_wav(wav_bytes: bytes) -> bytes:
    """Clean mic audio: remove DC/low-frequency rumble, trim dead silence, and normalize quiet speech."""
    if not wav_bytes:
        return b""
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            if wf.getnchannels() != 1 or wf.getsampwidth() != 2 or wf.getframerate() <= 0:
                return wav_bytes
            sr = wf.getframerate()
            raw = wf.readframes(wf.getnframes())
    except Exception:
        return wav_bytes

    if not raw:
        return b""
    pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
    if pcm.size < int(sr * 0.15):
        return b""

    # Remove DC offset & sub-100 Hz fan/desk rumble via fast moving-average subtraction
    pcm -= float(np.mean(pcm))
    win_len = max(16, int(sr * 0.012))
    kernel = np.ones(win_len, dtype=np.float32) / win_len
    pcm = pcm - np.convolve(pcm, kernel, mode="same")

    # Frame-level silence trimming (20 ms frames, keeping generous speech padding)
    frame_len = max(1, int(sr * 0.02))
    n_frames = pcm.size // frame_len
    if n_frames >= 4:
        framed = pcm[: n_frames * frame_len].reshape(n_frames, frame_len)
        rms_per_frame = np.sqrt(np.mean(framed * framed, axis=1))
        noise_est = float(np.percentile(rms_per_frame, 20))
        active_thresh = max(110.0, noise_est * 2.4)
        active_idx = np.flatnonzero(rms_per_frame >= active_thresh)
        if active_idx.size == 0:
            return b""
        pad_pre = int(0.18 / 0.02)
        pad_post = int(0.24 / 0.02)
        start_s = max(0, (int(active_idx[0]) - pad_pre) * frame_len)
        end_s = min(pcm.size, (int(active_idx[-1]) + 1 + pad_post) * frame_len)
        pcm = pcm[start_s:end_s]

    # Gentle gain normalization for quiet laptop microphones (cap gain so silence isn't over-boosted)
    peak = float(np.max(np.abs(pcm)))
    if peak > 120.0:
        gain = min(8.0, 20000.0 / peak)
        if gain > 1.05:
            pcm = pcm * gain
    pcm_i16 = np.clip(pcm, -32767.0, 32767.0).astype(np.int16)

    out = io.BytesIO()
    with wave.open(out, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm_i16.tobytes())
    return out.getvalue()


def _stt_prompt(language: str) -> str:
    if language == "en":
        return (
            "Transcribe the spoken English Windows desktop voice command verbatim. "
            "Keep app names and technical terms accurate. Output only the transcribed words, or nothing if silent."
        )
    if language == "hi":
        return (
            "Transcribe the spoken Hindi Windows desktop voice command verbatim. "
            "Output only the transcribed words, or nothing if silent."
        )
    return (
        "Transcribe the spoken Windows desktop voice command verbatim in its spoken language "
        "(English, Hindi, or Hinglish; keep English app and tech words in Latin script). "
        "Output only the transcribed words, or nothing if silent."
    )


def _clean_transcript(text: str) -> str:
    clean = (text or "").strip()
    if len(clean) >= 2 and clean[0] == clean[-1] and clean[0] in {'"', "'"}:
        clean = clean[1:-1].strip()
    if clean.lower().rstrip(".!?") in _EMPTY_STT_PHRASES:
        return ""
    return clean


def transcribe_wav(wav_bytes: bytes, settings: Settings) -> str:
    """Transcribe WAV audio via local whisper-server or the selected cloud AI provider."""
    if not wav_bytes or settings.stt_mode == "off":
        return ""

    wav_bytes = _preprocess_wav(wav_bytes)
    if not wav_bytes:
        return ""

    if settings.stt_mode == "local_whisper":
        url = settings.whisper_url.rstrip("/") + "/audio/transcriptions"
        resp = get_http_client(timeout=25.0).post(
            url,
            files={"file": ("voice.wav", wav_bytes, "audio/wav")},
            data={"model": "whisper-1", "response_format": "json"},
            timeout=25.0,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Local Whisper error ({resp.status_code}): {resp.text[:200]}")
        return _clean_transcript(str(_safe_json(resp, "Local Whisper").get("text", "")))

    provider = settings.provider
    preset = PROVIDER_PRESETS.get(provider, {})
    api_key = get_api_key(provider)
    if not preset.get("supports_audio_stt", False) or not api_key:
        fallback_found = False
        for cand in ("gemini", "sarvam", "groq", "openai"):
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
                "Add a Gemini, Sarvam, Groq, or OpenAI key, or switch Voice STT to Local Whisper."
            )

    if preset.get("kind") == "sarvam":
        lang_map = {"en": "en-IN", "hi": "hi-IN"}
        lang_code = lang_map.get(settings.language, "unknown")
        stt_mode = "codemix" if settings.language == "hinglish" else "transcribe"
        resp = get_http_client(timeout=25.0).post(
            "https://api.sarvam.ai/speech-to-text",
            headers={"api-subscription-key": api_key},
            files={"file": ("voice.wav", wav_bytes, "audio/wav")},
            data={"model": "saaras:v4", "mode": stt_mode, "language_code": lang_code},
            timeout=25.0,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Sarvam STT error ({resp.status_code}): {resp.text[:200]}")
        return _clean_transcript(str(_safe_json(resp, "Sarvam STT").get("transcript", "")))

    if preset.get("kind") == "gemini":
        base_url = preset["base_url"].rstrip("/")
        b64 = base64.b64encode(wav_bytes).decode("ascii")
        prompt = _stt_prompt(settings.language)
        candidates: list[str] = ["gemini-3.5-transcribe"]
        for cand in (settings.model if provider == settings.provider else "", "gemini-flash-lite-latest"):
            if cand and cand not in candidates:
                candidates.append(cand)

        last_err = ""
        for idx, model in enumerate(candidates):
            url = f"{base_url}/models/{model}:generateContent"
            gen_cfg: dict[str, Any] = {"temperature": 0.0, "maxOutputTokens": 400}
            if "transcribe" not in model.lower():
                tcfg = _gemini_thinking_config(model)
                if tcfg is not None:
                    gen_cfg["thinkingConfig"] = tcfg
                    gen_cfg["maxOutputTokens"] = 512
            payload = {
                "contents": [
                    {
                        "role": "user",
                        "parts": [
                            {"text": prompt},
                            {"inline_data": {"mime_type": "audio/wav", "data": b64}},
                        ],
                    }
                ],
                "generationConfig": gen_cfg,
            }
            resp = get_http_client(timeout=25.0).post(url, headers={"x-goog-api-key": api_key}, json=payload, timeout=25.0)
            if resp.status_code == 400 and "thinkingConfig" in gen_cfg:
                gen_cfg.pop("thinkingConfig", None)
                gen_cfg["maxOutputTokens"] = 512
                resp = get_http_client(timeout=25.0).post(url, headers={"x-goog-api-key": api_key}, json=payload, timeout=25.0)
            if resp.status_code >= 400:
                last_err = f"Gemini STT error ({resp.status_code}): {resp.text[:200]}"
                if resp.status_code in {404, 429, 503} and idx + 1 < len(candidates):
                    continue
                raise RuntimeError(last_err)
            data = _safe_json(resp, "Gemini STT")
            cands = data.get("candidates")
            text = ""
            if isinstance(cands, list) and cands and isinstance(cands[0], dict):
                parts_list = (cands[0].get("content") or {}).get("parts")
                if isinstance(parts_list, list) and parts_list and isinstance(parts_list[0], dict):
                    p0 = parts_list[0]
                    text = str(p0.get("text") or (p0.get("audioTranscription") or {}).get("text") or "")
            return _clean_transcript(text)
        raise RuntimeError(last_err or "Gemini STT failed.")

    # OpenAI / Groq Whisper transcription
    base_url = ((settings.custom_base_url if provider == settings.provider else "") or preset.get("base_url", "https://api.openai.com/v1")).rstrip("/")
    stt_model = preset.get("stt_model", "gpt-4o-mini-transcribe")
    url = f"{base_url}/audio/transcriptions"
    resp = get_http_client(timeout=25.0).post(
        url,
        headers={"Authorization": f"Bearer {api_key}"},
        files={"file": ("voice.wav", wav_bytes, "audio/wav")},
        data={"model": stt_model},
        timeout=25.0,
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"STT error ({resp.status_code}): {resp.text[:200]}")
    return _clean_transcript(str(_safe_json(resp, "STT").get("text", "")))


_tts_lock = threading.Lock()
_tts_last_end: float = 0.0
_chime_wav_cache: bytes | None = None


def is_speaking(cooldown: float = 0.45) -> bool:
    """Return True while DeskGlide TTS is actively playing or within trailing cooldown."""
    return _tts_lock.locked() or (time.monotonic() - _tts_last_end) < cooldown


def _build_chime_wav() -> bytes:
    """Generate a subtle two-tone wake confirmation chime (16 kHz mono WAV)."""
    global _chime_wav_cache
    if _chime_wav_cache is not None:
        return _chime_wav_cache
    sr = SAMPLE_RATE
    parts = []
    for freq, dur_s in ((660.0, 0.065), (880.0, 0.085)):
        n = int(sr * dur_s)
        t = np.arange(n, dtype=np.float32) / sr
        env = np.sin(np.pi * np.arange(n, dtype=np.float32) / max(1, n - 1))
        tone = (np.sin(2.0 * np.pi * freq * t) * env * 5200.0).astype(np.int16)
        parts.append(tone)
    pcm = np.concatenate(parts)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    _chime_wav_cache = buf.getvalue()
    return _chime_wav_cache


def play_wake_chime() -> None:
    """Play the non-blocking wake chime on Windows."""
    try:
        import winsound

        winsound.PlaySound(_build_chime_wav(), winsound.SND_MEMORY | winsound.SND_ASYNC)
    except Exception:
        pass


def strip_wake_phrase(text: str, wake_phrase: str) -> str:
    """Remove a leading wake phrase (if transcribed) from a voice command."""
    clean = (text or "").strip()
    phrase = re.sub(r"\s+", " ", (wake_phrase or "").strip())
    if not clean or not phrase:
        return clean
    words = [re.escape(w) for w in phrase.split(" ") if w]
    if not words:
        return clean
    pattern = r"^\s*" + r"[\s,.-]+".join(words) + r"(?:[\s,.:;!?-]+|$)"
    stripped = re.sub(pattern, "", clean, count=1, flags=re.IGNORECASE).strip()
    return stripped


def _speak_sarvam_tts(clean: str, settings: Settings) -> bool:
    """Synthesize and play speech via Sarvam Bulbul TTS. Returns True if played."""
    api_key = get_api_key("sarvam")
    if not api_key:
        return False
    has_devanagari = any("\u0900" <= ch <= "\u097f" for ch in clean)
    tts_lang = "hi-IN" if (settings.language == "hi" or has_devanagari) else "en-IN"
    resp = get_http_client(timeout=15.0).post(
        "https://api.sarvam.ai/text-to-speech",
        headers={"api-subscription-key": api_key, "Content-Type": "application/json"},
        json={
            "text": clean,
            "language_code": tts_lang,
            "model": "bulbul:v4-flash",
            "speaker": "shubh_enhi_ads",
            "speech_sample_rate": 22050,
        },
    )
    if resp.status_code >= 400:
        return False
    audios = _safe_json(resp, "Sarvam TTS").get("audios")
    if not isinstance(audios, list) or not audios:
        return False
    wav_bytes = base64.b64decode(str(audios[0]))
    import winsound

    winsound.PlaySound(wav_bytes, winsound.SND_MEMORY)
    return True


def speak_async(text: str, settings: Settings | None = None) -> None:
    """Speak short status text via Sarvam Bulbul (when active) or Windows System.Speech."""
    import os

    clean = (text or "").strip()[:280]
    if not clean:
        return

    def _run() -> None:
        if not _tts_lock.acquire(blocking=False):
            return
        try:
            if settings is not None and settings.provider == "sarvam":
                try:
                    if _speak_sarvam_tts(clean, settings):
                        return
                except Exception:
                    pass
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
            global _tts_last_end
            _tts_last_end = time.monotonic()
            _tts_lock.release()

    threading.Thread(target=_run, name="DeskGlideTTS", daemon=True).start()
