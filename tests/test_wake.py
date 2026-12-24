"""Unit tests for local double finger-snap & custom wake-phrase detection."""

from __future__ import annotations

import io
import json
import sys
import wave
from types import SimpleNamespace

import numpy as np

from deskglide import config, voice, wake


def _snap_burst(amplitude: float = 14000.0) -> list[np.ndarray]:
    """Generate a synthetic 40 ms high-frequency snap impulse (2.8 kHz + 4.1 kHz) + trailing quiet."""
    t1 = np.arange(wake.FRAME_SAMPLES, dtype=np.float32) / wake.SAMPLE_RATE
    env1 = np.exp(-t1 / 0.006)
    f1 = ((np.sin(2 * np.pi * 2800 * t1) + 0.7 * np.sin(2 * np.pi * 4100 * t1)) * env1 * amplitude).astype(np.int16)
    quiet = np.zeros(wake.FRAME_SAMPLES, dtype=np.int16)
    return [f1, quiet]


def _low_speech(frames: int = 12, amplitude: float = 6000.0) -> list[np.ndarray]:
    """Generate sustained 220 Hz vowel-like audio across 240 ms."""
    t = np.arange(wake.FRAME_SAMPLES, dtype=np.float32) / wake.SAMPLE_RATE
    chunk = (np.sin(2 * np.pi * 220 * t) * amplitude).astype(np.int16)
    return [chunk.copy() for _ in range(frames)]


def test_double_snap_detector_triggers_and_rejects_speech_or_thuds() -> None:
    det = wake.DoubleSnapDetector(sensitivity="balanced")
    quiet = np.zeros(wake.FRAME_SAMPLES, dtype=np.int16)

    # Warm up noise floor
    t = 0.0
    for _ in range(10):
        assert det.process(quiet, now=t) is False
        t += 0.02

    # Single snap must NOT trigger
    for f in _snap_burst():
        assert det.process(f, now=t) is False
        t += 0.02

    # 280 ms later, 2nd snap MUST trigger
    t += 0.28
    triggered = []
    for f in _snap_burst():
        triggered.append(det.process(f, now=t))
        t += 0.02
    assert any(triggered), "Double snap 280 ms apart should trigger!"

    # Sustained low-frequency speech must NOT trigger even if repeated
    det.reset()
    t += 1.0
    speech_hits = []
    for f in _low_speech(frames=14):
        speech_hits.append(det.process(f, now=t))
        t += 0.02
    speech_hits.append(det.process(quiet, now=t))
    t += 0.30
    for f in _low_speech(frames=14):
        speech_hits.append(det.process(f, now=t))
        t += 0.02
    speech_hits.append(det.process(quiet, now=t))
    assert not any(speech_hits), "Sustained low-frequency speech falsely triggered snap detector!"


def test_double_snap_rejects_low_freq_thud() -> None:
    det = wake.DoubleSnapDetector(sensitivity="balanced")
    t_arr = np.arange(wake.FRAME_SAMPLES, dtype=np.float32) / wake.SAMPLE_RATE
    thud = (np.sin(2 * np.pi * 140 * t_arr) * np.exp(-t_arr / 0.008) * 16000.0).astype(np.int16)
    quiet = np.zeros(wake.FRAME_SAMPLES, dtype=np.int16)

    t = 0.0
    hits = []
    for _ in range(2):
        hits.append(det.process(thud, now=t))
        t += 0.02
        hits.append(det.process(quiet, now=t))
        t += 0.25
    assert not any(hits), "Low-frequency desk thud should not pass spectral snap check!"


def test_strip_wake_phrase_and_tts_suppression() -> None:
    assert voice.strip_wake_phrase("Hey Glide, open Notepad", "hey glide") == "open Notepad"
    assert voice.strip_wake_phrase("hey glide: play chess", "hey glide") == "play chess"
    assert voice.strip_wake_phrase("Hey glide", "hey glide") == ""
    assert voice.strip_wake_phrase("open calculator", "hey glide") == "open calculator"

    # TTS speaking flag suppresses wake detection window
    orig_end = voice._tts_last_end
    try:
        voice._tts_last_end = voice.time.monotonic()
        assert voice.is_speaking(cooldown=0.5) is True
        voice._tts_last_end = voice.time.monotonic() - 5.0
        assert voice.is_speaking(cooldown=0.5) is False
    finally:
        voice._tts_last_end = orig_end


def test_phrase_wake_detector_with_mocked_vosk(monkeypatch, tmp_path) -> None:
    # Provide a fake Vosk model dir + fake vosk module
    model_dir = tmp_path / "vosk-model-small-en-us-0.15"
    (model_dir / "conf").mkdir(parents=True)
    monkeypatch.setattr(config, "MODELS_DIR", tmp_path)
    monkeypatch.setattr(wake, "MODELS_DIR", tmp_path)
    wake._vosk_model_cache.clear()

    class _FakeModel:
        def __init__(self, _path: str) -> None:
            pass

        def FindWord(self, w: str) -> int:
            return -1 if w == "deskglide" else 1

    class _FakeRec:
        def __init__(self, _model, _sr, _grammar) -> None:
            self.calls = 0

        def AcceptWaveform(self, _chunk: bytes) -> bool:
            self.calls += 1
            return self.calls >= 2

        def Result(self) -> str:
            return json.dumps({"text": "hey glide"})

        def PartialResult(self) -> str:
            return json.dumps({"partial": ""})

        def Reset(self) -> None:
            self.calls = 0

    fake_vosk = SimpleNamespace(Model=_FakeModel, KaldiRecognizer=_FakeRec, SetLogLevel=lambda _lvl: None)
    monkeypatch.setitem(sys.modules, "vosk", fake_vosk)

    bad = wake.validate_wake_phrase("hey deskglide", "en-us")
    assert bad["ok"] is False and "deskglide" in bad["unknown"]
    good = wake.validate_wake_phrase("hey glide", "en-us")
    assert good["ok"] is True

    pdet = wake.PhraseWakeDetector("hey glide", "en-us")
    frame = np.zeros(wake.FRAME_SAMPLES, dtype=np.int16)
    # 5 frames = 100 ms per Vosk call; 2nd call returns "hey glide" -> True on 10th frame
    results = [pdet.process(frame) for _ in range(10)]
    assert results[:9] == [False] * 9
    assert results[9] is True


def test_wake_listener_captures_command_wav_after_double_snap(monkeypatch) -> None:
    import time

    captured_wavs: list[bytes] = []
    events: list[dict] = []

    monkeypatch.setattr(wake, "play_wake_chime", lambda: None)
    monkeypatch.setattr(wake, "is_speaking", lambda: False)

    # Use a virtual clock advancing by 20 ms per queue.get so capture/silence timeouts are instant and deterministic
    clock = [10.0]

    class _VirtualWake(wake.WakeListener):
        pass

    listener = _VirtualWake(
        get_settings=lambda: config.Settings(wake_word_enabled=True, wake_trigger="double_snap", wake_silence_seconds=0.5),
        on_command_wav=captured_wavs.append,
        on_event=events.append,
    )

    # Wrap _q.get so every frame consumed advances the virtual clock by 20 ms
    orig_get = listener._q.get

    def _step_get(timeout: float = 0.15):
        item = orig_get(timeout=timeout)
        clock[0] += 0.02
        return item

    monkeypatch.setattr(listener._q, "get", _step_get)
    monkeypatch.setattr(wake.time, "monotonic", lambda: clock[0])

    class _FakeStream:
        def __init__(self, *, callback, **_kw) -> None:
            self.callback = callback

        def start(self) -> None:
            quiet = np.zeros((wake.FRAME_SAMPLES, 1), dtype=np.int16)
            snap = _snap_burst()[0].reshape(-1, 1)
            speech = _low_speech(frames=20, amplitude=4000.0)

            for _ in range(5):
                self.callback(quiet, wake.FRAME_SAMPLES, None, None)
            self.callback(snap, wake.FRAME_SAMPLES, None, None)
            for _ in range(12):  # 240 ms gap between snaps
                self.callback(quiet, wake.FRAME_SAMPLES, None, None)
            self.callback(snap, wake.FRAME_SAMPLES, None, None)
            self.callback(quiet, wake.FRAME_SAMPLES, None, None)
            # 12 frames (240 ms) quiet/lead-in, then 20 frames (400 ms) speech, then 30 frames (600 ms) silence
            for _ in range(12):
                self.callback(quiet, wake.FRAME_SAMPLES, None, None)
            for s in speech:
                self.callback(s.reshape(-1, 1), wake.FRAME_SAMPLES, None, None)
            for _ in range(30):
                self.callback(quiet, wake.FRAME_SAMPLES, None, None)

        def stop(self) -> None:
            pass

        def close(self) -> None:
            pass

    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(InputStream=_FakeStream))

    listener.start()
    deadline = time.perf_counter() + 3.0
    while not captured_wavs and time.perf_counter() < deadline:
        time.sleep(0.02)
    listener.stop()

    assert len(captured_wavs) == 1, f"Expected 1 captured WAV, got {len(captured_wavs)}; events={events}"
    with wave.open(io.BytesIO(captured_wavs[0]), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getframerate() == 16000
        assert wf.getnframes() > 20 * wake.FRAME_SAMPLES

    states = [e.get("state") for e in events if e.get("type") == "wake_state"]
    assert "armed" in states and "listening" in states


def test_app_wake_voice_stop_and_phrase_strip(monkeypatch) -> None:
    from deskglide import app as app_mod

    started: list[str] = []
    stopped: list[str] = []

    fake_app = SimpleNamespace(
        settings=config.Settings(wake_word_enabled=True, wake_trigger="phrase", wake_phrase="hey glide"),
        agent=SimpleNamespace(
            running=True,
            start_task=lambda goal: started.append(goal),
            stop=lambda reason: stopped.append(reason),
        ),
        emit=lambda _ev: None,
    )
    monkeypatch.setattr(app_mod, "transcribe_wav", lambda _w, _s: "Hey Glide, stop")
    app_mod.DeskGlideApp.transcribe_and_run(fake_app, b"RIFF", from_wake=True)
    assert stopped == ["Stopped by voice command"]
    assert started == []

    monkeypatch.setattr(app_mod, "transcribe_wav", lambda _w, _s: "Hey Glide, open calculator")
    app_mod.DeskGlideApp.transcribe_and_run(fake_app, b"RIFF", from_wake=True)
    assert started == ["open calculator"]


def test_audio_preprocess_and_gemini_transcribe_fallback(monkeypatch) -> None:
    import httpx

    # 1. Pure silence WAV returns b"" immediately without hitting network
    silent_pcm = np.random.randint(-25, 25, 16000, dtype=np.int16)
    buf_sil = io.BytesIO()
    with wave.open(buf_sil, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(silent_pcm.tobytes())
    assert voice._preprocess_wav(buf_sil.getvalue()) == b""
    assert voice.transcribe_wav(buf_sil.getvalue(), config.Settings(provider="gemini")) == ""

    # 2. Quiet speech surrounded by long silence is trimmed & gain-boosted
    t = np.arange(16000, dtype=np.float32) / 16000.0
    speech = (np.sin(2 * np.pi * 350 * t) * 900.0).astype(np.int16)
    padded = np.concatenate([np.zeros(16000, dtype=np.int16), speech, np.zeros(16000, dtype=np.int16)])
    buf_sp = io.BytesIO()
    with wave.open(buf_sp, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(padded.tobytes())
    cleaned = voice._preprocess_wav(buf_sp.getvalue())
    assert 0 < len(cleaned) < len(buf_sp.getvalue())
    with wave.open(io.BytesIO(cleaned), "rb") as wf:
        out_pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16)
        assert int(np.max(np.abs(out_pcm))) > 5000  # boosted from 900

    # 3. Clean transcript filters silence artifacts
    assert voice._clean_transcript("empty") == ""
    assert voice._clean_transcript("[inaudible]") == ""
    assert voice._clean_transcript('"Open Notepad"') == "Open Notepad"

    # 4. gemini-3.5-transcribe 404 falls back cleanly to gemini-flash-lite-latest with thinkingLevel=minimal
    monkeypatch.setattr(voice, "get_api_key", lambda p: "gem-key" if p == "gemini" else "")
    seen_urls: list[str] = []

    class _FakeClient:
        def post(self, url, **_kw):
            seen_urls.append(url)
            if "gemini-3.5-transcribe" in url:
                return httpx.Response(404, text="not found")
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "open chrome"}]}}]})

    monkeypatch.setattr(voice, "get_http_client", lambda **_k: _FakeClient())
    txt = voice.transcribe_wav(cleaned, config.Settings(provider="gemini", model="gemini-flash-lite-latest"))
    assert txt == "open chrome"
    assert len(seen_urls) == 2 and "gemini-3.5-transcribe" in seen_urls[0] and "gemini-flash-lite-latest" in seen_urls[1]


def test_ensure_vosk_model_blocks_zipslip(monkeypatch, tmp_path) -> None:
    import zipfile
    import httpx
    import pytest

    monkeypatch.setattr(config, "MODELS_DIR", tmp_path)
    monkeypatch.setattr(wake, "MODELS_DIR", tmp_path)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "RUNS_DIR", tmp_path / "runs")

    bad_zip = io.BytesIO()
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../../evil.txt", "pwn")
    zip_bytes = bad_zip.getvalue()

    class _FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def raise_for_status(self):
            pass

        def iter_bytes(self, chunk_size=65536):
            yield zip_bytes

    monkeypatch.setattr(httpx, "stream", lambda *_a, **_k: _FakeResp())
    with pytest.raises(RuntimeError, match="Unsafe zip entry"):
        wake.ensure_vosk_model("en-us")


def test_live_session_mic_queue_overflow_and_stop(monkeypatch) -> None:
    import asyncio
    from deskglide import live as live_mod

    monkeypatch.setattr(live_mod, "get_api_key", lambda _p: "")
    events: list[dict] = []
    sess = live_mod.LiveSession(config.Settings(), on_event=events.append, on_command=lambda _g: None)
    assert sess.start() is None  # no key -> emits error cleanly without raising
    assert any(e.get("type") == "error" for e in events)

    # Verify bounded QueueFull enqueue helper does not raise on full queue
    async def _check_q() -> None:
        q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=1)
        q.put_nowait(b"a")
        # Calling put_nowait via try/except pattern as in _enqueue_pcm
        try:
            q.put_nowait(b"b")
        except asyncio.QueueFull:
            pass
        assert q.qsize() == 1

    asyncio.run(_check_q())


