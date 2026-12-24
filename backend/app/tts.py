"""Low-latency local Chinese TTS via sherpa-onnx (VITS/Piper)."""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .config import settings


@dataclass
class AudioChunk:
    pcm: bytes
    sample_rate: int
    elapsed_ms: int = 0


def _find_tts_dir(root: Path) -> Path:
    if not root.exists():
        raise FileNotFoundError(f"TTS 模型目录不存在：{root}")
    for d in sorted([root] + [p for p in root.iterdir() if p.is_dir()]):
        if not (d / "tokens.txt").exists():
            continue
        if any(d.glob("*.onnx")):
            return d
    raise FileNotFoundError(f"在 {root} 没有找到包含 tokens.txt 和 *.onnx 的 TTS 模型")


class LocalTTS:
    def __init__(self, model_dir: Path | str | None = None, num_threads: int = 4) -> None:
        import sherpa_onnx

        self._sherpa = sherpa_onnx
        self.model_dir = Path(model_dir) if model_dir else _find_tts_dir(settings.models_dir / "tts")
        self.sample_rate = 0
        self._lock = asyncio.Lock()
        self._tts = self._load(num_threads)
        self.sample_rate = int(self._tts.sample_rate)

    def _load(self, num_threads: int):
        d = self.model_dir
        sherpa = self._sherpa
        model = None
        # Prefer int8 model, then fp16/fp32 variants.
        for pattern in ["*int8*.onnx", "*.onnx"]:
            matches = sorted(d.glob(pattern))
            if matches:
                model = str(matches[0])
                break
        if not model:
            raise FileNotFoundError(f"{d} 中缺少 onnx 模型")
        tokens = str(d / "tokens.txt")
        lexicon = str(d / "lexicon.txt") if (d / "lexicon.txt").exists() else ""
        data_dir = str(d / "espeak-ng-data") if (d / "espeak-ng-data").exists() else ""
        # Kokoro models carry voices.bin; VITS ones do not.
        if (d / "voices.bin").exists() or (d / "voices.txt").exists():
            voices = str(d / "voices.bin") if (d / "voices.bin").exists() else str(d / "voices.txt")
            config = sherpa.OfflineTtsConfig(
                model=sherpa.OfflineTtsModelConfig(
                    kokoro=sherpa.OfflineTtsKokoroModelConfig(
                        model=model, voices=voices, tokens=tokens, data_dir=data_dir,
                        lexicon=lexicon, lang="",
                    ),
                    num_threads=num_threads,
                    provider="cpu",
                ),
                rule_fsts="",
                max_num_sentences=1,
            )
        else:
            config = sherpa.OfflineTtsConfig(
                model=sherpa.OfflineTtsModelConfig(
                    vits=sherpa.OfflineTtsVitsModelConfig(
                        model=model, lexicon=lexicon, tokens=tokens, data_dir=data_dir,
                    ),
                    num_threads=num_threads,
                    provider="cpu",
                ),
                rule_fsts="",
                max_num_sentences=1,
            )
        tts = sherpa.OfflineTts(config)
        if tts.num_speakers <= 0:
            raise RuntimeError("TTS 模型没有有效说话人")
        return tts

    @property
    def num_speakers(self) -> int:
        return int(self._tts.num_speakers)

    def _generate(self, text: str, speed: float, sid: int) -> tuple[bytes, int]:
        audio = self._tts.generate(text, sid=sid, speed=float(speed))
        samples = np.asarray(audio.samples, dtype=np.float32)
        pcm = np.clip(samples, -1.0, 1.0)
        pcm = (pcm * 32767.0).astype("<i2")
        return pcm.tobytes(), int(audio.sample_rate)

    async def synthesize(self, text: str, speed: float = 1.0, voice: str = "0") -> AudioChunk:
        cleaned = _clean_for_speech(text)
        if not cleaned:
            return AudioChunk(pcm=b"", sample_rate=self.sample_rate)
        try:
            sid = int(voice)
        except (TypeError, ValueError):
            sid = 0
        sid = max(0, min(sid, self._tts.num_speakers - 1))
        t0 = time.perf_counter()
        # sherpa-onnx is synchronous; keep the event loop free for audio streaming and barge-in.
        async with self._lock:
            pcm, sr = await asyncio.to_thread(self._generate, cleaned, speed, sid)
        return AudioChunk(pcm=pcm, sample_rate=sr, elapsed_ms=round((time.perf_counter() - t0) * 1000))


_MARKDOWN_RE = re.compile(r"[*_`#>~]+")


def _clean_for_speech(text: str) -> str:
    text = _MARKDOWN_RE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text
