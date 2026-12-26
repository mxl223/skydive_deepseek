"""Async backend bridge for the native Tkinter desktop app.

The existing voice session, DeepSeek client, local ASR/TTS, screen controller and task
manager are reused unchanged. The backend owns a private asyncio loop in a worker
thread; Tkinter talks to it through a simple command queue / UI event queue.
"""
from __future__ import annotations

import asyncio
import base64
from collections import deque
import contextlib
import logging
import queue
import re
import sys
import threading
import time
from pathlib import Path

import numpy as np
import sounddevice as sd

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.asr import LocalASR, pcm16_to_wav  # noqa: E402
from app.config import get_api_config, settings  # noqa: E402
from app import diagnostics as diag  # noqa: E402
from app.screen import ScreenController  # noqa: E402
from app.session import Session  # noqa: E402
from app.tasks import TaskManager  # noqa: E402
from app.tts import LocalTTS  # noqa: E402

from .audio import PcmPlayer, list_mic_devices  # noqa: E402
from .echo_guard import is_meaningful_barge_in, looks_like_echo  # noqa: E402

log = logging.getLogger("skydive.desktop")

FRAME_SAMPLES = 320  # 20 ms @ 16 kHz
PRE_ROLL_FRAMES = 22
HANGOVER_FRAMES = 38
SPEECH_TRIGGER_FRAMES = 2
MIC_GAIN = 3.0  # raw PortAudio capture has no browser AGC; gentle fixed gain for laptop mics

# Voice barge-in while TTS is playing: capture a short probe while the AI finishes
# its sentence, reject own-voice echo/chatter, and only then cancel the turn.
BARGE_PROBE_MAX_SECONDS = 1.6
BARGE_PROBE_MIN_SECONDS = 0.14
BARGE_PROBE_SILENCE_FRAMES = 6
BARGE_PROBE_COOLDOWN_SECONDS = 0.5


class DesktopBackend:
    def __init__(self) -> None:
        self.loop: asyncio.AbstractEventLoop | None = None
        self.ui_queue: "queue.Queue[dict]" = queue.Queue()
        self.command_q: asyncio.Queue | None = None
        self.audio_q: asyncio.Queue | None = None
        self._thread = threading.Thread(target=self._thread_main, name="skydive-backend", daemon=True)
        self._closed = False
        self.ready = False

        self.tts: LocalTTS | None = None
        self.asr: LocalASR | None = None
        self.screen: ScreenController | None = None
        self.session: Session | None = None
        self.player: PcmPlayer | None = None
        self.mic_devices: list[dict] = []
        self.mic_device_index: int | None = None
        self.mic_on = False
        self.mic_stream: sd.InputStream | None = None
        self._audio_task: asyncio.Task | None = None
        self._playback_task: asyncio.Task | None = None

        # Client-side VAD / utterance capture (same logic as the former web UI).
        self._mic_pending = np.zeros(0, dtype=np.float32)
        self.speech_active = False
        self.ptt_active = False
        self.ptt_pressed = False
        self.asr_state = None
        self.utt_pcm = bytearray()
        self.last_partial = ""
        self.pre_roll: list[np.ndarray] = []
        self.noise_floor = 0.0012
        self.threshold = 0.003
        self.speech_frames = 0
        self.silence_frames = 0
        self.level_peak = 0.0
        self.level_since = time.perf_counter()
        self.mic_silent = False
        self.mic_silent_warned = False
        self._last_meter_ts = 0.0
        self._last_error_notice: dict[str, float] = {}
        # Silero VAD (sherpa-onnx) is much more selective than a plain energy gate.
        self.vad = None
        self._vad_pending = np.zeros(0, dtype=np.float32)
        self._vad_last = False
        self._vad_prev = False
        self._vad_silence_frames = 0
        # Voice gating settings (changed from the settings window, never by the model).
        # Off by default: after fixing the low-energy noise triggers with Silero VAD, a user
        # who simply says a command expects it to work. Wake-word gating is opt-in in Settings.
        self.wake_required = False
        self.barge_in_voice = False
        self._ptt_utterance = False
        self._post_playback_guard_until = 0.0
        # Text side of the TTS echo guard + short barge-in probe while TTS is playing.
        self._recent_tts_chunks: deque[str] = deque(maxlen=8)
        self._barge_probe_active = False
        self._barge_probe_pcm = bytearray()
        self._barge_probe_started = 0.0
        self._barge_probe_silence = 0
        self._barge_probe_cooldown_until = 0.0
        self._capture_paused_player = False
        # Finalization (ASR + DeepSeek refine) runs in its own task so the mic can be paused
        # instantly and cancel it, instead of leaving a half sentence to reach the LLM later.
        self._finalize_tasks: set[asyncio.Task] = set()
        self._capture_epoch = 0
        # Short-lived cache for the DeepSeek voice command/chatter verdict so repeated
        # lyrics/background lines don't trigger repeated API calls.
        self._voice_gate_cache: dict[str, tuple[float, bool, str]] = {}

        self.metrics = {
            "speech_end_sent_at": None,
            "speech_ended_at": None,
            "first_audio_ms": None,
            "asr_final_ms": None,
            "audio_ms": None,
            "refine_ms": 0,
        }
        self._pending_audio_start: float | None = None

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self._thread.start()

    def post(self, command: dict) -> None:
        if self.loop is None or self.command_q is None:
            return
        try:
            self.loop.call_soon_threadsafe(self.command_q.put_nowait, command)
        except RuntimeError:
            pass

    def shutdown(self) -> None:
        self.post({"type": "shutdown"})
        self._thread.join(timeout=4.0)

    def _thread_main(self) -> None:
        try:
            asyncio.run(self._amain())
        except Exception:
            log.exception("desktop backend loop crashed")
            self.ui_queue.put({"type": "fatal", "message": "后端异常退出，请查看 logs/desktop.log"})

    def _emit(self, event: dict) -> None:
        self.ui_queue.put(event)

    async def _amain(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.command_q = asyncio.Queue()
        self.audio_q = asyncio.Queue()
        self._emit({"type": "loading", "text": "正在加载本地语音模型（首次约 8 秒）…"})
        try:
            t0 = time.perf_counter()
            self.tts, self.asr = await asyncio.gather(
                asyncio.to_thread(LocalTTS), asyncio.to_thread(LocalASR)
            )
            self.screen = await asyncio.to_thread(ScreenController)
            self.mic_devices = await asyncio.to_thread(list_mic_devices)
            self.mic_device_index = self._default_mic_index()
            self.player = PcmPlayer(self.tts.sample_rate if self.tts else 22050)
            self.player.start()
            self.vad = await asyncio.to_thread(self._init_vad)
            self.session = Session(send=self._outgoing, tts=self.tts, tasks=TaskManager(), screen=self.screen)
            self.ready = True
            self._emit(
                {
                    "type": "ready",
                    "model": get_api_config()["model"],
                    "asr_loaded": self.asr is not None,
                    "asr_online": self.asr.online_dir.name if self.asr and self.asr.online_dir else None,
                    "asr_offline": self.asr.offline_dir.name if self.asr and self.asr.offline_dir else None,
                    "tts_loaded": self.tts is not None,
                    "tts_sample_rate": self.tts.sample_rate if self.tts else None,
                    "load_ms": round((time.perf_counter() - t0) * 1000),
                    "audio_error": self.player.error if self.player else None,
                    "guard_error": self.screen.guard.error if self.screen else None,
                    "vad_loaded": self.vad is not None,
                    "wake_required": self.wake_required,
                    "barge_in_voice": self.barge_in_voice,
                }
            )
            self._emit({"type": "mic_devices", "devices": self.mic_devices, "selected": self.mic_device_index})
            self._emit({"type": "metrics", "metrics": dict(self.metrics)})
            await self.session.emit_screen_state()
            self._audio_task = asyncio.create_task(self._audio_worker())
            self._playback_task = asyncio.create_task(self._playback_watcher())
            while not self._closed:
                cmd = await self.command_q.get()
                try:
                    await self._handle_command(cmd)
                except Exception as exc:
                    log.exception("command failed: %s", cmd.get("type"))
                    self._emit({"type": "error", "scope": "command", "message": f"{type(exc).__name__}: {exc}"})
        finally:
            await self._cleanup()

    async def _cleanup(self) -> None:
        self._closed = True
        self.mic_on = False
        self._cancel_finalizations()
        if self.mic_stream is not None:
            with contextlib.suppress(Exception):
                self.mic_stream.stop()
                self.mic_stream.close()
            self.mic_stream = None
        if self._audio_task is not None:
            self._audio_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._audio_task
        if self._playback_task is not None:
            self._playback_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._playback_task
        tasks = list(self._finalize_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.gather(*tasks, return_exceptions=True)
        if self.session is not None:
            with contextlib.suppress(Exception):
                await self.session.close()
        if self.player is not None:
            self.player.stop()

    # ------------------------------------------------------------------ commands
    async def _handle_command(self, cmd: dict) -> None:
        kind = cmd.get("type")
        if kind == "shutdown":
            self._closed = True
        elif kind == "user_text":
            await self._on_text(str(cmd.get("text") or ""))
        elif kind == "mic_on":
            await self._start_mic()
        elif kind == "mic_off":
            await self._stop_mic()
        elif kind == "ptt_down":
            asyncio.create_task(self._ptt_down())
        elif kind == "ptt_up":
            await self._ptt_up()
        elif kind == "interrupt":
            await self._interrupt()
        elif kind == "pause_ai":
            self._pause_for_user_input()
        elif kind == "resume_ai":
            self._resume_after_user_input()
        elif kind == "reset":
            await self._reset()
        elif kind == "set_mic_device":
            await self._set_mic_device(int(cmd.get("index")))
        elif kind == "set_wake_required":
            self.wake_required = bool(cmd.get("value"))
            self._emit({"type": "settings_state", "wake_required": self.wake_required,
                        "barge_in_voice": self.barge_in_voice})
            self._emit({"type": "toast", "text": "已开启唤醒词门控：说“SkyDive”或“小飞”才会响应。" if self.wake_required
                        else "已关闭唤醒词门控：任何清晰人声都会被处理。"})
        elif kind == "set_barge_in_voice":
            self.barge_in_voice = bool(cmd.get("value"))
            self._emit({"type": "settings_state", "wake_required": self.wake_required,
                        "barge_in_voice": self.barge_in_voice})
            self._emit({"type": "toast", "text": "已允许播放中语音打断（建议戴耳机）。" if self.barge_in_voice
                        else "已关闭播放中语音打断（外放更稳，按住说话仍可打断）。"})
        elif kind in {
            "screen_share_start", "screen_share_stop", "allow_input", "cancel_task",
        }:
            assert self.session is not None
            await self.session.handle_event(cmd)
        else:
            self._emit({"type": "error", "scope": "command", "message": f"未知命令：{kind}"})

    def _init_vad(self):
        path = settings.models_dir / "vad" / "silero_vad.onnx"
        if not path.exists():
            log.warning("Silero VAD model not found at %s; falling back to energy VAD", path)
            return None
        try:
            import sherpa_onnx

            cfg = sherpa_onnx.VadModelConfig()
            cfg.silero_vad.model = str(path)
            cfg.silero_vad.threshold = 0.5
            cfg.silero_vad.min_silence_duration = 0.45
            cfg.silero_vad.min_speech_duration = 0.15
            cfg.silero_vad.window_size = 512
            cfg.sample_rate = 16000
            cfg.num_threads = 1
            if not cfg.validate():
                log.warning("Silero VAD config validation failed")
                return None
            vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=30)
            log.info("Silero VAD loaded: %s", path)
            return vad
        except Exception:
            log.exception("Silero VAD load failed; falling back to energy VAD")
            return None

    def _reset_vad_state(self) -> None:
        self._vad_pending = np.zeros(0, dtype=np.float32)
        self._vad_last = False
        self._vad_prev = False
        self._vad_silence_frames = 0
        if self.vad is not None:
            with contextlib.suppress(Exception):
                self.vad.reset()

    def _cancel_finalizations(self) -> None:
        self._capture_epoch += 1
        for task in list(self._finalize_tasks):
            if not task.done():
                task.cancel()

    @staticmethod
    def _has_wake_word(text: str) -> bool:
        norm = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", text.lower())
        wake_keys = (
            "skydive", "斯凯代夫", "斯凯戴夫", "斯凯达夫", "sky戴夫",
            "小飞", "小非", "小菲", "晓飞", "小飞同学",
        )
        return any(k in norm for k in wake_keys)

    def _ai_turn_active(self) -> bool:
        session = self.session
        try:
            task = getattr(session, "_turn", None)
            return task is not None and not task.done()
        except Exception:
            return False

    def _voice_gate_context(self) -> str:
        if self.session is None:
            return ""
        from .voice_intent import build_dialog_context
        return build_dialog_context(self.session.messages)

    async def _voice_resolve_command(self, text: str) -> tuple[bool, str]:
        """Let DeepSeek decide whether a voice transcript is a command or chatter.

        Returns (accepted, command). For mixed speech the judge extracts only the
        user's command; pure background chatter/music/noise is ignored. PTT, typed
        input and wake-word gating are handled by callers before/after this gate.
        """
        if not bool(getattr(settings, "voice_intent_gate", True)):
            diag.log_event("voice", "intent_judge", accepted=True, gate="disabled", text=text[:300])
            return True, text
        norm = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", text.lower())
        if not norm:
            return False, ""
        active_turn = self._ai_turn_active()
        key = f"{norm}|{1 if active_turn else 0}"
        now = time.monotonic()
        cached = self._voice_gate_cache.get(key)
        if cached is not None and cached[0] > now:
            return cached[1], cached[2]
        from .voice_intent import judge_voice_intent
        result = await judge_voice_intent(
            text, self._voice_gate_context(), active_turn=active_turn
        )
        confidence = float(result.get("confidence") or 0.0)
        raw_command = str(result.get("command") or "").strip()
        accepted = bool(result.get("accept")) and confidence >= 0.55
        command = raw_command if confidence >= 0.55 and result.get("valid", True) else ""
        if not accepted and command:
            # The judge extracted a command but was conservative about accept; trust it.
            accepted = True
        if accepted and not command:
            command = text
        if not accepted:
            command = ""
        log.info(
            "voice command judge accept=%s conf=%.2f reason=%s raw=%s command=%s",
            accepted, confidence, str(result.get("reason") or "")[:60],
            text[:64], command[:64],
        )
        diag.log_event(
            "voice", "intent_judge", accepted=accepted, confidence=round(confidence, 3),
            reason=str(result.get("reason") or "")[:200], text=text[:300],
            command=command[:300], cached=False,
        )
        # Rejections stay cached briefly to stop repeated song/TV lines from calling
        # the API every few seconds; acceptances are cached only very briefly.
        ttl = 5.0 if not accepted else 2.0
        self._voice_gate_cache[key] = (now + ttl, accepted, command)
        if len(self._voice_gate_cache) > 200:
            for old_key in [k for k, value in self._voice_gate_cache.items() if value[0] <= now]:
                self._voice_gate_cache.pop(old_key, None)
        return accepted, command

    async def _on_text(self, text: str) -> None:
        text = text.strip()
        if not text or self.session is None:
            return
        if self.player is not None:
            self.player.clear()
        self._capture_paused_player = False
        self._reset_barge_probe()
        self._recent_tts_chunks.clear()
        self._pending_audio_start = None
        self.metrics.update(first_audio_ms=None, asr_final_ms=None, audio_ms=None, refine_ms=0,
                            speech_end_sent_at=None, speech_ended_at=None)
        self._emit({"type": "metrics", "metrics": dict(self.metrics)})
        await self.session.on_user_utterance(text)

    async def _interrupt(self) -> None:
        if self.player is not None:
            self.player.clear()
        self._capture_paused_player = False
        self._reset_barge_probe()
        if self.session is not None:
            await self.session.cancel_turn()
        self._emit({"type": "interrupted"})

    def _pause_for_user_input(self) -> None:
        """Temporarily pause TTS and AI tool execution while the text box is in use."""
        if self.player is not None:
            self.player.pause()
        if self.session is not None:
            self.session.pause_turn()

    def _resume_after_user_input(self) -> None:
        """Continue the paused turn when the text box closes without submitting text."""
        if self.session is not None:
            self.session.resume_turn()
        if self.player is not None:
            self.player.resume()

    async def _reset(self) -> None:
        if self.player is not None:
            self.player.clear()
        self._capture_paused_player = False
        self._reset_barge_probe()
        self._recent_tts_chunks.clear()
        self._cancel_finalizations()
        self.speech_active = False
        self.ptt_active = False
        self.ptt_pressed = False
        self._ptt_utterance = False
        self.utt_pcm = bytearray()
        self.last_partial = ""
        self.asr_state = self.asr.new_state() if self.asr is not None and self.asr.online else None
        self._reset_vad_state()
        if self.session is not None:
            self.session.user_speaking = False
        self.metrics.update(first_audio_ms=None, asr_final_ms=None, audio_ms=None, refine_ms=0,
                            speech_end_sent_at=None, speech_ended_at=None)
        self._pending_audio_start = None
        if self.session is not None:
            await self.session.handle_event({"type": "reset"})
        self._emit({"type": "metrics", "metrics": dict(self.metrics)})

    # ------------------------------------------------------------------ microphone
    def _default_mic_index(self) -> int | None:
        indices = [d["index"] for d in self.mic_devices]
        if not indices:
            return None
        try:
            default_idx = int(sd.default.device[0])
        except Exception:
            default_idx = None
        if default_idx in indices:
            return default_idx
        for d in self.mic_devices:
            if "Realtek" in d["name"]:
                return d["index"]
        return indices[0]

    def _mic_device_name(self, index: int | None = None) -> str:
        idx = self.mic_device_index if index is None else index
        for d in self.mic_devices:
            if d["index"] == idx:
                return d["name"]
        return "未知麦克风"

    async def _start_mic(self) -> None:
        if self.mic_on:
            return
        if self.mic_device_index is None:
            self._emit({"type": "error", "scope": "mic", "message": "没有找到可用的麦克风输入设备。"})
            return
        try:
            assert self.loop is not None
            device_index = self.mic_device_index

            def callback(indata, frames, time_info, status):
                if not self.mic_on:
                    return
                chunk = indata[:, 0].copy()
                try:
                    self.loop.call_soon_threadsafe(self.audio_q.put_nowait, chunk)
                except RuntimeError:
                    pass

            self.mic_stream = sd.InputStream(
                device=device_index, samplerate=16000, channels=1, dtype="float32",
                blocksize=0, callback=callback,
            )
            self.mic_on = True
            self.mic_stream.start()
            diag.log_event("mic", "started", device=self._mic_device_name(), index=device_index)
            # reset VAD/utterance state
            self.noise_floor = 0.0012
            self.threshold = 0.003
            self.speech_active = False
            self.ptt_active = False
            self.ptt_pressed = False
            self._ptt_utterance = False
            self.pre_roll = []
            self._mic_pending = np.zeros(0, dtype=np.float32)
            self._reset_vad_state()
            self._post_playback_guard_until = 0.0
            self.noise_floor = 0.0012
            self.mic_silent = False
            self.mic_silent_warned = False
            self.level_peak = 0.0
            self.level_since = time.perf_counter()
            self.last_partial = ""
            if self.asr is not None and self.asr.online:
                self.asr_state = self.asr.new_state()
            while self.audio_q is not None and not self.audio_q.empty():
                self.audio_q.get_nowait()
            self._emit({"type": "mic_state", "on": True, "device": self._mic_device_name(), "index": device_index})
            self._emit({"type": "toast", "text": f"麦克风已开启：{self._mic_device_name()}。没反应请换输入设备或按住“按住说话”。", "level": "info"})
        except Exception as exc:
            self.mic_on = False
            with contextlib.suppress(Exception):
                if self.mic_stream is not None:
                    self.mic_stream.close()
            self.mic_stream = None
            log.exception("mic start failed")
            self._emit({"type": "mic_state", "on": False, "device": self._mic_device_name(), "index": self.mic_device_index})
            self._emit({"type": "error", "scope": "mic", "message": f"无法开启麦克风：{type(exc).__name__}: {exc}"})

    async def _stop_mic(self) -> None:
        # Pause must take effect IMMEDIATELY: discard the in-flight utterance instead of
        # waiting for ASR refinement/LLM; no transcript is sent while pausing.
        self.mic_on = False
        self._cancel_finalizations()
        self._pending_audio_start = None
        self.ptt_active = False
        self.ptt_pressed = False
        self._ptt_utterance = False
        self.speech_active = False
        self.mic_silent = False
        self.pre_roll = []
        self._mic_pending = np.zeros(0, dtype=np.float32)
        self.utt_pcm = bytearray()
        self.last_partial = ""
        self.asr_state = self.asr.new_state() if self.asr is not None and self.asr.online else None
        self._reset_vad_state()
        self._reset_barge_probe()
        self._resume_capture_paused_player()
        if self.mic_stream is not None:
            with contextlib.suppress(Exception):
                self.mic_stream.stop()
                self.mic_stream.close()
            self.mic_stream = None
        if self.audio_q is not None:
            while not self.audio_q.empty():
                self.audio_q.get_nowait()
        if self.session is not None:
            self.session.user_speaking = False
        self._emit({"type": "mic_state", "on": False, "device": self._mic_device_name(), "index": self.mic_device_index})
        diag.log_event("mic", "stopped")

    async def _set_mic_device(self, index: int) -> None:
        was_on = self.mic_on
        if was_on:
            await self._stop_mic()
        self.mic_device_index = index
        self._emit({"type": "mic_devices", "devices": self.mic_devices, "selected": self.mic_device_index})
        if was_on:
            await self._start_mic()

    async def _ptt_down(self) -> None:
        self.ptt_pressed = True
        if not self.mic_on:
            await self._start_mic()
        if not self.ptt_pressed or not self.mic_on or self.ptt_active:
            return
        self.ptt_active = True
        self._ptt_utterance = True
        if not self.speech_active:
            await self._begin_speech()

    async def _ptt_up(self) -> None:
        self.ptt_pressed = False
        if not self.ptt_active:
            return
        if self.speech_active:
            await self._end_speech()
        self.ptt_active = False

    # ------------------------------------------------------------------ outgoing events
    async def _playback_watcher(self) -> None:
        """Tell the UI when TTS playback starts/stops, even while the microphone is off."""
        last = False
        try:
            while not self._closed:
                await asyncio.sleep(0.1)
                cur = self.player.is_playing() if self.player is not None else False
                if cur != last:
                    last = cur
                    if not cur:
                        # ignore the tail of our own TTS that is still reverberating in the mic
                        self._post_playback_guard_until = time.perf_counter() + 0.28
                    diag.log_event("tts", "playback", playing=cur,
                                   speech_active=self.speech_active,
                                   capture_paused_player=self._capture_paused_player)
                    self._emit({"type": "playing_state", "playing": cur, "speech_active": self.speech_active})
        except asyncio.CancelledError:
            raise

    async def _outgoing(self, event: dict) -> None:
        """Session.send target: play TTS locally, forward lightweight events to Tk."""
        if self._closed:
            return
        if event.get("type") == "audio":
            pcm = base64.b64decode(event.get("pcm_base64") or "")
            sr = int(event.get("sample_rate") or (self.tts.sample_rate if self.tts else 22050))
            tts_text = str(event.get("text") or "").strip()
            if tts_text:
                self._recent_tts_chunks.append(tts_text)
            diag.log_event("tts", "audio", text=tts_text[:300], sample_rate=sr,
                           duration_ms=round(len(pcm) / 2 / sr * 1000),
                           speech_active=self.speech_active,
                           barge_probe=self._barge_probe_active)
            if self.player is not None:
                self.player.enqueue(pcm)
                if self.speech_active and not self._barge_probe_active:
                    # User is mid-utterance while new TTS arrives: let them finish and
                    # pause the new speech; resume if their words turn out to be chatter.
                    self.player.pause()
                    self._capture_paused_player = True
            if self._pending_audio_start is not None:
                self.metrics["first_audio_ms"] = (time.perf_counter() - self._pending_audio_start) * 1000
                self._pending_audio_start = None
                self._emit({"type": "metrics", "metrics": dict(self.metrics)})
            self._emit({
                "type": "audio_meta", "turn_id": event.get("turn_id"), "seq": event.get("seq"),
                "text": event.get("text"), "sample_rate": sr,
                "duration_ms": round(len(pcm) / 2 / sr * 1000),
            })
            return
        self._emit(event)

    # ------------------------------------------------------------------ audio VAD / ASR
    async def _audio_worker(self) -> None:
        assert self.audio_q is not None
        try:
            while not self._closed:
                chunk = await self.audio_q.get()
                if not self.mic_on:
                    continue
                chunk = np.clip(np.asarray(chunk, dtype=np.float32).reshape(-1) * MIC_GAIN, -1.0, 1.0)
                if self._mic_pending.size:
                    chunk = np.concatenate([self._mic_pending, chunk])
                offset = 0
                while len(chunk) - offset >= FRAME_SAMPLES and self.mic_on:
                    frame = chunk[offset:offset + FRAME_SAMPLES]
                    offset += FRAME_SAMPLES
                    await self._process_frame(frame)
                self._mic_pending = chunk[offset:].copy()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("audio worker crashed")
            self._emit({"type": "error", "scope": "audio", "message": "音频处理异常，请查看 logs/desktop.log"})

    async def _process_frame(self, frame: np.ndarray) -> None:
        rms = float(np.sqrt(np.mean(frame * frame)))
        now = time.perf_counter()
        playing = self.player.is_playing() if self.player is not None else False
        # Watchdog + meter values are maintained in both VAD modes.
        if not self.speech_active:
            self.level_peak = max(self.level_peak, rms)
            if now - self.level_since > 1.8:
                silent = self.level_peak < 0.0008
                if silent != self.mic_silent:
                    self.mic_silent = silent
                    self._emit({"type": "mic_silent", "silent": silent})
                if silent and not self.mic_silent_warned:
                    self.mic_silent_warned = True
                    self._emit({"type": "toast", "text": "麦克风几乎没有声音。请选择正确的输入设备，或按住“按住说话”试试。", "level": "warn"})
                if not silent:
                    self.mic_silent_warned = False
                self.level_peak = 0.0
                self.level_since = now
            if rms < self.noise_floor:
                self.noise_floor = self.noise_floor * 0.95 + rms * 0.05
            else:
                self.noise_floor = self.noise_floor * 0.998 + rms * 0.002
            self.noise_floor = max(0.0003, min(0.03, self.noise_floor))
            echo_guard = 1.5 if playing else 1.0
            self.threshold = max(0.0022, self.noise_floor * 2.2) * echo_guard
            self.pre_roll.append(np.clip(frame, -1, 1).astype(np.float32))
            if len(self.pre_roll) > PRE_ROLL_FRAMES:
                self.pre_roll.pop(0)

        if self.vad is not None:
            # Primary path: Silero VAD on 512-sample windows (32 ms). It rejects keyboard,
            # fan, breath and other non-speech noise that used to trip the energy gate.
            if self._vad_pending.size:
                self._vad_pending = np.concatenate([self._vad_pending, frame])
            else:
                self._vad_pending = frame.astype(np.float32, copy=True)
            while len(self._vad_pending) >= 512:
                window = self._vad_pending[:512].astype(np.float32)
                self._vad_pending = self._vad_pending[512:]
                self.vad.accept_waveform(window)
                self._vad_last = bool(self.vad.is_speech_detected())
            speech_now = self._vad_last
            rising = speech_now and not self._vad_prev
            self._vad_prev = speech_now
            if not self.speech_active:
                if self._barge_probe_active:
                    await self._collect_barge_probe(frame, speech_now)
                else:
                    # Only auto-barge during TTS when the user enabled it in Settings.
                    # A rising edge starts a short probe first; full capture/cancel only
                    # happens after ASR + DeepSeek confirm a real user command.
                    allowed = (
                        not self._finalize_tasks
                        and (self.ptt_pressed
                        or (not playing and now >= self._post_playback_guard_until)
                        or (playing and self.barge_in_voice and now >= self._post_playback_guard_until))
                    )
                    # Without headphones the VAD stays "speech" continuously because it
                    # hears our own TTS; there is no new rising edge for the user's voice.
                    # Therefore while playing we also sample short probes periodically
                    # (guarded by the probe cooldown/echo checks) so a real command spoken
                    # over external speakers can still be discovered and interrupt.
                    periodic_probe = bool(
                        playing and not self.ptt_pressed and self.barge_in_voice
                        and self.ready and not self._finalize_tasks
                        and speech_now and now >= self._barge_probe_cooldown_until
                    )
                    if (rising and self.ready and allowed) or periodic_probe:
                        if playing and not self.ptt_pressed:
                            self._start_barge_probe(periodic=periodic_probe and not rising)
                        else:
                            await self._begin_speech()
            else:
                await self._feed_asr((np.clip(frame, -1, 1) * 32767).astype("<i2").tobytes())
                if not self.ptt_active:
                    if speech_now:
                        self._vad_silence_frames = 0
                    else:
                        self._vad_silence_frames += 1
                    if self._vad_silence_frames >= 3:
                        await self._end_speech()
        else:
            # Fallback energy VAD (only if the Silero model failed to load).
            if not self.speech_active:
                loud = rms > max(0.0015, self.noise_floor * 1.8)
                if self._barge_probe_active:
                    await self._collect_barge_probe(frame, loud)
                else:
                    allowed = (
                        not self._finalize_tasks
                        and (self.ptt_pressed
                        or (not playing and now >= self._post_playback_guard_until)
                        or (playing and self.barge_in_voice and now >= self._post_playback_guard_until))
                    )
                    if rms > self.threshold:
                        self.speech_frames += 1
                    else:
                        self.speech_frames = 0
                    periodic_probe = bool(
                        playing and not self.ptt_pressed and self.barge_in_voice
                        and self.ready and not self._finalize_tasks
                        and loud and now >= self._barge_probe_cooldown_until
                    )
                    if ((self.speech_frames >= SPEECH_TRIGGER_FRAMES + 2 and self.ready and allowed)
                            or periodic_probe):
                        if playing and not self.ptt_pressed:
                            self._start_barge_probe(periodic=periodic_probe)
                        else:
                            await self._begin_speech()
            else:
                await self._feed_asr((np.clip(frame, -1, 1) * 32767).astype("<i2").tobytes())
                if not self.ptt_active:
                    loud = rms > max(0.0015, self.noise_floor * 1.8)
                    if loud:
                        self.silence_frames = 0
                    else:
                        self.silence_frames += 1
                    if self.silence_frames >= HANGOVER_FRAMES:
                        await self._end_speech()
        if now - self._last_meter_ts > 0.18:
            self._last_meter_ts = now
            self._emit({
                "type": "meter", "rms": rms, "threshold": self.threshold, "noise": self.noise_floor,
                "speech_active": self.speech_active, "ptt": self.ptt_active,
                "playing": self.player.is_playing() if self.player is not None else False,
                "mic_silent": self.mic_silent,
            })

    async def _begin_speech(self) -> None:
        if self.speech_active:
            return
        self.speech_active = True
        self.speech_frames = 0
        self.silence_frames = 0
        self._vad_silence_frames = 0
        if not self.ptt_active:
            self._ptt_utterance = False
        self.last_partial = ""
        self.utt_pcm = bytearray()
        self.mic_silent = False
        self.level_peak = 0.0
        self.level_since = time.perf_counter()
        self.asr_state = self.asr.new_state() if self.asr is not None and self.asr.online else None
        self.metrics.update(first_audio_ms=None, asr_final_ms=None, audio_ms=None, refine_ms=0,
                            speech_end_sent_at=None, speech_ended_at=None)
        self._pending_audio_start = None
        # PTT while the AI is speaking: pause TTS so the user's voice is captured
        # cleanly. If the utterance turns out to be chatter/echo, playback resumes.
        if self.player is not None and self.player.is_playing():
            self.player.pause()
            self._capture_paused_player = True
        diag.log_event("voice", "speech_begin", ptt=bool(self.ptt_pressed),
                       playing=bool(self.player.is_playing() if self.player is not None else False),
                       capture_paused_player=self._capture_paused_player)
        if self.session is not None:
            # Speaking must not cancel or pause the AI. The current task keeps running
            # (mouse/TTS continue) until the final transcript is judged to be a real
            # command; only then on_user_utterance replaces the turn. Background chatter
            # and the AI's own voice are ignored after DeepSeek's judgment.
            await self.session.handle_event({"type": "user_speech_begin"})
        self._emit({"type": "speech_started"})
        for frame in self.pre_roll:
            await self._feed_asr((frame * 32767).astype("<i2").tobytes())
        self.pre_roll = []

    # ------------------------------------------------------------- echo-safe barge-in
    def _reset_barge_probe(self) -> None:
        self._barge_probe_active = False
        self._barge_probe_pcm = bytearray()
        self._barge_probe_started = 0.0
        self._barge_probe_silence = 0

    def _start_barge_probe(self, periodic: bool = False) -> None:
        """Short ASR probe while TTS is playing (does not interrupt AI yet)."""
        if self._barge_probe_active:
            return
        now = time.perf_counter()
        self._barge_probe_active = True
        self._barge_probe_pcm = bytearray()
        for frame in self.pre_roll[-3:]:
            self._barge_probe_pcm.extend((np.clip(frame, -1, 1) * 32767).astype("<i2").tobytes())
        self._barge_probe_started = now
        self._barge_probe_silence = 0
        self._barge_probe_cooldown_until = now + BARGE_PROBE_COOLDOWN_SECONDS
        diag.log_event("voice", "probe_start", periodic=bool(periodic),
                       playing=True, barge_in_voice=self.barge_in_voice,
                       tts_chunks=len(self._recent_tts_chunks))

    async def _collect_barge_probe(self, frame: np.ndarray, speech_now: bool) -> None:
        if not self._barge_probe_active:
            return
        self._barge_probe_pcm.extend((np.clip(frame, -1, 1) * 32767).astype("<i2").tobytes())
        if speech_now:
            self._barge_probe_silence = 0
        else:
            self._barge_probe_silence += 1
        duration = time.perf_counter() - self._barge_probe_started
        if duration >= BARGE_PROBE_MAX_SECONDS or self._barge_probe_silence >= BARGE_PROBE_SILENCE_FRAMES:
            await self._finish_barge_probe()

    async def _finish_barge_probe(self) -> None:
        """ASR + echo/text checks + DeepSeek judge; cancel TTS only for a real command."""
        if not self._barge_probe_active:
            return
        pcm = bytes(self._barge_probe_pcm)
        self._reset_barge_probe()
        self._barge_probe_cooldown_until = time.perf_counter() + BARGE_PROBE_COOLDOWN_SECONDS
        duration = len(pcm) / 32000.0
        diag.log_event("voice", "probe_end", duration_ms=round(duration * 1000),
                       playing=bool(self.player.is_playing() if self.player is not None else False))
        if duration < BARGE_PROBE_MIN_SECONDS or self.asr is None:
            diag.log_event("voice", "probe_ignored", reason="too_short_or_no_asr")
            return
        try:
            # Add a little silence so the offline model has a clean tail to finish.
            candidate = str(await asyncio.to_thread(
                self.asr.decode_final, pcm + b"\x00\x00" * 3200
            ) or "").strip()
        except Exception:
            log.exception("barge-probe decode failed")
            diag.log_event("voice", "probe_error", stage="asr")
            return
        diag.log_event("voice", "asr_candidate", text=candidate[:300])
        if not candidate or not is_meaningful_barge_in(candidate):
            diag.log_event("voice", "probe_ignored", reason="empty_or_filler", text=candidate[:120])
            log.info("ignored non-meaningful barge probe: %s", candidate[:60])
            return
        if looks_like_echo(candidate, list(self._recent_tts_chunks)):
            diag.log_event("voice", "probe_ignored", reason="echo", text=candidate[:120])
            log.info("ignored self-echo barge probe: %s", candidate[:60])
            return
        # The ASR text looks like real speech from the user (not our echo). Pause
        # playback while DeepSeek decides; resume if it is only chatter.
        if self.player is not None and self.player.is_playing():
            self.player.pause()
            self._capture_paused_player = True
        diag.log_event("voice", "tts_paused_for_judge", candidate=candidate[:120])
        accepted, command = await self._voice_resolve_command(candidate)
        if not accepted or not command.strip():
            self._resume_capture_paused_player()
            diag.log_event("voice", "probe_ignored", reason="judge_rejected", text=candidate[:120])
            log.info("ignored non-command barge probe: %s", candidate[:60])
            return
        # Confirmed user command while TTS was playing: stop the speech/old turn and
        # handle this command as a new user utterance (Session cancels the old turn).
        if self.player is not None:
            self.player.clear()
        self._capture_paused_player = False
        self._recent_tts_chunks.clear()
        ended = time.perf_counter()
        self.metrics.update(speech_ended_at=ended, asr_final_ms=0.0, refine_ms=0,
                            audio_ms=round(len(pcm) / 32))
        self._emit({
            "type": "asr_final", "text": command, "stream_text": candidate,
            "final_text": candidate, "refine_ms": 0, "audio_ms": round(len(pcm) / 32),
        })
        self._emit({"type": "metrics", "metrics": dict(self.metrics)})
        diag.log_event("voice", "barge_accepted", command=command[:300], candidate=candidate[:300])
        if self.session is not None:
            self.session.user_speaking = False
            await self.session.on_user_utterance(command)
        log.info("accepted voice barge-in after echo/text checks: %s", command[:80])

    def _resume_capture_paused_player(self) -> None:
        if self._capture_paused_player and self.player is not None:
            self.player.resume()
        self._capture_paused_player = False

    async def _feed_asr(self, pcm_bytes: bytes) -> None:
        if not pcm_bytes:
            return
        self.utt_pcm.extend(pcm_bytes)
        if self.asr_state is None or self.asr is None:
            return
        try:
            text = self.asr.accept_pcm(self.asr_state, pcm_bytes)
        except Exception:
            log.exception("online ASR failed")
            return
        if text and text != self.last_partial:
            self.last_partial = text
            # When wake-word gating is on, do not display random nearby speech in the UI.
            if not self.wake_required or self._ptt_utterance or self._has_wake_word(text):
                self._emit({"type": "asr_partial", "text": text})

    async def _end_speech(self) -> None:
        if not self.speech_active:
            return
        self.speech_active = False
        self.ptt_active = False
        self.mic_silent = False
        self.level_peak = 0.0
        self.level_since = time.perf_counter()
        ended = time.perf_counter()
        self.metrics["speech_end_sent_at"] = ended
        self.metrics["speech_ended_at"] = ended
        self._pending_audio_start = ended
        pcm = bytes(self.utt_pcm)
        stream_text = self.last_partial
        asr_state = self.asr_state
        epoch = self._capture_epoch
        ptt_utterance = self._ptt_utterance
        self.utt_pcm = bytearray()
        self.last_partial = ""
        self._ptt_utterance = False
        self.asr_state = self.asr.new_state() if self.asr is not None and self.asr.online else None
        self._reset_vad_state()
        task = asyncio.create_task(self._finalize_utterance(pcm, stream_text, asr_state, epoch, ptt_utterance))
        self._finalize_tasks.add(task)
        task.add_done_callback(self._finalize_tasks.discard)

    async def _finalize_utterance(self, pcm: bytes, stream_text: str, asr_state, epoch: int,
                                  ptt_utterance: bool) -> None:
        final_text = ""
        if self.asr is not None and asr_state is not None:
            try:
                stream_text = await asyncio.to_thread(self.asr.finish_stream, asr_state) or stream_text
            except Exception:
                log.exception("finish_stream failed")
        if epoch != self._capture_epoch:
            return
        if self.asr is not None and pcm:
            try:
                final_text = await asyncio.to_thread(self.asr.decode_final, pcm) or ""
            except Exception:
                log.exception("offline decode failed")
        if epoch != self._capture_epoch:
            return
        text = final_text or stream_text
        refine_ms = 0
        if settings.deepseek_asr_refine and pcm:
            t0 = time.perf_counter()
            try:
                refined = await self._refine_asr(pcm)
                refine_ms = round((time.perf_counter() - t0) * 1000)
                if refined:
                    text = refined
            except Exception as exc:
                log.warning("DeepSeek ASR refine failed: %s: %s", type(exc).__name__, exc)
                self._emit({"type": "toast", "text": "DeepSeek 最终校正暂时失败，已回退到本地识别结果"})
        if epoch != self._capture_epoch:
            return
        ended = self.metrics.get("speech_ended_at") or time.perf_counter()
        audio_ms = round(len(pcm) / 32)
        self.metrics["audio_ms"] = audio_ms
        self.metrics["refine_ms"] = refine_ms
        self.metrics["asr_final_ms"] = (time.perf_counter() - ended) * 1000
        diag.log_event("voice", "asr_final", text=text[:300], audio_ms=audio_ms,
                       refine_ms=refine_ms, ptt=bool(ptt_utterance))
        ignored = bool(text.strip()) and self.wake_required and not ptt_utterance and not self._has_wake_word(text)
        if ignored:
            self._pending_audio_start = None
            self._resume_capture_paused_player()
            self._emit({"type": "utterance_ignored", "text": text})
            self._emit({"type": "metrics", "metrics": dict(self.metrics)})
            if self.session is not None:
                self.session.user_speaking = False
            diag.log_event("voice", "utterance_ignored", reason="wake_word", text=text[:200])
            log.info("ignored utterance without wake word (%d chars)", len(text))
            return
        # DeepSeek command-vs-chatter judgment for all voice transcripts (automatic
        # listening and push-to-talk, including music playing in the room). Pure
        # chatter/music/noise is ignored without a reply; mixed speech keeps only the
        # user's command. Typed text never passes through here.
        if text.strip() and bool(getattr(settings, "voice_intent_gate", True)):
            accepted, command = await self._voice_resolve_command(text)
            if epoch != self._capture_epoch:
                return
            if not accepted:
                self._pending_audio_start = None
                self._resume_capture_paused_player()
                self._emit({"type": "utterance_ignored", "text": text, "reason": "not_addressed"})
                self._emit({"type": "metrics", "metrics": dict(self.metrics)})
                if self.session is not None:
                    self.session.user_speaking = False
                diag.log_event("voice", "utterance_ignored", reason="judge_rejected", text=text[:200])
                log.info("ignored background/chatter voice (%d chars)", len(text))
                return
            if command.strip() and command.strip() != text.strip():
                log.info("extracted user command from mixed speech: %s", command[:80])
                text = command.strip()
        self._emit({
            "type": "asr_final", "text": text, "stream_text": stream_text, "final_text": final_text,
            "refine_ms": refine_ms, "audio_ms": audio_ms,
        })
        self._emit({"type": "metrics", "metrics": dict(self.metrics)})
        if self.session is not None:
            self.session.user_speaking = False
            if text.strip():
                diag.log_event("voice", "command_final", text=text[:300])
                if self.player is not None:
                    self.player.clear()
                self._capture_paused_player = False
                self._recent_tts_chunks.clear()
                await self.session.on_user_utterance(text)
            else:
                self._resume_capture_paused_player()
                await self.session.handle_event({"type": "speech_end"})

    async def _refine_asr(self, pcm: bytes) -> str:
        import httpx

        wav = pcm16_to_wav(pcm, 16000)
        api_cfg = get_api_config()
        headers = {"Authorization": f"Bearer {api_cfg['api_key']}"}
        url = f"{api_cfg['base_url'].rstrip('/')}/v1/tools/asr"
        last_exc: Exception | None = None
        timeout = httpx.Timeout(45.0, connect=10.0)
        for attempt in range(2):
            try:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    r = await client.post(url, headers=headers, files={"file": ("utterance.wav", wav, "audio/wav")})
                    r.raise_for_status()
                    return str(r.json().get("text", "")).strip()
            except Exception as exc:
                last_exc = exc
                if attempt == 0:
                    await asyncio.sleep(0.3)
        assert last_exc is not None
        raise last_exc
