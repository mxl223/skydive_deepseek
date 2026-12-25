from __future__ import annotations

from desktop.backend import DesktopBackend
from desktop.voice_intent import build_dialog_context, parse_gate_reply
import desktop.voice_intent as voice_intent_mod


def test_parse_gate_reply_is_strict_and_handles_fenced_json():
    ok = parse_gate_reply('{"accept": true, "confidence": 0.93, "reason": "直接对助手说话"}')
    assert ok["accept"] is True and ok["confidence"] == 0.93 and ok["valid"] is True
    low = parse_gate_reply('{"accept": true, "confidence": 0.30, "reason": "不确定"}')
    assert low["accept"] is False
    fenced = parse_gate_reply('```json\n{"accept": false, "confidence": 0.9, "reason": "像是电视台词"}\n```')
    assert fenced["accept"] is False and fenced["valid"] is True
    mixed = parse_gate_reply(
        '{"accept": true, "command": "帮我把音量调小一点", "confidence": 0.91, "reason": "混合语音中提取到用户命令"}'
    )
    assert mixed["accept"] is True and mixed["command"] == "帮我把音量调小一点"
    background = parse_gate_reply('{"accept": false, "command": "", "confidence": 0.95, "reason": "全是背景聊天"}')
    assert background["accept"] is False and background["command"] == ""
    assert parse_gate_reply('{"accept": "false", "confidence": 0.99, "reason": "旁人聊天"}')["accept"] is False
    assert parse_gate_reply("不是 JSON")["accept"] is False
    assert parse_gate_reply("")["valid"] is False


def test_build_dialog_context_keeps_only_text_tail():
    messages = [
        {"role": "system", "content": "secret system prompt"},
        {"role": "user", "content": "打开画图"},
        {"role": "assistant", "content": "好的"},
        {"role": "tool", "content": "tool result"},
        {"role": "user", "content": [
            {"type": "text", "text": "刚才那个圆画好了吗"}, {"type": "image_url", "image_url": {"url": "data:..."}},
        ]},
        {"role": "assistant", "content": "画好了，还需要改吗？"},
    ]
    ctx = build_dialog_context(messages)
    assert "secret system prompt" not in ctx and "tool result" not in ctx
    assert "画好了，还需要改吗？" in ctx and "刚才那个圆画好了吗" in ctx


async def test_voice_gate_judges_every_voice_transcript_and_caches_rejection(monkeypatch):
    calls = []

    async def fake_judge(text, context_text="", active_turn=False, timeout=9.0):
        calls.append((text, active_turn))
        if "背景" in text:
            return {"accept": False, "command": "", "confidence": 0.95, "reason": "旁人聊天", "valid": True}
        return {"accept": True, "command": text, "confidence": 0.9, "reason": "对助手说话", "valid": True}

    monkeypatch.setattr(voice_intent_mod, "judge_voice_intent", fake_judge)
    b = DesktopBackend()
    # Every voice transcript goes to DeepSeek, including one containing a wake word.
    assert await b._voice_resolve_command("小飞，帮我把音量调小") == (True, "小飞，帮我把音量调小")
    assert calls == [("小飞，帮我把音量调小", False)]
    # A background utterance is rejected once and the short-lived verdict is cached.
    assert await b._voice_resolve_command("背景里有人聊今天晚上吃什么") == (False, "")
    assert await b._voice_resolve_command("背景里有人聊今天晚上吃什么") == (False, "")
    assert len(calls) == 2
    # A clear command passes too.
    assert await b._voice_resolve_command("帮我把音量调小一点") == (True, "帮我把音量调小一点")


async def test_voice_gate_extracts_command_from_mixed_user_and_background_speech(monkeypatch):
    async def fake_judge(text, context_text="", active_turn=False, timeout=9.0):
        return {"accept": True, "command": "帮我把音量调小一点", "confidence": 0.9,
                "reason": "命令与旁人聊天混在一起", "valid": True}

    monkeypatch.setattr(voice_intent_mod, "judge_voice_intent", fake_judge)
    b = DesktopBackend()
    ok, command = await b._voice_resolve_command("你们晚上到底吃什么啊帮我把音量调小一点行不行")
    assert ok is True and command == "帮我把音量调小一点"
    # Same mixed transcript within the short cache window returns the same extraction.
    ok2, command2 = await b._voice_resolve_command("你们晚上到底吃什么啊帮我把音量调小一点行不行")
    assert ok2 is True and command2 == command


async def test_finalize_utterance_replaces_mixed_transcript_with_extracted_command(monkeypatch):
    class FakeSession:
        def __init__(self):
            self.user_speaking = False
            self.turn_active = False
            self.tts_busy = False
            self._turn = None
            self.messages = []
            self.utterances = []

        async def on_user_utterance(self, text):
            self.utterances.append(text)

        async def handle_event(self, event):
            pass

    b = DesktopBackend()
    b.asr = None
    b.session = FakeSession()
    b.wake_required = False
    b._capture_epoch = 7
    gate_calls = []

    async def fake_gate(text):
        gate_calls.append(text)
        return True, "帮我把音量调小一点"

    b._voice_resolve_command = fake_gate
    await b._finalize_utterance(
        b"", "你们那边先别吵了我正说着呢帮我把音量调小一点", None, 7, False
    )
    assert gate_calls == ["你们那边先别吵了我正说着呢帮我把音量调小一点"]
    assert b.session.utterances == ["帮我把音量调小一点"]
    events = list(b.ui_queue.queue)
    asr_final = next(e for e in events if e.get("type") == "asr_final")
    assert asr_final["text"] == "帮我把音量调小一点"
