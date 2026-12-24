from __future__ import annotations

import asyncio
import json

import pytest

from app.session import Session


def valid_history(messages: list[dict]) -> bool:
    i, n = 0, len(messages)
    while i < n:
        msg = messages[i]
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            for offset, tc in enumerate(msg["tool_calls"]):
                j = i + 1 + offset
                if j >= n:
                    return False
                tool = messages[j]
                if tool.get("role") != "tool" or tool.get("tool_call_id") != tc.get("id"):
                    return False
            i += 1 + len(msg["tool_calls"])
        elif msg.get("role") == "tool":
            return False
        else:
            i += 1
    return True


def _session_with_fake(deepseek) -> Session:
    async def send(_event):
        return None

    return Session(send=send, deepseek=deepseek, tts=None, tasks=None, screen=None)


def test_sanitize_moves_late_tool_results_and_drops_orphans():
    class Dummy:
        async def stream_round(self, *a, **k):  # pragma: no cover
            yield {}

    s = _session_with_fake(Dummy())
    s.messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "u"},
        {
            "role": "assistant", "content": "先操作",
            "tool_calls": [
                {"id": "a", "type": "function", "function": {"name": "wait", "arguments": "{}"}},
                {"id": "b", "type": "function", "function": {"name": "wait", "arguments": "{}"}},
            ],
        },
        {"role": "user", "content": "新的用户消息（坏顺序）"},
        {"role": "tool", "tool_call_id": "a", "content": "{}"},
        {"role": "tool", "tool_call_id": "b", "content": "{}"},
        {"role": "tool", "tool_call_id": "orphan", "content": "{}"},
    ]
    assert not valid_history(s.messages)
    assert s._sanitize_tool_history() is True
    assert valid_history(s.messages)
    assert [m["role"] for m in s.messages] == ["system", "user", "assistant", "tool", "tool", "user"]
    assert s.messages[-1]["content"] == "新的用户消息（坏顺序）"
    # idempotent
    assert s._sanitize_tool_history() is False


def test_sanitize_inserts_missing_tool_results_before_next_message():
    class Dummy:
        async def stream_round(self, *a, **k):  # pragma: no cover
            yield {}

    s = _session_with_fake(Dummy())
    s.messages = [
        {"role": "user", "content": "u"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "a", "type": "function", "function": {"name": "wait", "arguments": "{}"}},
        ]},
        {"role": "user", "content": "late user message"},
    ]
    assert s._sanitize_tool_history() is True
    assert valid_history(s.messages)
    assert s.messages[1]["tool_calls"][0]["id"] == "a"
    assert s.messages[2]["role"] == "tool" and s.messages[2]["tool_call_id"] == "a"
    assert json.loads(s.messages[2]["content"])["ok"] is False
    assert s.messages[3]["role"] == "user"


class ScriptedDeepSeek:
    def __init__(self, calls):
        self.calls = list(calls)
        self.requests = []

    async def stream_round(self, messages, tools=None, **kwargs):
        if not valid_history(messages):
            raise AssertionError("invalid tool history sent to model")
        self.requests.append([dict(m) for m in messages])
        call = self.calls.pop(0) if self.calls else {"text": "完成。", "tool_calls": []}
        for delta in call.get("deltas", []):
            await asyncio.sleep(0.002)
            yield {"type": "delta", "text": delta}
        yield {
            "type": "done", "content": call.get("text", ""), "reasoning_content": "",
            "tool_calls": call.get("tool_calls", []),
        }


@pytest.mark.asyncio
async def test_cancel_and_new_utterance_keep_tool_history_valid():
    calls = [
        {"deltas": ["好，我来操作。"], "tool_calls": [
            {"id": "call_a", "type": "function", "function": {"name": "wait", "arguments": "{}"}},
            {"id": "call_b", "type": "function", "function": {"name": "wait", "arguments": "{}"}},
        ]},
        {"deltas": ["新的回答。"], "tool_calls": []},
    ]
    ds = ScriptedDeepSeek(calls)
    events: list[dict] = []

    async def send(ev):
        events.append(ev)

    s = Session(send=send, deepseek=ds, tts=None, tasks=None, screen=None)

    async def slow_tool(name, args):
        await asyncio.sleep(0.4)
        return {"ok": True}

    s.execute_tool = slow_tool
    await s.on_user_utterance("开始画图")
    for _ in range(200):
        if s._tool_sequence_open:
            break
        await asyncio.sleep(0.005)
    assert s._tool_sequence_open
    # A screen-share/allow-input toggle while the tool runs must queue its note, not
    # split assistant(tool_calls) from tool results.
    before = len(s.messages)
    assert s.messages[-1].get("role") == "assistant" and s.messages[-1].get("tool_calls")
    s._append_system_note("[屏幕控制权限] 用户已允许操作")
    assert len(s.messages) == before  # queued, not inserted mid tool block
    # Cancel and immediately send a new utterance; cancel_turn's lock must hold the new
    # turn until the old one has repaired its dangling tool calls.
    await asyncio.gather(s.cancel_turn(), s.on_user_utterance("停下，换新任务"))
    for _ in range(400):
        if s._turn is None or s._turn.done():
            break
        await asyncio.sleep(0.005)
    assert valid_history(s.messages), s.messages
    assert not [e for e in events if e.get("type") == "error"], events
    assert ds.requests and all(valid_history(r) for r in ds.requests)
    assert s.messages[-1]["role"] == "assistant"
    await s.close()
