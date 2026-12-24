from __future__ import annotations

import asyncio
import json

import pytest

import app.session as session_mod
from app.session import Session


class LoopDeepSeek:
    def __init__(self, tool_rounds: int = 100, always_tools: bool = False,
                 final_text: str = "长任务完成。"):
        self.tool_rounds = tool_rounds
        self.always_tools = always_tools
        self.final_text = final_text
        self.calls = 0
        self.summary_calls = 0
        self.tool_rounds_seen = 0

    async def stream_round(self, messages, tools=None, **kwargs):
        self.calls += 1
        if not tools:
            self.summary_calls += 1
            await asyncio.sleep(0)
            text = "已达到工具调用上限，已完成部分操作，请告诉我是否继续。"
            yield {"type": "delta", "text": text}
            yield {"type": "done", "content": text, "reasoning_content": "", "tool_calls": []}
            return
        if self.always_tools or self.tool_rounds_seen < self.tool_rounds:
            self.tool_rounds_seen += 1
            idx = self.tool_rounds_seen
            await asyncio.sleep(0)
            yield {
                "type": "done", "content": "", "reasoning_content": "",
                "tool_calls": [{
                    "id": f"loop_{idx}", "type": "function",
                    "function": {"name": "quick_tool", "arguments": "{}"},
                }],
            }
        else:
            await asyncio.sleep(0)
            yield {"type": "delta", "text": self.final_text}
            yield {"type": "done", "content": self.final_text, "reasoning_content": "", "tool_calls": []}


async def _wait_turn(s: Session, seconds: float = 5.0) -> None:
    end = asyncio.get_running_loop().time() + seconds
    while asyncio.get_running_loop().time() < end:
        task = s._turn
        if task is None or task.done():
            await asyncio.sleep(0.01)
            return
        await asyncio.sleep(0.005)
    raise AssertionError("turn did not finish in time")


@pytest.mark.asyncio
async def test_tool_loop_goes_beyond_the_old_16_round_limit():
    ds = LoopDeepSeek(tool_rounds=22, final_text="二十二步长任务完成。")
    events: list[dict] = []

    async def send(ev):
        events.append(ev)

    s = Session(send=send, deepseek=ds, tts=None, tasks=None, screen=None)
    executed = {"n": 0}

    async def quick_tool(name, args):
        executed["n"] += 1
        return {"ok": True}

    s.execute_tool = quick_tool
    await s.on_user_utterance("做一个需要很多步骤的长任务")
    await _wait_turn(s, 10)
    assert executed["n"] == 22
    assert ds.tool_rounds_seen == 22 and ds.summary_calls == 0
    texts = "".join(e.get("text", "") for e in events if e.get("type") == "assistant_delta")
    assert "二十二步长任务完成" in texts
    await s.close()


@pytest.mark.asyncio
async def test_tool_loop_hard_cap_finishes_with_honest_summary(monkeypatch):
    monkeypatch.setattr(session_mod, "MAX_TOOL_ROUNDS", 4)
    ds = LoopDeepSeek(always_tools=True)
    events: list[dict] = []

    async def send(ev):
        events.append(ev)

    s = Session(send=send, deepseek=ds, tts=None, tasks=None, screen=None)
    executed = {"n": 0}

    async def quick_tool(name, args):
        executed["n"] += 1
        return {"ok": True}

    s.execute_tool = quick_tool
    await s.on_user_utterance("一直调用工具的任务")
    await _wait_turn(s, 5)
    assert executed["n"] == 4  # hard tool budget respected
    assert ds.summary_calls == 1  # extra no-tools round for the honest report
    texts = "".join(e.get("text", "") for e in events if e.get("type") == "assistant_delta")
    assert "工具调用上限" in texts and "是否继续" in texts
    assert any(
        m.get("role") == "system" and "[工具轮次上限]" in str(m.get("content", ""))
        for m in s.messages
    )
    await s.close()


class _MultiCallDeepSeek:
    def __init__(self):
        self.calls = 0
        self.seen: list[list[dict]] = []

    async def stream_round(self, messages, tools=None, **kwargs):
        self.calls += 1
        self.seen.append([dict(m) for m in messages])
        await asyncio.sleep(0)
        if self.calls == 1:
            yield {
                "type": "done", "content": "", "reasoning_content": "",
                "tool_calls": [
                    {"id": "multi_1", "type": "function",
                     "function": {"name": "first_tool", "arguments": "{}"}},
                    {"id": "multi_2", "type": "function",
                     "function": {"name": "second_tool", "arguments": "{}"}},
                ],
            }
        else:
            yield {"type": "delta", "text": "只执行了第一步，已核对。"}
            yield {"type": "done", "content": "只执行了第一步，已核对。", "reasoning_content": "", "tool_calls": []}


@pytest.mark.asyncio
async def test_multiple_tool_calls_in_one_reply_only_execute_first():
    ds = _MultiCallDeepSeek()
    events: list[dict] = []

    async def send(ev):
        events.append(ev)

    s = Session(send=send, deepseek=ds, tts=None, tasks=None, screen=None)
    executed: list[str] = []

    async def record_tool(name, args):
        executed.append(name)
        return {"ok": True}

    s.execute_tool = record_tool
    await s.on_user_utterance("同时点两个地方")
    await _wait_turn(s, 5)
    assert executed == ["first_tool"]  # second_tool was NOT executed blindly
    assert ds.calls == 2
    tool_messages = [m for m in s.messages if m.get("role") == "tool"]
    assert [m["tool_call_id"] for m in tool_messages] == ["multi_1", "multi_2"]
    second = json.loads(tool_messages[1]["content"])
    assert second["ok"] is False and second["deferred"] is True and "未执行" in second["error"]
    # The model's next round saw both tool results before producing its final answer.
    assert any(m.get("tool_call_id") == "multi_2" for m in ds.seen[1])
    texts = "".join(e.get("text", "") for e in events if e.get("type") == "assistant_delta")
    assert "只执行了第一步" in texts
    await s.close()
