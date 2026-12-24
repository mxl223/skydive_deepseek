"""Benchmark local streaming + offline ASR against a WAV and its reference text.

Usage: python scripts/bench_asr.py path/to/audio.wav "参考文本"
"""
from __future__ import annotations

import sys
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.asr import LocalASR  # noqa: E402


def read_wav_16k(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        assert w.getnchannels() == 1 and w.getsampwidth() == 2, "expects mono int16 wav"
        sr = w.getframerate()
        x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
    if sr != 16000:
        n = int(len(x) * 16000 / sr)
        x = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)
    return x


def normalize(text: str) -> str:
    import re
    return re.sub(r"[\s，。！？、；：,.!?;:\"'“”‘’（）()\-—…]", "", text).lower()


def cer(ref: str, hyp: str) -> float:
    a, b = normalize(ref), normalize(hyp)
    if not a:
        return 0.0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
        prev = cur
    return prev[-1] / len(a)


def main() -> None:
    wav = Path(sys.argv[1])
    ref = sys.argv[2] if len(sys.argv) > 2 else ""
    x = read_wav_16k(wav)
    pcm = (np.clip(x, -1, 1) * 32767).astype("<i2").tobytes()
    t0 = time.perf_counter()
    asr = LocalASR()
    print(f"load: {(time.perf_counter() - t0) * 1000:.0f} ms | online={asr.online_dir.name if asr.online_dir else None} | offline={asr.offline_dir.name if asr.offline_dir else None}")
    # Streaming simulation: feed 3*20ms blocks and decode, record partial text.
    st = asr.new_state()
    step = 960 * 2
    t1 = time.perf_counter()
    partial = ""
    for off in range(0, len(pcm), step):
        partial = asr.accept_pcm(st, pcm[off:off + step])
    partial = asr.finish_stream(st)
    online_ms = (time.perf_counter() - t1) * 1000
    print(f"\n[online final] ({online_ms:.0f} ms for {len(x) / 16000:.2f}s audio)\n  {partial}")
    if ref:
        print(f"  CER(online) = {cer(ref, partial) * 100:.1f}%")
    t2 = time.perf_counter()
    off = asr.decode_final(pcm)
    off_ms = (time.perf_counter() - t2) * 1000
    print(f"\n[offline final] ({off_ms:.0f} ms)\n  {off}")
    if ref:
        print(f"  CER(offline) = {cer(ref, off) * 100:.1f}%")
        print(f"\n[reference]\n  {ref}")


if __name__ == "__main__":
    main()
