"""Push a WAV through the WebSocket as if it were live microphone PCM (16 kHz mono int16)."""
from __future__ import annotations

import asyncio
import json
import sys
import time
import wave
from pathlib import Path

import numpy as np
import websockets

URL = "ws://127.0.0.1:8765/ws"


def read_wav_16k(path: Path) -> bytes:
    with wave.open(str(path), "rb") as w:
        assert w.getnchannels() == 1 and w.getsampwidth() == 2
        sr = w.getframerate()
        x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32)
    if sr != 16000:
        n = int(len(x) * 16000 / sr)
        x = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)
    return np.clip(x, -32768, 32767).astype("<i2").tobytes()


async def recv_until(ws, seconds: float, label: str, prefix: str = "") -> list[dict]:
    events = []
    end = time.monotonic() + seconds
    while True:
        rem = end - time.monotonic()
        if rem <= 0:
            break
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=rem)
        except asyncio.TimeoutError:
            break
        ev = json.loads(raw)
        events.append(ev)
        t = ev.get("type")
        if t == "asr_partial":
            print(f"\r  [partial] {ev['text']}", end="", flush=True)
        elif t == "asr_final":
            print(f"\n  [final] {ev['text']}  audio_ms={ev.get('audio_ms')} refine_ms={ev.get('refine_ms')}", flush=True)
        elif t == "user_text":
            print(f"  [user_text] {ev['text']}", flush=True)
        elif t == "assistant_delta":
            print(ev["text"], end="", flush=True)
        elif t == "audio":
            print(f"\n  [audio] #{events.count(ev)} text={ev['text']!r}", flush=True)
        elif t == "tool_call":
            print(f"\n  [tool_call] {ev['name']} {ev['arguments']}", flush=True)
        elif t == "task_update":
            task = ev["task"]
            print(f"\n  [task] {task['id']} {task['status']} {task['progress_percent']}%", end="", flush=True)
        elif t in ("error", "toast", "turn_cancelled"):
            print(f"\n  [{t}] {ev}", flush=True)
    print(f"\n--- {label} ---", flush=True)
    return events


async def main() -> None:
    wav = Path(sys.argv[1])
    realtime = "--fast" not in sys.argv
    pcm = read_wav_16k(wav)
    async with websockets.connect(URL, max_size=32 * 1024 * 1024) as ws:
        ready = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
        print("READY:", {k: ready[k] for k in ready if k != "type"})
        await ws.send(json.dumps({"type": "speech_start"}))
        frame = 640  # 20 ms
        t0 = time.monotonic()
        for off in range(0, len(pcm), frame):
            await ws.send(pcm[off:off + frame])
            if realtime:
                await asyncio.sleep(0.019)
        print(f"sent {len(pcm)/32/1000:.2f}s audio in {time.monotonic()-t0:.2f}s", flush=True)
        await ws.send(json.dumps({"type": "speech_end"}))
        await recv_until(ws, 25, "response")


if __name__ == "__main__":
    asyncio.run(main())
