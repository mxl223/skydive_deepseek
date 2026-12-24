"""Text-driven smoke test of the WebSocket voice session (skips the mic)."""
from __future__ import annotations

import asyncio
import json
import sys
import time

import websockets

URL = "ws://127.0.0.1:8765/ws"


async def collect(ws, seconds: float, label: str) -> dict:
    """Collect events for `seconds`; print human-readable highlights."""
    end = time.monotonic() + seconds
    summary: dict = {"assistant": [], "audio_chunks": 0, "first_audio_ms": None, "tasks": {}, "tool_calls": []}
    started = time.monotonic()
    while True:
        remaining = end - time.monotonic()
        if remaining <= 0:
            break
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
        except asyncio.TimeoutError:
            break
        ev = json.loads(raw)
        t = ev.get("type")
        if t == "assistant_delta":
            summary["assistant"].append(ev["text"])
            print(ev["text"], end="", flush=True)
        elif t == "audio":
            summary["audio_chunks"] += 1
            if summary["first_audio_ms"] is None:
                summary["first_audio_ms"] = round((time.monotonic() - started) * 1000)
                print(f"\n  [audio] first chunk after {summary['first_audio_ms']} ms, text={ev['text']!r}", flush=True)
        elif t == "tool_call":
            summary["tool_calls"].append((ev["name"], ev["arguments"]))
            print(f"\n  [tool_call] {ev['name']} {ev['arguments']}", flush=True)
        elif t == "tool_result":
            print(f"  [tool_result] {ev['name']} {json.dumps(ev['result'], ensure_ascii=False)[:220]}", flush=True)
        elif t == "task_update":
            task = ev["task"]
            summary["tasks"][task["id"]] = task
            print(f"\n  [task] {task['id']} {task['status']} {task['progress_percent']}%", end="", flush=True)
            if task["status"] != "running":
                print("", flush=True)
        elif t in ("error", "toast"):
            print(f"\n  [{t}] {ev}", flush=True)
        elif t in ("turn_cancelled", "usage", "user_text"):
            pass
    print(f"\n--- {label}: audio_chunks={summary['audio_chunks']} first_audio_ms={summary['first_audio_ms']} ---\n", flush=True)
    return summary


async def main() -> None:
    async with websockets.connect(URL, max_size=32 * 1024 * 1024) as ws:
        ready = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
        print("READY:", {k: ready[k] for k in ready if k != "type"})
        await ws.send(json.dumps({"type": "user_text", "text": "你好，请用一句简短的话介绍一下你自己。"}))
        await collect(ws, 12, "greeting")

        await ws.send(json.dumps({"type": "user_text", "text": "启动一个 15 秒的演示任务。开始后你继续陪我聊天，我中途会打断你。"}))
        await collect(ws, 12, "start task")

        await ws.send(json.dumps({"type": "user_text", "text": "现在任务进度怎么样了？"}))
        await collect(ws, 15, "progress")

        await ws.send(json.dumps({"type": "user_text", "text": "算了，取消这个任务吧。"}))
        await collect(ws, 10, "cancel")

        if "--wait-task" in sys.argv:
            await collect(ws, 20, "completion notification")


if __name__ == "__main__":
    asyncio.run(main())
