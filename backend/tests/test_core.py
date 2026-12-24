from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.session import SentenceBuffer, Session
from app.tasks import TaskManager


def test_sentence_buffer_splits_sentences_and_long_clauses():
    buf = SentenceBuffer()
    assert buf.feed("你好，我是") == []
    assert buf.feed(" SkyDive。今天天气不错") == ["你好，我是 SkyDive。"]
    # Short trailing clauses wait for sentence-ending punctuation; long ones cut at a comma.
    assert buf.feed("，我们开始吧！") == ["今天天气不错，我们开始吧！"]
    assert buf.feed("") == []
    assert buf.feed("这是一个足够长的分句，") == ["这是一个足够长的分句，"]
    assert buf.flush() == ""


@pytest.mark.asyncio
async def test_task_manager_progress_and_completion():
    events: list[dict] = []

    async def sink(ev: dict) -> None:
        events.append(ev)

    tm = TaskManager(sink)
    started = await tm.start_demo_task("单元测试", 3)
    assert started["ok"] and started["task_id"]
    await asyncio.sleep(3.4)
    updates = [e["task"] for e in events if e["type"] == "task_update"]
    assert updates and updates[-1]["status"] == "completed"
    assert updates[-1]["progress_percent"] == 100
    await tm.shutdown()


@pytest.mark.asyncio
async def test_session_tool_round_and_tts():
    events: list[dict] = []

    async def send(ev: dict) -> None:
        events.append(ev)

    class FakeTTS:
        sample_rate = 16000

        async def synthesize(self, text, speed=1.0, voice="0"):
            return SimpleNamespace(pcm=b"\x00\x00" * 160, sample_rate=16000)

    class FakeDeepSeek:
        def __init__(self) -> None:
            self.calls = 0

        async def stream_round(self, messages, tools=None, model=None):
            self.calls += 1
            if self.calls == 1:
                yield {"type": "delta", "text": "好的，演示任务马上开始。"}
                yield {
                    "type": "done",
                    "content": "好的，演示任务马上开始。",
                    "reasoning_content": "",
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "start_demo_task", "arguments": json.dumps({"label": "单元测试任务", "duration_seconds": 3})},
                        }
                    ],
                    "finish_reason": "tool_calls",
                    "usage": None,
                    "elapsed_ms": 1,
                }
            else:
                yield {"type": "delta", "text": "任务已经跑起来了。"}
                yield {"type": "done", "content": "任务已经跑起来了。", "reasoning_content": "", "tool_calls": [], "finish_reason": "stop", "usage": None, "elapsed_ms": 1}

    session = Session(send=send, deepseek=FakeDeepSeek(), tts=FakeTTS(), tasks=TaskManager())
    await session.on_user_utterance("帮我启动一个演示任务。")
    assert session._turn is not None
    await asyncio.wait_for(asyncio.shield(session._turn), timeout=8)
    types = [e["type"] for e in events]
    assert "tool_call" in types and "tool_result" in types and "task_update" in types
    assert any(e["type"] == "audio" and e["text"] for e in events)
    assistant_text = "".join(e["text"] for e in events if e["type"] == "assistant_delta")
    assert "演示任务马上开始" in assistant_text and "任务已经跑起来了" in assistant_text
    # history ends with the final assistant answer and contains a proper tool result
    assert session.messages[-1]["role"] == "assistant"
    assert any(m.get("role") == "tool" and m.get("tool_call_id") == "call_1" for m in session.messages)
    await session.close()
