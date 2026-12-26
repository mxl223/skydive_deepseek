from __future__ import annotations

import numpy as np

from desktop.backend import DesktopBackend
from desktop.echo_guard import is_meaningful_barge_in, looks_like_echo, normalize_echo_text


def test_echo_guard_matches_own_tts_and_rejects_meaningless_noise():
    chunks = ["好的，我来帮你打开画图，", "然后一起画一个圆。"]
    assert normalize_echo_text(chunks[0]) == "好的我来帮你打开画图"
    assert looks_like_echo("好的我来帮你打开画图", chunks) is True
    assert looks_like_echo("打开画图", chunks) is True
    assert looks_like_echo("停一下", chunks) is False
    assert looks_like_echo("不对，换一个文件", chunks) is False
    assert looks_like_echo("停", ["我来帮你打开设置。"]) is False
    for noise in ("", " ", "嗯", "啊", "嗯嗯", "哦哦"):
        assert is_meaningful_barge_in(noise) is False
    for speech in ("停", "停一下", "取消", "换一个文件", "打开画图"):
        assert is_meaningful_barge_in(speech) is True


def _probe_backend(asr_text: str, judge_verdict=("accept", "command")):
    b = DesktopBackend()

    class FakeASR:
        def decode_final(self, pcm):
            assert pcm
            return asr_text

    class FakePlayer:
        def __init__(self):
            self.clear_calls = 0

        def clear(self):
            self.clear_calls += 1

        def is_playing(self):
            return True

        def pause(self):
            pass

        def resume(self):
            pass

    class FakeSession:
        def __init__(self):
            self.utterances = []
            self.user_speaking = False

        async def on_user_utterance(self, text):
            self.utterances.append(text)

        async def handle_event(self, event):
            pass

    b.asr = FakeASR()
    b.player = FakePlayer()
    b.session = FakeSession()
    calls = []

    async def fake_judge(text):
        calls.append(text)
        accepted = judge_verdict[0] == "accept"
        return accepted, (judge_verdict[1] if accepted else "")

    b._voice_resolve_command = fake_judge
    b._recent_tts_chunks.extend(["好的，我来帮你打开画图，", "然后一起画一个圆。"])
    b._barge_probe_active = True
    b._barge_probe_pcm = bytearray(b"\x01\x00" * 5000)
    return b, calls


async def test_barge_probe_rejects_echo_filler_and_chatter_without_stopping_ai():
    b, calls = _probe_backend("好的，我来帮你打开画图")  # self echo
    await b._finish_barge_probe()
    assert b.player.clear_calls == 0 and b.session.utterances == [] and calls == []

    b, calls = _probe_backend("嗯")  # noise/filler
    await b._finish_barge_probe()
    assert b.player.clear_calls == 0 and b.session.utterances == [] and calls == []

    b, calls = _probe_backend("你们晚上吃什么", ("reject", ""))
    await b._finish_barge_probe()
    assert b.player.clear_calls == 0 and b.session.utterances == []
    assert calls == ["你们晚上吃什么"]  # DeepSeek was asked, decided chatter


async def test_barge_probe_accepts_real_command_and_stops_tts_then_handles_it():
    b, calls = _probe_backend("停一下，换一个文件", ("accept", "停一下，换一个文件"))
    await b._finish_barge_probe()
    assert calls == ["停一下，换一个文件"]
    assert b.player.clear_calls == 1
    assert b.session.utterances == ["停一下，换一个文件"]
    events = list(b.ui_queue.queue)
    assert any(e.get("type") == "asr_final" and e.get("text") == "停一下，换一个文件" for e in events)


async def test_vad_during_tts_playback_starts_probe_not_immediate_cancel():
    class FakeVAD:
        speech = True

        def accept_waveform(self, window):
            pass

        def is_speech_detected(self):
            return self.speech

        def reset(self):
            pass

    class FakePlayer:
        def is_playing(self):
            return True

    b = DesktopBackend()
    b.vad = FakeVAD()
    b.ready = True
    b.barge_in_voice = True
    b.player = FakePlayer()
    begun = []

    async def fake_begin():
        begun.append(1)

    b._begin_speech = fake_begin
    frame = np.full(320, 0.1, dtype=np.float32)
    await b._process_frame(frame)
    await b._process_frame(frame)
    assert begun == []
    assert b._barge_probe_active is True and len(b._barge_probe_pcm) > 0


async def test_periodic_probe_starts_when_vad_stays_true_from_own_tts():
    class FakeVAD:
        speech = True

        def accept_waveform(self, window):
            pass

        def is_speech_detected(self):
            return self.speech

        def reset(self):
            pass

    class FakePlayer:
        def is_playing(self):
            return True

    b = DesktopBackend()
    b.vad = FakeVAD()
    b.ready = True
    b.barge_in_voice = True
    b.player = FakePlayer()
    started = []

    def fake_start(periodic=False):
        started.append(bool(periodic))
        b._barge_probe_active = True

    b._start_barge_probe = fake_start
    frame = np.full(320, 0.1, dtype=np.float32)
    # First windows: VAD already true from our own TTS, so there is no new rising edge.
    b._vad_last = True
    b._vad_prev = True
    b._barge_probe_cooldown_until = 0.0
    await b._process_frame(frame)
    await b._process_frame(frame)
    assert started == [True]


async def test_speech_capture_pauses_playing_tts_and_resumes_when_not_command():
    class FakePlayer:
        def __init__(self):
            self.calls = []

        def is_playing(self):
            return True

        def pause(self):
            self.calls.append("pause")

        def resume(self):
            self.calls.append("resume")

    class FakeSession:
        def __init__(self):
            self.user_speaking = False
            self.exchange = []

        async def handle_event(self, event):
            self.exchange.append(dict(event))
            if event.get("type") == "user_speech_begin":
                self.user_speaking = True

    b = DesktopBackend()
    b.asr = None
    b.player = FakePlayer()
    b.session = FakeSession()
    b.speech_active = False
    b.ptt_active = True
    b.ptt_pressed = True
    await b._begin_speech()
    assert b.player.calls == ["pause"] and b._capture_paused_player is True
    b._resume_capture_paused_player()
    assert b.player.calls == ["pause", "resume"] and b._capture_paused_player is False
