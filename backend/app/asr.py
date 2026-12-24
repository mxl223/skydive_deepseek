"""Local Chinese streaming ASR (sherpa-onnx / Zipformer + Paraformer final pass)."""
from __future__ import annotations

import io
import os
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .config import settings


def pcm16_to_float32(pcm: bytes) -> np.ndarray:
    if not pcm:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0


def pcm16_to_wav(pcm: bytes, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm)
    return buf.getvalue()


def _pick(directory: Path, patterns: list[str]) -> str | None:
    for pattern in patterns:
        matches = sorted(directory.glob(pattern))
        if matches:
            return str(matches[0])
    return None


def _iter_model_dirs(root: Path) -> list[Path]:
    if not root.exists():
        return []
    return sorted([root] + [p for p in root.iterdir() if p.is_dir()])


@dataclass
class DecodeState:
    stream: object
    pcm: bytearray = field(default_factory=bytearray)
    last_text: str = ""
    last_decode_at: float = 0.0
    started_at: float = field(default_factory=time.perf_counter)


class LocalASR:
    """Streaming partials from Zipformer transducer; accuracy pass from Paraformer."""

    def __init__(self, models_root: Path | None = None) -> None:
        import sherpa_onnx

        self._sherpa = sherpa_onnx
        self.models_root = models_root or (settings.models_dir / "asr")
        self.num_threads = max(2, min(6, (os.cpu_count() or 4) - 2))
        self.online = None
        self.offline = None
        self.online_dir: Path | None = None
        self.offline_dir: Path | None = None
        self._load_online()
        self._load_offline()
        if self.online is None and self.offline is None:
            raise RuntimeError(f"没有在 {self.models_root} 找到任何本地 ASR 模型")

    def _load_online(self) -> None:
        root = self.models_root
        for d in _iter_model_dirs(root):
            if not (d / "tokens.txt").exists():
                continue
            encoder = _pick(d, ["encoder*.onnx", "encoder*.int8.onnx"])
            decoder = _pick(d, ["decoder*.onnx"])
            joiner = _pick(d, ["joiner*.onnx"])
            if not (encoder and decoder and joiner):
                continue
            try:
                self.online = self._sherpa.OnlineRecognizer.from_transducer(
                    tokens=str(d / "tokens.txt"),
                    encoder=encoder,
                    decoder=decoder,
                    joiner=joiner,
                    num_threads=self.num_threads,
                    sample_rate=16000,
                    feature_dim=80,
                    enable_endpoint_detection=True,
                    rule1_min_trailing_silence=2.4,
                    rule2_min_trailing_silence=1.2,
                    rule3_min_utterance_length=20.0,
                    decoding_method="greedy_search",
                    provider="cpu",
                )
                self.online_dir = d
                return
            except Exception:
                self.online = None

    def _load_offline(self) -> None:
        root = self.models_root
        for d in _iter_model_dirs(root):
            if not (d / "tokens.txt").exists():
                continue
            if d == self.online_dir:
                continue
            model = _pick(d, ["model.int8.onnx", "model*.onnx", "paraformer*.onnx"])
            if not model:
                continue
            try:
                self.offline = self._sherpa.OfflineRecognizer.from_paraformer(
                    paraformer=model,
                    tokens=str(d / "tokens.txt"),
                    num_threads=self.num_threads,
                    sample_rate=16000,
                    feature_dim=80,
                    decoding_method="greedy_search",
                    provider="cpu",
                )
                self.offline_dir = d
                return
            except Exception:
                self.offline = None

    def new_state(self) -> DecodeState:
        if self.online is None:
            raise RuntimeError("流式 ASR 模型未加载")
        return DecodeState(stream=self.online.create_stream())

    def accept_pcm(self, state: DecodeState, pcm: bytes) -> str:
        if not pcm:
            return state.last_text
        state.pcm.extend(pcm)
        samples = pcm16_to_float32(pcm)
        state.stream.accept_waveform(16000, samples)
        # Decode only when there is enough new audio; keeps CPU usage low.
        while self.online.is_ready(state.stream):
            self.online.decode_stream(state.stream)
        text = self.online.get_result(state.stream).strip()
        state.last_text = text
        state.last_decode_at = time.perf_counter()
        return text

    def finish_stream(self, state: DecodeState) -> str:
        state.stream.accept_waveform(16000, np.zeros(8000, dtype=np.float32))  # 0.5s tail padding
        state.stream.input_finished()
        while self.online.is_ready(state.stream):
            self.online.decode_stream(state.stream)
        text = self.online.get_result(state.stream).strip()
        if text:
            state.last_text = text
        return state.last_text

    def decode_final(self, pcm: bytes) -> str:
        """Highest-accuracy local result for a complete utterance."""
        if not pcm:
            return ""
        samples = pcm16_to_float32(pcm)
        if self.offline is None:
            return ""
        try:
            stream = self.offline.create_stream()
            stream.accept_waveform(16000, samples)
            self.offline.decode_stream(stream)
            return stream.result.text.strip()
        except Exception:
            return ""
