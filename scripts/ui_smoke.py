"""Headless Edge end-to-end check of the SkyDive web UI.

Uses Chrome DevTools Protocol directly (no extra dependencies beyond websockets/httpx).
Tests: page render, WebSocket ready, typed message -> LLM -> reply, and fake microphone
audio -> VAD -> local ASR -> DeepSeek -> TTS.
"""
from __future__ import annotations

import asyncio
import base64
import json
import subprocess
import sys
import time
from pathlib import Path

import httpx
import websockets

ROOT = Path(__file__).resolve().parents[1]
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
PORT = 9333
APP_URL = "http://127.0.0.1:8765/"
FAKE_MIC = ROOT / "data" / "probe" / "fake_mic.wav"
OUT_DIR = ROOT / "data" / "probe"


class CDP:
    def __init__(self, ws_url: str) -> None:
        self.ws_url = ws_url
        self.ws = None
        self.next_id = 0
        self.events: list[dict] = []

    async def connect(self) -> None:
        self.ws = await websockets.connect(self.ws_url, max_size=64 * 1024 * 1024)

    async def cmd(self, method: str, params: dict | None = None):
        self.next_id += 1
        cid = self.next_id
        await self.ws.send(json.dumps({"id": cid, "method": method, "params": params or {}}))
        while True:
            raw = await asyncio.wait_for(self.ws.recv(), timeout=30)
            msg = json.loads(raw)
            if msg.get("id") == cid:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method}: {msg['error']}")
                return msg.get("result", {})
            self.events.append(msg)

    async def eval(self, expr: str, await_promise: bool = True):
        r = await self.cmd("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": await_promise})
        if "exceptionDetails" in r:
            raise RuntimeError("JS exception: " + json.dumps(r["exceptionDetails"])[:800])
        return r.get("result", {}).get("value")

    def errors(self) -> list[str]:
        out = []
        for e in self.events:
            if e.get("method") == "Runtime.exceptionThrown":
                out.append("EXCEPTION " + json.dumps(e.get("params", {}))[:600])
            if e.get("method") == "Runtime.consoleAPICalled" and e.get("params", {}).get("type") == "error":
                args = e["params"].get("args", [])
                out.append("CONSOLE.ERROR " + " ".join(str(a.get("value") or a.get("description", "")) for a in args)[:600])
        return out


async def wait_for(cdp: CDP, expr: str, timeout: float, label: str, every: float = 0.4):
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        val = await cdp.eval(expr)
        if val:
            return val
        await asyncio.sleep(every)
    raise TimeoutError(f"timeout waiting for {label}")


async def main() -> int:
    if not FAKE_MIC.exists():
        print("missing", FAKE_MIC)
        return 1
    user_dir = ROOT / "data" / "edge-cdp-profile"
    args = [
        EDGE, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run", "--no-default-browser-check",
        "--disable-sync",
        f"--remote-debugging-port={PORT}", f"--user-data-dir={user_dir}", "--window-size=1440,920",
        "--autoplay-policy=no-user-gesture-required",
        "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
        f"--use-file-for-fake-audio-capture={FAKE_MIC}",
        APP_URL,
    ]
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    cdp: CDP | None = None
    try:
        targets = None
        for _ in range(60):
            try:
                r = httpx.get(f"http://127.0.0.1:{PORT}/json", timeout=1.5, trust_env=False)
                if r.status_code == 200:
                    targets = r.json()
                    pages = [t for t in targets if t.get("type") == "page" and "127.0.0.1:8765" in t.get("url", "")]
                    if pages:
                        break
            except Exception:
                pass
            await asyncio.sleep(0.35)
        if not targets:
            print("Edge CDP not ready")
            return 2
        pages = [t for t in targets if t.get("type") == "page" and "127.0.0.1:8765" in t.get("url", "")]
        if not pages:
            print("app page not found:", [(t.get("type"), t.get("url")) for t in targets])
            return 2
        cdp = CDP(pages[0]["webSocketDebuggerUrl"])
        await cdp.connect()
        await cdp.cmd("Runtime.enable")
        await cdp.cmd("Page.enable")
        await asyncio.sleep(1.0)
        await wait_for(cdp, "document.readyState==='complete'", 10, "document ready")
        await wait_for(cdp, "document.getElementById('badgeConn').textContent.includes('后端在线')", 15, "backend online")
        print("UI loaded; badges:", await cdp.eval("document.getElementById('badgeModel').textContent + ' | ' + document.getElementById('badgeAsr').textContent + ' | ' + document.getElementById('badgeTts').textContent"))

        # ---- typed message test -------------------------------------------------
        text = "你好，请用一句简短的话介绍一下你自己。"
        await cdp.eval(
            f"(() => {{ const i=document.getElementById('textInput'); i.value={json.dumps(text)}; "
            "document.getElementById('composer').requestSubmit(); return true; })()"
        )
        await wait_for(cdp, "(document.querySelectorAll('.msg.assistant .bubble').length>0 && document.querySelector('.msg.assistant .bubble').textContent.trim().length>0)", 30, "typed reply text")
        reply = await cdp.eval("document.querySelector('.msg.assistant .bubble').textContent")
        print("TYPED REPLY:", reply)
        # Give TTS playback a few seconds; state should not hang forever.
        await asyncio.sleep(6)
        print("STATE after typed reply:", await cdp.eval("document.getElementById('stateText').textContent"), "|", await cdp.eval("document.getElementById('metrics').textContent"))

        # ---- fake microphone test ----------------------------------------------
        before_users = await cdp.eval("document.querySelectorAll('.msg.user').length")
        before_assistants = await cdp.eval("document.querySelectorAll('.msg.assistant').length")
        await cdp.eval("document.getElementById('micBtn').click(); true")
        try:
            await wait_for(cdp, "document.getElementById('micLabel').textContent.includes('暂停')", 12, "mic on")
        except TimeoutError:
            print("MIC DID NOT START. toast:", await cdp.eval("document.getElementById('toast').textContent"))
            raise
        print("MIC ON:", await cdp.eval("document.getElementById('stateText').textContent"))
        last_snapshot = None
        user_appeared = False
        deadline = time.monotonic() + 50
        while time.monotonic() < deadline:
            snap = await cdp.eval(
                "JSON.stringify({state: document.getElementById('stateText').textContent.split('\\n')[0], "
                "caption: document.getElementById('liveCaption').textContent, "
                "users: document.querySelectorAll('.msg.user').length, "
                "assistants: document.querySelectorAll('.msg.assistant').length, "
                "vad: document.getElementById('vadReadout').textContent})"
            )
            s = json.loads(snap)
            if snap != last_snapshot:
                print("  mic:", s)
                last_snapshot = snap
            if s["users"] > before_users and not user_appeared:
                user_appeared = True
                print("TRANSCRIBED USER MSG:", await cdp.eval("Array.from(document.querySelectorAll('.msg.user .bubble')).slice(-1)[0].textContent"))
                await cdp.eval("document.getElementById('micBtn').click(); true")
            if s["assistants"] > before_assistants and user_appeared:
                # wait for the reply to finish streaming text
                await asyncio.sleep(2.0)
                print("VOICE REPLY:", await cdp.eval("Array.from(document.querySelectorAll('.msg.assistant .bubble')).slice(-1)[0].textContent"))
                break
            await asyncio.sleep(0.35)
        if not user_appeared:
            print("NO USER MESSAGE FROM FAKE MIC")
        await asyncio.sleep(1.2)
        shot = await cdp.cmd("Page.captureScreenshot", {"format": "png"})
        out = OUT_DIR / "ui_audio_test.png"
        out.write_bytes(base64.b64decode(shot["data"]))
        print("SCREENSHOT:", out)
        print("TASKS PANEL:", (await cdp.eval("document.getElementById('tasks').innerText"))[:500])
        errs = cdp.errors()
        print("JS ERRORS:", len(errs))
        for e in errs[:8]:
            print("  ", e)
        return 0 if user_appeared else 3
    finally:
        if cdp and cdp.ws:
            await cdp.ws.close()
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


if __name__ == "__main__":
    rc = asyncio.run(main())
    sys.exit(rc)
