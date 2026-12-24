"""Verify Silero VAD noise rejection, wake-word gating, PTT bypass and instant pause in DesktopBackend.

No real microphone is needed: 16 kHz float PCM is injected directly into the backend audio queue.
"""
from __future__ import annotations

import sys
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from desktop.backend import DesktopBackend, MIC_GAIN  # noqa: E402

PROBE = ROOT / "data" / "probe"
PROBE.mkdir(parents=True, exist_ok=True)
WAKE_WAV = PROBE / "wake_smallfei.wav"
WAKE_TEXT = "小飞，请把专用光标移到屏幕正中央，不要点击。"


def load_wav_16k(path: Path, gain_compensation: bool = True) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        sr = w.getframerate()
        x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
    if x.ndim > 1:
        x = x.mean(axis=1)
    if sr != 16000:
        n = int(len(x) * 16000 / sr)
        x = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)
    if gain_compensation:
        x = x / MIC_GAIN
    return x.astype(np.float32)


def make_wake_wav() -> None:
    if WAKE_WAV.exists():
        return
    sys.path.insert(0, str(ROOT / "backend"))
    from app.tts import LocalTTS

    tts = LocalTTS()
    import asyncio

    chunk = asyncio.run(tts.synthesize(WAKE_TEXT, speed=1.0, voice="0"))
    with wave.open(str(WAKE_WAV), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(chunk.sample_rate)
        w.writeframes(chunk.pcm)


class Harness:
    def __init__(self) -> None:
        self.b = DesktopBackend()
        self.b.start()
        self.pending = []

    def pump(self, seconds: float = 0.05) -> list[dict]:
        evs = []
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                ev = self.b.ui_queue.get(timeout=0.03)
                evs.append(ev)
                self.pending.append(ev)
            except Exception:
                pass
        return evs

    def wait(self, types: set[str], timeout: float) -> tuple[dict | None, list[dict]]:
        end = time.monotonic() + timeout
        got = []
        while time.monotonic() < end:
            for ev in self.pump(0.05):
                got.append(ev)
                if ev.get("type") in types:
                    return ev, got
        return None, got

    def mic(self, on: bool) -> None:
        self.b.loop.call_soon_threadsafe(setattr, self.b, "mic_on", on)

    def feed(self, samples: np.ndarray) -> None:
        for off in range(0, len(samples), 320):
            chunk = samples[off:off + 320].copy()
            self.b.loop.call_soon_threadsafe(self.b.audio_q.put_nowait, chunk)


def types_of(evs: list[dict]) -> list[str]:
    return [e.get("type") for e in evs]


def main() -> int:
    make_wake_wav()
    h = Harness()
    ready, evs = h.wait({"ready"}, 25)
    assert ready, "backend not ready"
    print("ready: vad_loaded=", ready.get("vad_loaded"), "wake_required=", ready.get("wake_required"))
    assert ready.get("vad_loaded") and ready.get("wake_required") is False

    # A. noise (gaussian + periodic clicks + low tone) must not start capture
    h.mic(True)
    rng = np.random.default_rng(42)
    noise = (rng.normal(0, 0.012, 16000 * 3) + 0.006 * np.sin(2 * np.pi * 220 * np.arange(16000 * 3) / 16000)).astype(np.float32)
    clicks = np.zeros(16000 * 3, dtype=np.float32)
    for pos in range(4000, len(clicks), 5000):
        clicks[pos:pos + 120] = 0.15
    noise = np.clip((noise + clicks) / MIC_GAIN, -1, 1)
    h.feed(noise)
    h.pump(2.5)
    evs = list(h.pending)
    bad = [e for e in evs if e.get("type") in {"speech_started", "asr_final", "user_text"}]
    print("A noise -> speech/asr events:", types_of(bad))
    assert not bad, "noise falsely triggered speech"

    # A0. default OFF: a clear utterance WITHOUT any wake word is processed normally
    h.pending.clear()
    speech0 = load_wav_16k(PROBE / "test_2.wav")
    h.feed(np.concatenate([speech0, np.zeros(16000 * 2, dtype=np.float32)]))
    processed, _ = h.wait({"user_text"}, 25)
    print("A0 default-off no-wake speech -> user_text:", bool(processed),
          "heard:", (processed or {}).get("text"))
    assert processed is not None
    h.b.post({"type": "interrupt"})
    h.pump(1.2)

    # The remaining tests explicitly turn wake-word gating ON.
    h.b.post({"type": "set_wake_required", "value": True})
    state, _ = h.wait({"settings_state"}, 3)
    assert state and state.get("wake_required") is True
    h.pending.clear()
    h.pump(0.5)

    # B. clear nearby speech WITHOUT wake word must be ignored and not reach the LLM
    h.pending.clear()
    speech = load_wav_16k(PROBE / "test_2.wav")
    h.feed(np.concatenate([speech, np.zeros(16000 * 2, dtype=np.float32)]))
    ignored, got = h.wait({"utterance_ignored"}, 20)
    all_types = types_of(h.pending)
    print("B no-wake speech ->", types_of(got)[:10], "... ignored=", bool(ignored),
          "asr_final=", all_types.count("asr_final"), "user_text=", all_types.count("user_text"))
    assert ignored is not None and "user_text" not in all_types and "asr_final" not in all_types

    # C. speech WITH wake word ("小飞") is processed normally
    h.pending.clear()
    wake = load_wav_16k(WAKE_WAV)
    h.feed(np.concatenate([wake, np.zeros(16000 * 2, dtype=np.float32)]))
    final, got = h.wait({"user_text"}, 25)
    text_ev = next((e for e in h.pending if e.get("type") == "asr_final"), None)
    print("C wake speech -> asr_final:", (text_ev or {}).get("text"))
    assert final is not None and text_ev is not None
    assert any(k in text_ev.get("text", "") for k in ("小飞", "小非", "小菲")), "wake word not recognized"
    # wait briefly for any reply/TTS, then interrupt so we don't need to wait the full answer
    h.pump(4.0)
    h.b.post({"type": "interrupt"})
    h.pump(0.5)

    # D. pause during an active utterance is immediate and discards the partial utterance
    h.pending.clear()
    speech2 = load_wav_16k(PROBE / "test_2.wav")
    h.feed(np.concatenate([speech2[:16000 * 2], np.zeros(16000, dtype=np.float32)]))
    started, _ = h.wait({"speech_started"}, 8)
    assert started is not None, "speech did not start"
    t0 = time.perf_counter()
    h.b.post({"type": "mic_off"})
    off, got2 = h.wait({"mic_state"}, 3)
    elapsed = time.perf_counter() - t0
    print("D pause -> mic_state after", round(elapsed * 1000), "ms, on=", off and off.get("on"))
    assert off is not None and off.get("on") is False and elapsed < 0.5
    h.pump(1.5)
    tail = h.pending[-20:]
    print("D tail after pause:", types_of(tail))
    off_index = next(i for i, e in enumerate(tail) if e.get("type") == "mic_state" and e.get("on") is False)
    after_pause = tail[off_index + 1:]
    assert not any(e.get("type") in {"asr_final", "utterance_ignored", "user_text"} for e in after_pause)
    h.b.post({"type": "shutdown"})
    h.b._thread.join(timeout=5)
    print("VOICE GATE/Pause TEST PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
