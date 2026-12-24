"""Local always-on wake triggers: zero-download double finger-snap detector & optional Vosk custom wake phrase."""

from __future__ import annotations

import io
import json
import queue
import re
import shutil
import threading
import time
import wave
import zipfile
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from deskglide.config import MODELS_DIR, Settings, ensure_dirs
from deskglide.voice import is_speaking, play_wake_chime

SAMPLE_RATE = 16000
FRAME_SAMPLES = 320  # 20 ms at 16 kHz
FRAME_SECONDS = FRAME_SAMPLES / SAMPLE_RATE

VOSK_MODELS: dict[str, dict[str, str]] = {
    "en-us": {
        "name": "vosk-model-small-en-us-0.15",
        "url": "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip",
    },
    "en-in": {
        "name": "vosk-model-small-en-in-0.4",
        "url": "https://alphacephei.com/vosk/models/vosk-model-small-en-in-0.4.zip",
    },
}

SENSITIVITY_PRESETS: dict[str, dict[str, float]] = {
    "low": {"min_peak": 3400.0, "peak_mult": 5.2, "hf_ratio": 0.42, "crest_min": 2.1},
    "balanced": {"min_peak": 2000.0, "peak_mult": 4.2, "hf_ratio": 0.35, "crest_min": 1.9},
    "high": {"min_peak": 1100.0, "peak_mult": 3.2, "hf_ratio": 0.28, "crest_min": 1.7},
}

_HANN_WIN = np.hanning(FRAME_SAMPLES).astype(np.float32)
_FREQS = np.fft.rfftfreq(FRAME_SAMPLES, d=1.0 / SAMPLE_RATE)
_LOW_MASK = (_FREQS >= 80.0) & (_FREQS < 1500.0)
_HIGH_MASK = (_FREQS >= 1500.0) & (_FREQS <= 6800.0)


def frames_to_wav(frames: list[np.ndarray], sample_rate: int = SAMPLE_RATE) -> bytes:
    """Encode 1D int16 PCM numpy frames into mono WAV bytes."""
    if not frames:
        return b""
    audio = np.concatenate(frames, axis=0).astype(np.int16, copy=False)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(audio.tobytes())
    return buf.getvalue()


class DoubleSnapDetector:
    """Pure-NumPy local double finger-snap detector using transient envelope + high-frequency spectrum."""

    def __init__(self, sensitivity: str = "balanced") -> None:
        self.sensitivity = sensitivity if sensitivity in SENSITIVITY_PRESETS else "balanced"
        self.noise_floor: float = 120.0
        self._in_impulse: bool = False
        self._impulse_invalid: bool = False
        self._impulse_frames: int = 0
        self._impulse_max_peak: float = 0.0
        self._impulse_max_crest: float = 0.0
        self._impulse_best_frame: np.ndarray | None = None
        self._snap1_time: float | None = None

    def reset(self) -> None:
        self._in_impulse = False
        self._impulse_invalid = False
        self._impulse_frames = 0
        self._impulse_max_peak = 0.0
        self._impulse_max_crest = 0.0
        self._impulse_best_frame = None
        self._snap1_time = None

    def process(self, frame: np.ndarray, now: float | None = None) -> bool:
        """Feed one 20 ms int16 frame. Returns True on the 2nd snap of a double-snap."""
        t = time.monotonic() if now is None else now
        if self._snap1_time is not None and (t - self._snap1_time) > 0.85:
            self._snap1_time = None

        cfg = SENSITIVITY_PRESETS[self.sensitivity]
        x = frame.astype(np.float32, copy=False)
        rms = float(np.sqrt(np.mean(x * x)))
        peak = float(np.max(np.abs(x)))
        crest = peak / (rms + 1e-6)

        peak_thresh = max(cfg["min_peak"], self.noise_floor * cfg["peak_mult"])
        is_loud = (peak >= peak_thresh) or (
            self._in_impulse and rms >= max(cfg["min_peak"] * 0.22, self.noise_floor * 2.0)
        )

        if not self._in_impulse and not is_loud:
            if rms < peak_thresh * 0.45:
                self.noise_floor = 0.97 * self.noise_floor + 0.03 * max(30.0, rms)
            return False

        if is_loud:
            if not self._in_impulse:
                self._in_impulse = True
                self._impulse_invalid = False
                self._impulse_frames = 1
                self._impulse_max_peak = peak
                self._impulse_max_crest = crest
                self._impulse_best_frame = x.copy()
            else:
                self._impulse_frames += 1
                if peak > self._impulse_max_peak:
                    self._impulse_max_peak = peak
                    self._impulse_best_frame = x.copy()
                if crest > self._impulse_max_crest:
                    self._impulse_max_crest = crest
                if self._impulse_frames > 5:
                    # Sustained energy (> 100 ms) is speech/music, not a snap
                    self._impulse_invalid = True
                    if self._impulse_frames > 9:
                        self._snap1_time = None
            return False

        # Impulse just ended (quiet frame after loud burst)
        was_valid_len = not self._impulse_invalid and 1 <= self._impulse_frames <= 5
        best = self._impulse_best_frame
        max_crest = self._impulse_max_crest
        self._in_impulse = False
        self._impulse_invalid = False
        self._impulse_frames = 0
        self._impulse_best_frame = None

        if not was_valid_len or best is None or max_crest < cfg["crest_min"]:
            return False

        # Check spectral energy distribution: snaps concentrate in 1.5 - 6.8 kHz
        spec = np.abs(np.fft.rfft(best * _HANN_WIN)) ** 2
        low_e = float(np.sum(spec[_LOW_MASK]))
        high_e = float(np.sum(spec[_HIGH_MASK]))
        hf_ratio = high_e / (low_e + high_e + 1e-9)
        if hf_ratio < cfg["hf_ratio"]:
            return False

        if self._snap1_time is None:
            self._snap1_time = t
            return False

        dt = t - self._snap1_time
        if 0.11 <= dt <= 0.80:
            self._snap1_time = None
            return True
        if dt > 0.80:
            self._snap1_time = t
        return False


_vosk_model_lock = threading.Lock()
_vosk_model_cache: dict[str, Any] = {}


def get_vosk_model_dir(lang: str = "en-us") -> Path:
    meta = VOSK_MODELS.get(lang, VOSK_MODELS["en-us"])
    return MODELS_DIR / meta["name"]


def ensure_vosk_model(
    lang: str = "en-us",
    on_status: Callable[[str], None] | None = None,
) -> Path:
    """Ensure the small offline Vosk model exists locally, downloading it once if missing."""
    ensure_dirs()
    meta = VOSK_MODELS.get(lang, VOSK_MODELS["en-us"])
    target_dir = MODELS_DIR / meta["name"]
    if (target_dir / "conf").exists() or (target_dir / "am").exists():
        return target_dir

    import httpx

    if on_status:
        on_status(f"Downloading offline wake-phrase model ({meta['name']})...")
    tmp_zip = MODELS_DIR / f"{meta['name']}.zip.tmp"
    tmp_extract = MODELS_DIR / f".extract_{meta['name']}"
    try:
        with httpx.stream("GET", meta["url"], follow_redirects=True, timeout=60.0) as resp:
            resp.raise_for_status()
            with open(tmp_zip, "wb") as fh:
                for chunk in resp.iter_bytes(chunk_size=65536):
                    fh.write(chunk)
        if tmp_extract.exists():
            shutil.rmtree(tmp_extract, ignore_errors=True)
        with zipfile.ZipFile(tmp_zip, "r") as zf:
            extract_root = tmp_extract.resolve()
            for info in zf.infolist():
                dest = (extract_root / info.filename).resolve()
                if dest != extract_root and extract_root not in dest.parents:
                    raise RuntimeError(f"Unsafe zip entry path: {info.filename}")
            zf.extractall(tmp_extract)
        extracted_sub = tmp_extract / meta["name"]
        src = extracted_sub if extracted_sub.is_dir() else tmp_extract
        if target_dir.exists():
            shutil.rmtree(target_dir, ignore_errors=True)
        shutil.move(str(src), str(target_dir))
    finally:
        tmp_zip.unlink(missing_ok=True)
        shutil.rmtree(tmp_extract, ignore_errors=True)
    return target_dir


def load_vosk_model(lang: str = "en-us", on_status: Callable[[str], None] | None = None) -> Any:
    """Load and cache the Vosk model for the given language."""
    with _vosk_model_lock:
        if lang in _vosk_model_cache:
            return _vosk_model_cache[lang]
        import vosk

        vosk.SetLogLevel(-1)
        model_dir = ensure_vosk_model(lang, on_status=on_status)
        model = vosk.Model(str(model_dir))
        _vosk_model_cache[lang] = model
        return model


def validate_wake_phrase(phrase: str, lang: str = "en-us") -> dict[str, Any]:
    """Validate a custom wake phrase against the cached Vosk lexicon if available."""
    cleaned = re.sub(r"\s+", " ", (phrase or "").strip().lower())
    words = [w for w in re.findall(r"[a-z0-9']+", cleaned) if w]
    if not words:
        return {"ok": False, "phrase": "", "unknown": [], "message": "Enter at least one word."}

    model_dir = get_vosk_model_dir(lang)
    if not ((model_dir / "conf").exists() or (model_dir / "am").exists()):
        return {
            "ok": True,
            "phrase": " ".join(words),
            "unknown": [],
            "message": "Offline phrase model will download (~40 MB) when Wake mode starts.",
        }
    try:
        model = load_vosk_model(lang)
        unknown = [w for w in words if hasattr(model, "FindWord") and model.FindWord(w) < 0]
        if unknown:
            return {
                "ok": False,
                "phrase": " ".join(words),
                "unknown": unknown,
                "message": f"Word(s) not in offline dictionary: {', '.join(unknown)}. Try standard English words (e.g. 'desk glide').",
            }
        return {"ok": True, "phrase": " ".join(words), "unknown": [], "message": "Phrase ready."}
    except Exception as exc:
        return {"ok": False, "phrase": " ".join(words), "unknown": [], "message": str(exc)}


class PhraseWakeDetector:
    """Grammar-constrained offline Vosk wake-phrase detector."""

    def __init__(self, phrase: str, lang: str = "en-us", on_status: Callable[[str], None] | None = None) -> None:
        import vosk

        words = [w for w in re.findall(r"[a-z0-9']+", (phrase or "").lower()) if w]
        self.phrase = " ".join(words) or "hey glide"
        self._model = load_vosk_model(lang, on_status=on_status)
        grammar = json.dumps([self.phrase, "[unk]"])
        self._rec = vosk.KaldiRecognizer(self._model, SAMPLE_RATE, grammar)
        self._buf: list[bytes] = []

    def reset(self) -> None:
        self._buf.clear()
        try:
            self._rec.Reset()
        except Exception:
            pass

    def process(self, frame: np.ndarray) -> bool:
        """Feed a 20 ms int16 frame. Batches 100 ms chunks to Vosk and returns True on match."""
        self._buf.append(frame.astype(np.int16, copy=False).tobytes())
        if len(self._buf) < 5:
            return False
        chunk = b"".join(self._buf)
        self._buf.clear()
        matched_text = ""
        if self._rec.AcceptWaveform(chunk):
            res = json.loads(self._rec.Result() or "{}")
            matched_text = str(res.get("text") or "")
        else:
            res = json.loads(self._rec.PartialResult() or "{}")
            matched_text = str(res.get("partial") or "")
        if self.phrase in matched_text.lower():
            self.reset()
            return True
        return False


class WakeListener:
    """Background local wake listener (double-snap default or custom phrase) -> speech WAV capture."""

    def __init__(
        self,
        *,
        get_settings: Callable[[], Settings],
        on_command_wav: Callable[[bytes], None],
        on_event: Callable[[dict[str, Any]], None],
    ) -> None:
        self.get_settings = get_settings
        self.on_command_wav = on_command_wav
        self.on_event = on_event

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._stream: Any = None
        self._q: queue.Queue[np.ndarray] = queue.Queue(maxsize=150)

        self.active = False
        self._paused_reasons: set[str] = set()
        self._reload_requested = threading.Event()

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                self._reload_requested.set()
                return
            self._stop_event.clear()
            self._reload_requested.clear()
            self.active = True
            self._thread = threading.Thread(target=self._run, name="DeskGlideWake", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._stop_event.set()
            self.active = False
            t = self._thread
        if t and t.is_alive() and threading.current_thread() is not t:
            t.join(timeout=2.0)
        with self._lock:
            self._close_stream()
        self.on_event({"type": "wake_state", "active": False, "state": "off"})

    def pause(self, reason: str = "mic") -> None:
        with self._lock:
            self._paused_reasons.add(reason)
            self._close_stream()

    def resume(self, reason: str = "mic") -> None:
        with self._lock:
            self._paused_reasons.discard(reason)
            self._reload_requested.set()

    def reload_settings(self) -> None:
        self._reload_requested.set()

    def _open_stream(self) -> bool:
        if self._stream is not None:
            return True
        try:
            import sounddevice as sd

            def _cb(indata: np.ndarray, _frames: int, _t: Any, _status: Any) -> None:
                try:
                    self._q.put_nowait(indata[:, 0].copy())
                except queue.Full:
                    pass

            stream = sd.InputStream(
                samplerate=SAMPLE_RATE,
                channels=1,
                dtype="int16",
                blocksize=FRAME_SAMPLES,
                callback=_cb,
            )
            stream.start()
            self._stream = stream
            return True
        except Exception as exc:
            self._stream = None
            self.on_event({"type": "wake_state", "active": False, "state": "error", "message": f"Wake mic error: {exc}"})
            return False

    def _close_stream(self) -> None:
        stream = self._stream
        self._stream = None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        while not self._q.empty():
            try:
                self._q.get_nowait()
            except queue.Empty:
                break

    def _build_detector(self, settings: Settings) -> tuple[str, DoubleSnapDetector, PhraseWakeDetector | None]:
        snap_det = DoubleSnapDetector(sensitivity=settings.wake_sensitivity)
        if settings.wake_trigger == "phrase":
            try:
                phrase_det = PhraseWakeDetector(
                    phrase=settings.wake_phrase,
                    lang=settings.wake_model_lang,
                    on_status=lambda msg: self.on_event({"type": "wake_state", "active": True, "state": "loading", "message": msg}),
                )
                return "phrase", snap_det, phrase_det
            except Exception as exc:
                self.on_event(
                    {
                        "type": "wake_state",
                        "active": True,
                        "state": "error",
                        "message": f"Wake phrase setup failed ({exc}); falling back to Double Snap.",
                    }
                )
        return "double_snap", snap_det, None

    def _run(self) -> None:
        settings = self.get_settings()
        trigger_mode, snap_det, phrase_det = self._build_detector(settings)
        pre_roll: deque[np.ndarray] = deque(maxlen=60)  # 1.2 s pre-roll for phrase mode
        capturing = False
        captured: list[np.ndarray] = []
        capture_start = 0.0
        last_speech_time = 0.0
        has_speech = False
        last_emit_state = ""

        def _emit(state: str, msg: str = "") -> None:
            nonlocal last_emit_state
            if state != last_emit_state or msg:
                last_emit_state = state
                self.on_event({"type": "wake_state", "active": True, "state": state, "trigger": trigger_mode, "message": msg})

        try:
            while not self._stop_event.is_set():
                if self._reload_requested.is_set():
                    self._reload_requested.clear()
                    settings = self.get_settings()
                    trigger_mode, snap_det, phrase_det = self._build_detector(settings)
                    capturing = False
                    captured.clear()
                    pre_roll.clear()
                    last_emit_state = ""

                with self._lock:
                    paused = bool(self._paused_reasons)

                if paused:
                    capturing = False
                    captured.clear()
                    pre_roll.clear()
                    snap_det.reset()
                    if phrase_det:
                        phrase_det.reset()
                    _emit("paused")
                    time.sleep(0.15)
                    continue

                if self._stream is None:
                    if not self._open_stream():
                        time.sleep(2.0)
                        continue
                    _emit("armed")

                try:
                    frame = self._q.get(timeout=0.15)
                except queue.Empty:
                    if self._stream is not None and getattr(self._stream, "active", True) is False:
                        self._close_stream()
                    continue

                now = time.monotonic()

                if not capturing:
                    if is_speaking():
                        snap_det.reset()
                        if phrase_det:
                            phrase_det.reset()
                        pre_roll.clear()
                        continue

                    if trigger_mode == "phrase" and phrase_det is not None:
                        pre_roll.append(frame)
                        triggered = phrase_det.process(frame)
                    else:
                        triggered = snap_det.process(frame, now=now)

                    if triggered:
                        play_wake_chime()
                        capturing = True
                        captured = list(pre_roll) if trigger_mode == "phrase" else []
                        pre_roll.clear()
                        capture_start = now
                        last_speech_time = now
                        has_speech = False
                        _emit("listening", "Listening..." if trigger_mode == "phrase" else "Snap detected — listening...")
                    continue

                # CAPTURING spoken command until silence timeout
                captured.append(frame)
                x = frame.astype(np.float32, copy=False)
                rms = float(np.sqrt(np.mean(x * x)))
                peak = float(np.max(np.abs(x)))
                speech_thresh = max(160.0, snap_det.noise_floor * 2.2)
                peak_thresh = max(650.0, snap_det.noise_floor * 5.0)
                # Ignore initial 0.16s so the chime itself isn't counted as speech
                if (now - capture_start) >= 0.16 and (rms >= speech_thresh or peak >= peak_thresh):
                    has_speech = True
                    last_speech_time = now

                silence_s = max(0.5, float(settings.wake_silence_seconds or 1.4))
                done_speaking = has_speech and (now - last_speech_time) >= silence_s
                no_speech_timeout = not has_speech and (now - capture_start) >= 4.0
                max_len_timeout = (now - capture_start) >= 12.0

                if done_speaking or no_speech_timeout or max_len_timeout:
                    wav = frames_to_wav(captured) if (has_speech and len(captured) >= 18) else b""
                    capturing = False
                    captured = []
                    snap_det.reset()
                    if phrase_det:
                        phrase_det.reset()
                    _emit("armed")
                    if wav:
                        threading.Thread(target=self.on_command_wav, args=(wav,), daemon=True).start()
        finally:
            self._close_stream()
            self.active = False
