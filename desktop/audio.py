"""Audio output player and microphone device enumeration (PortAudio / sounddevice)."""
from __future__ import annotations

import collections
import threading

import numpy as np
import sounddevice as sd


class PcmPlayer:
    """Gapless, interruptible playback of int16 mono PCM chunks via a callback stream."""

    def __init__(self, samplerate: int = 22050) -> None:
        self.samplerate = int(samplerate)
        self._lock = threading.Lock()
        self._chunks: collections.deque[np.ndarray] = collections.deque()
        self._current = np.zeros(0, dtype=np.int16)
        self._offset = 0
        self._paused = False
        self._stream: sd.OutputStream | None = None
        self.error: str | None = None

    def start(self) -> None:
        if self._stream is not None:
            return
        try:
            self._stream = sd.OutputStream(
                samplerate=self.samplerate, channels=1, dtype="int16",
                callback=self._callback, blocksize=0, latency="low",
            )
            self._stream.start()
        except Exception as exc:  # leave the rest of the app usable for text-only work
            self.error = f"{type(exc).__name__}: {exc}"
            self._stream = None

    def _callback(self, outdata, frames, time_info, status) -> None:  # PortAudio thread
        out = outdata[:, 0]
        with self._lock:
            if self._paused:
                out[:] = 0
                return
        filled = 0
        with self._lock:
            while filled < frames:
                if self._offset >= len(self._current):
                    if not self._chunks:
                        break
                    self._current = self._chunks.popleft()
                    self._offset = 0
                n = min(frames - filled, len(self._current) - self._offset)
                out[filled:filled + n] = self._current[self._offset:self._offset + n]
                self._offset += n
                filled += n
        if filled < frames:
            out[filled:] = 0

    def enqueue(self, pcm_bytes: bytes) -> None:
        if not pcm_bytes:
            return
        arr = np.frombuffer(pcm_bytes, dtype="<i2").copy()
        with self._lock:
            self._chunks.append(arr)

    def clear(self) -> None:
        with self._lock:
            self._chunks.clear()
            self._current = np.zeros(0, dtype=np.int16)
            self._offset = 0
            self._paused = False

    def pause(self) -> None:
        """Silence output immediately without dropping queued/current audio."""
        with self._lock:
            self._paused = True

    def resume(self) -> None:
        with self._lock:
            self._paused = False

    def paused(self) -> bool:
        with self._lock:
            return self._paused

    def is_playing(self) -> bool:
        with self._lock:
            return self._offset < len(self._current) or bool(self._chunks)

    def stop(self) -> None:
        self.clear()
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None


def list_mic_devices() -> list[dict]:
    """Return usable capture devices, preferring MME (most compatible with 16 kHz)."""
    devices = sd.query_devices()
    apis = sd.query_hostapis()
    out: list[dict] = []
    for i, d in enumerate(devices):
        if d.get("max_input_channels", 0) <= 0:
            continue
        api = apis[d["hostapi"]]["name"]
        if api != "MME":
            continue
        name = d["name"]
        if "Microsoft 声音映射器" in name or "主声音捕获" in name:
            continue
        out.append({"index": i, "name": name, "hostapi": api})
    if not out:
        for i, d in enumerate(devices):
            if d.get("max_input_channels", 0) > 0:
                out.append({"index": i, "name": d["name"], "hostapi": apis[d["hostapi"]]["name"]})
    return out
