from __future__ import annotations

import asyncio

import numpy as np

from app.session import Session
from app.tasks import TaskManager
from desktop.audio import PcmPlayer
from desktop.backend import DesktopBackend


async def test_session_pause_blocks_gate_and_resume_continues_with_note():
    async def send(_event):
        pass

    s = Session(send=send, deepseek=object(), tts=None, tasks=TaskManager(), screen=None)
    s.pause_turn()
    assert s._paused is True and s._pause_event.is_set() is False

    async def sleeper():
        await asyncio.sleep(0.2)

    s._turn = asyncio.create_task(sleeper())
    waiter = asyncio.create_task(s._wait_if_paused())
    await asyncio.sleep(0.01)
    assert waiter.done() is False
    s.resume_turn()
    await asyncio.wait_for(waiter, timeout=0.5)
    assert s._paused is False and s._pause_event.is_set() is True
    assert any("临时暂停结束" in note for note in s._pending_system_notes)
    await s._turn
    await s.tasks.shutdown()


async def test_session_cancel_clears_pause_and_wakes_waiters():
    async def send(_event):
        pass

    s = Session(send=send, deepseek=object(), tts=None, tasks=TaskManager(), screen=None)
    s.pause_turn()
    waiter = asyncio.create_task(s._wait_if_paused())
    await asyncio.sleep(0.01)
    assert waiter.done() is False
    await s.cancel_turn()
    await asyncio.wait_for(waiter, timeout=0.5)
    assert s._paused is False and s._pause_event.is_set() is True
    await s.tasks.shutdown()


async def test_pause_between_rounds_preserves_the_turn_and_resumes():
    events = []
    holder = {}

    async def send(event):
        events.append(event)
        if event.get("type") == "tool_result":
            holder["session"].pause_turn()

    class FakeDeepSeek:
        def __init__(self):
            self.calls = 0

        async def stream_round(self, messages, tools=None, model=None):
            self.calls += 1
            if self.calls == 1:
                yield {"type": "delta", "text": "我先看看后台任务。"}
                yield {
                    "type": "done", "content": "我先看看后台任务。", "reasoning_content": "",
                    "tool_calls": [{
                        "id": "call_pause_1", "type": "function",
                        "function": {"name": "list_background_tasks", "arguments": "{}"},
                    }],
                    "finish_reason": "tool_calls", "usage": None, "elapsed_ms": 1,
                }
            else:
                yield {"type": "delta", "text": "已经列出来了。"}
                yield {"type": "done", "content": "已经列出来了。", "reasoning_content": "",
                       "tool_calls": [], "finish_reason": "stop", "usage": None, "elapsed_ms": 1}

    ds = FakeDeepSeek()
    s = Session(send=send, deepseek=ds, tts=None, tasks=TaskManager(), screen=None)
    holder["session"] = s
    await s.on_user_utterance("列出后台任务")
    for _ in range(100):
        await asyncio.sleep(0.01)
        if s._paused and ds.calls == 1:
            break
    assert s._paused is True and ds.calls == 1
    assert s._turn is not None and s._turn.done() is False
    s.resume_turn()
    await asyncio.wait_for(asyncio.shield(s._turn), timeout=5)
    assert ds.calls == 2
    assert any(m.get("role") == "assistant" and m.get("content") == "已经列出来了。" for m in s.messages)
    assert any("临时暂停结束" in m.get("content", "") for m in s.messages if m.get("role") == "system")
    await s.tasks.shutdown()


def test_pcm_player_pause_silences_without_dropping_audio_then_resumes():
    player = PcmPlayer(8000)
    out = np.zeros((4, 1), dtype=np.int16)
    player.enqueue(np.array([1000, 2000, 3000, 4000], dtype="<i2").tobytes())
    player.pause()
    player._callback(out, 4, None, None)
    assert out[:, 0].tolist() == [0, 0, 0, 0]
    assert player.is_playing() is True and player.paused() is True
    player.enqueue(np.array([5, 6, 7, 8], dtype="<i2").tobytes())
    player.resume()
    out2 = np.zeros((4, 1), dtype=np.int16)
    player._callback(out2, 4, None, None)
    assert out2[:, 0].tolist() == [1000, 2000, 3000, 4000]
    out3 = np.zeros((4, 1), dtype=np.int16)
    player._callback(out3, 4, None, None)
    assert out3[:, 0].tolist() == [5, 6, 7, 8]


def test_backend_pause_and_resume_forward_to_player_and_session():
    class FakePlayer:
        def __init__(self):
            self.calls = []

        def pause(self):
            self.calls.append("pause")

        def resume(self):
            self.calls.append("resume")

    class FakeSession:
        def __init__(self):
            self.calls = []

        def pause_turn(self):
            self.calls.append("pause")

        def resume_turn(self):
            self.calls.append("resume")

    b = DesktopBackend()
    b.player = FakePlayer()
    b.session = FakeSession()
    b._pause_for_user_input()
    assert b.player.calls == ["pause"] and b.session.calls == ["pause"]
    b._resume_after_user_input()
    assert b.player.calls == ["pause", "resume"] and b.session.calls == ["pause", "resume"]


async def test_user_speech_begin_marks_speaking_without_cancelling_turn():
    async def send(_event):
        pass

    s = Session(send=send, deepseek=object(), tts=None, tasks=TaskManager(), screen=None)
    assert s.user_speaking is False
    await s.handle_event({"type": "user_speech_begin"})
    assert s.user_speaking is True
    # No turn was cancelled and no pending cancel state leaked.
    assert s._turn is None and s._cancelling is False
    await s.tasks.shutdown()


async def test_begin_speech_keeps_current_ai_turn_and_audio_running():
    class FakePlayer:
        def __init__(self):
            self.clear_calls = 0

        def is_playing(self):
            return False

        def clear(self):
            self.clear_calls += 1

    class FakeSession:
        def __init__(self):
            self.exchange = []
            self.user_speaking = False

        async def handle_event(self, event):
            self.exchange.append(dict(event))
            if event.get("type") == "user_speech_begin":
                self.user_speaking = True

    b = DesktopBackend()
    b.asr = None
    b.player = FakePlayer()
    b.session = FakeSession()
    b.speech_active = False
    b.ptt_active = False
    b.pre_roll = []
    await b._begin_speech()
    assert b.player.clear_calls == 0
    assert b.session.exchange == [{"type": "user_speech_begin"}]
    assert b.session.user_speaking is True
    assert b.speech_active is True
