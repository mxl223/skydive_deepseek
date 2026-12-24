"""FastAPI server: WebSocket voice pipeline + static UI."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .asr import LocalASR, pcm16_to_wav
from .config import get_api_config, settings
from .deepseek import DeepSeekClient
from .screen import ScreenController
from .session import Session
from .tasks import TaskManager
from .tts import LocalTTS

log = logging.getLogger("skydive")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

FRONTEND_DIR = settings.root / "frontend"


async def refine_with_deepseek(pcm: bytes) -> str:
    """Optional high-accuracy final transcript from DeepSeek's file ASR endpoint."""
    import httpx

    wav = pcm16_to_wav(pcm, 16000)
    api_cfg = get_api_config()
    headers = {"Authorization": f"Bearer {api_cfg['api_key']}"}
    timeout = httpx.Timeout(45.0, connect=10.0)
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                r = await client.post(
                    f"{api_cfg['base_url'].rstrip('/')}/v1/tools/asr",
                    headers=headers,
                    files={"file": ("utterance.wav", wav, "audio/wav")},
                )
                r.raise_for_status()
                return str(r.json().get("text", "")).strip()
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                await asyncio.sleep(0.3)
    assert last_exc is not None
    raise last_exc


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.tts = None
    app.state.asr = None
    app.state.load_errors = []
    if settings.tts_engine == "local":
        try:
            t0 = time.perf_counter()
            app.state.tts = await asyncio.to_thread(LocalTTS)
            log.info("Local TTS loaded in %.0f ms (sr=%s, speakers=%s)", (time.perf_counter() - t0) * 1000,
                     app.state.tts.sample_rate, app.state.tts.num_speakers)
        except Exception as exc:
            log.warning("Local TTS unavailable: %s", exc)
            app.state.load_errors.append(f"tts: {exc}")
    if settings.asr_engine == "local":
        try:
            t0 = time.perf_counter()
            app.state.asr = await asyncio.to_thread(LocalASR)
            log.info(
                "Local ASR loaded in %.0f ms (online=%s, offline=%s)",
                (time.perf_counter() - t0) * 1000,
                app.state.asr.online_dir.name if app.state.asr.online_dir else None,
                app.state.asr.offline_dir.name if app.state.asr.offline_dir else None,
            )
        except Exception as exc:
            log.warning("Local ASR unavailable: %s", exc)
            app.state.load_errors.append(f"asr: {exc}")
    yield


app = FastAPI(title="SkyDive DeepSeek", lifespan=lifespan)
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/")
async def index():
    return FileResponse(FRONTEND_DIR / "index.html")


@app.get("/api/health")
async def health():
    asr = getattr(app.state, "asr", None)
    tts = getattr(app.state, "tts", None)
    return {
        "ok": True,
        "model": get_api_config()["model"],
        "asr": {
            "engine": settings.asr_engine,
            "loaded": asr is not None,
            "online": asr.online_dir.name if asr and asr.online_dir else None,
            "offline": asr.offline_dir.name if asr and asr.offline_dir else None,
        },
        "tts": {
            "engine": settings.tts_engine,
            "loaded": tts is not None,
            "model": tts.model_dir.name if tts else None,
            "sample_rate": tts.sample_rate if tts else None,
        },
        "load_errors": getattr(app.state, "load_errors", []),
    }


@app.websocket("/ws")
async def ws_endpoint(websocket: WebSocket):
    await websocket.accept()
    send_lock = asyncio.Lock()

    async def send(event: dict) -> None:
        async with send_lock:
            await websocket.send_json(event)

    tts = getattr(app.state, "tts", None)
    asr: LocalASR | None = getattr(app.state, "asr", None)
    screen = None
    try:
        screen = await asyncio.to_thread(ScreenController)
    except Exception as exc:
        log.warning("Screen features unavailable: %s: %s", type(exc).__name__, exc)
    session = Session(send=send, tts=tts, screen=screen)
    state = asr.new_state() if asr and asr.online else None
    last_partial = ""
    utt_pcm = bytearray()
    speaking_capture = False

    await send(
        {
            "type": "ready",
            "model": get_api_config()["model"],
            "asr_loaded": bool(asr),
            "asr_online": asr.online_dir.name if asr and asr.online_dir else None,
            "asr_offline": asr.offline_dir.name if asr and asr.offline_dir else None,
            "tts_loaded": tts is not None,
            "tts_sample_rate": tts.sample_rate if tts else None,
            "input_sample_rate": settings.sample_rate,
        }
    )
    await session.emit_screen_state()

    async def finalize_utterance() -> None:
        nonlocal state, last_partial, utt_pcm, speaking_capture
        if not speaking_capture:
            return
        speaking_capture = False
        pcm = bytes(utt_pcm)
        stream_text = last_partial
        final_text = ""
        if asr is not None:
            if state is not None:
                try:
                    stream_text = await asyncio.to_thread(asr.finish_stream, state) or stream_text
                except Exception as exc:
                    log.warning("finish_stream failed: %s", exc)
            try:
                final_text = await asyncio.to_thread(asr.decode_final, pcm) if pcm else ""
            except Exception as exc:
                log.warning("offline final decode failed: %s", exc)
        text = final_text or stream_text
        refine_ms = 0
        if settings.deepseek_asr_refine and pcm:
            t0 = time.perf_counter()
            try:
                refined = await refine_with_deepseek(pcm)
                refine_ms = round((time.perf_counter() - t0) * 1000)
                if refined:
                    text = refined
            except Exception as exc:
                log.warning("DeepSeek ASR refine failed: %s: %s", type(exc).__name__, exc)
                await send({"type": "toast", "text": "DeepSeek 最终校正暂时失败，已回退到本地识别结果"})
        await send({"type": "asr_final", "text": text, "stream_text": stream_text, "final_text": final_text,
                    "refine_ms": refine_ms, "audio_ms": round(len(pcm) / 32)})
        log.info(
            "asr_final client=%s audio_ms=%d refine_ms=%d text=%r (local_final=%r stream=%r)",
            websocket.client, round(len(pcm) / 32), refine_ms, text, final_text, stream_text,
        )
        session.user_speaking = False
        # Start or clear ASR state for the next utterance.
        state = asr.new_state() if asr and asr.online else None
        last_partial = ""
        utt_pcm = bytearray()
        if text.strip():
            await session.on_user_utterance(text)
        else:
            await session.handle_event({"type": "speech_end"})

    try:
        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                break
            raw_bytes = message.get("bytes")
            raw_text = message.get("text")
            if raw_bytes is not None:
                # Binary frames are 16 kHz mono int16 PCM mic audio.
                if asr is not None and state is not None and speaking_capture:
                    utt_pcm.extend(raw_bytes)
                    try:
                        text = await asyncio.to_thread(asr.accept_pcm, state, raw_bytes)
                    except Exception as exc:
                        log.warning("online decode failed: %s", exc)
                        text = last_partial
                    if text and text != last_partial:
                        last_partial = text
                        await send({"type": "asr_partial", "text": text})
                continue
            if raw_text is None:
                continue
            try:
                data = json.loads(raw_text)
            except json.JSONDecodeError:
                continue
            kind = data.get("type")
            if kind == "speech_start":
                speaking_capture = True
                last_partial = ""
                utt_pcm = bytearray()
                log.info("speech_start client=%s", websocket.client)
                if asr is not None and asr.online:
                    state = asr.new_state()
                await session.handle_event({"type": "speech_start"})
                await send({"type": "listening"})
            elif kind == "speech_end":
                await finalize_utterance()
            elif kind == "barge_in":
                await session.handle_event({"type": "barge_in"})
            elif kind == "reset":
                await session.handle_event({"type": "reset"})
            elif kind == "tts_test":
                text = str(data.get("text") or "你好，我是 SkyDive。")
                if tts is not None:
                    try:
                        chunk = await tts.synthesize(text, speed=settings.tts_speed, voice=settings.tts_voice)
                        import base64
                        await send({"type": "audio", "turn_id": 0, "seq": 1, "text": text, "format": "pcm_s16le",
                                    "sample_rate": chunk.sample_rate, "pcm_base64": base64.b64encode(chunk.pcm).decode("ascii")})
                    except Exception as exc:
                        await send({"type": "error", "scope": "tts", "message": str(exc)})
            else:
                await session.handle_event(data)
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        log.exception("ws error: %s", exc)
        with contextlib.suppress(Exception):
            await send({"type": "error", "scope": "server", "message": f"{type(exc).__name__}: {exc}"})
    finally:
        with contextlib.suppress(Exception):
            await session.close()


def main() -> None:
    import uvicorn

    uvicorn.run("app.server:app", host=settings.host, port=settings.port, log_level="info")


if __name__ == "__main__":
    main()
