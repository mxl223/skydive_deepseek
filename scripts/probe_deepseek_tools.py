"""Probe DeepSeek's speech tools with the configured API key.

Writes nothing to stdout that contains the key. Saves sample audio under data/probe/.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import time
import wave
from pathlib import Path

import httpx
import websockets
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
KEY = os.environ["DEEPSEEK_API_KEY"]
BASE = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
WS = BASE.replace("https://", "wss://").replace("http://", "ws://")
OUT = ROOT / "data" / "probe"
OUT.mkdir(parents=True, exist_ok=True)

TEXT = "你好，我是 DeepSeek 语音助手。请帮我打开记事本，输入深度求索，然后保存到 D 盘的工作目录。"


async def synth_ws(text: str, voice: str = "stella") -> tuple[bytes, dict]:
    url = f"{WS}/v1/tools/tts?voice_id={voice}&format=pcm"
    headers = {"Authorization": f"Bearer {KEY}"}
    pcm = bytearray()
    t0 = time.perf_counter()
    first = None
    async with websockets.connect(url, additional_headers=headers, max_size=64 * 1024 * 1024) as ws:
        await ws.send(json.dumps({"event": "text", "text": text}))
        await ws.send(json.dumps({"event": "finish_text"}))
        async for msg in ws:
            if isinstance(msg, bytes):
                if first is None:
                    first = time.perf_counter() - t0
                pcm.extend(msg)
            else:
                finish = json.loads(msg)
                total = time.perf_counter() - t0
                meta = {"voice": voice, "first_audio_ms": round((first or 0) * 1000), "total_ms": round(total * 1000),
                        "pcm_bytes": len(pcm), "finish": finish}
                break
    return bytes(pcm), meta


def pcm_to_wav(pcm: bytes, rate: int = 24000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


async def asr(wav_bytes: bytes) -> tuple[str, dict]:
    t0 = time.perf_counter()
    async with httpx.AsyncClient(timeout=120) as c:
        r = await c.post(f"{BASE}/v1/tools/asr", headers={"Authorization": f"Bearer {KEY}"},
                         files={"file": ("speech.wav", wav_bytes, "audio/wav")})
    elapsed = round((time.perf_counter() - t0) * 1000)
    if r.status_code != 200:
        return "", {"status": r.status_code, "body": r.text[:500], "elapsed_ms": elapsed}
    data = r.json()
    return data.get("text", ""), {"status": 200, "elapsed_ms": elapsed, "duration_ms": data.get("duration_ms")}


async def main():
    pcm, meta = await synth_ws(TEXT)
    (OUT / "tts_stella.pcm").write_bytes(pcm)
    wav = pcm_to_wav(pcm)
    (OUT / "tts_stella.wav").write_bytes(wav)
    print("TTS", json.dumps(meta, ensure_ascii=False))
    text, meta2 = await asr(wav)
    print("ASR", json.dumps(meta2, ensure_ascii=False))
    print("ORIGINAL:", TEXT)
    print("TRANSCRIPT:", text)


if __name__ == "__main__":
    asyncio.run(main())
