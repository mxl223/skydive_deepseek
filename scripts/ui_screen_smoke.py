"""Headless-Edge smoke test for the screen-sharing panel (no mouse actions)."""
from __future__ import annotations

import asyncio
import base64
import json
import subprocess
import sys
import time
from pathlib import Path

import httpx

from ui_smoke import CDP, EDGE, OUT_DIR, PORT, wait_for

ROOT = Path(__file__).resolve().parents[1]
APP_URL = "http://127.0.0.1:8765/"


async def main() -> int:
    profile = ROOT / "data" / "edge-screen-cdp-profile"
    args = [
        EDGE, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run", "--no-default-browser-check",
        "--disable-sync", f"--remote-debugging-port={PORT}", f"--user-data-dir={profile}", "--window-size=1440,1060",
        "--autoplay-policy=no-user-gesture-required", APP_URL,
    ]
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    cdp: CDP | None = None
    try:
        pages = None
        for _ in range(60):
            try:
                r = httpx.get(f"http://127.0.0.1:{PORT}/json", timeout=1.5, trust_env=False)
                targets = r.json() if r.status_code == 200 else []
                pages = [t for t in targets if t.get("type") == "page" and "127.0.0.1:8765" in t.get("url", "")]
                if pages:
                    break
            except Exception:
                pass
            await asyncio.sleep(0.35)
        if not pages:
            print("app page not found")
            return 2
        cdp = CDP(pages[0]["webSocketDebuggerUrl"])
        await cdp.connect()
        await cdp.cmd("Runtime.enable")
        await cdp.cmd("Page.enable")
        await asyncio.sleep(0.8)
        await wait_for(cdp, "document.getElementById('badgeConn').textContent.includes('后端在线')", 15, "backend online")
        await wait_for(cdp, "document.getElementById('screenStatus').textContent !== '不可用'", 10, "screen_state")
        print("initial:", await cdp.eval("document.getElementById('screenStatus').textContent + ' | ' + document.getElementById('shareBtn').textContent + ' | allowDisabled=' + document.getElementById('allowInput').disabled"))
        await cdp.eval("document.getElementById('shareBtn').click(); true")
        await wait_for(cdp, "document.getElementById('screenStatus').textContent === '共享中'", 10, "sharing enabled")
        await wait_for(cdp, "document.getElementById('screenPreview').classList.contains('has-shot') && document.getElementById('screenImg').src.startsWith('data:image/jpeg')", 10, "preview image")
        meta = await cdp.eval("document.getElementById('screenMeta').textContent")
        img_len = await cdp.eval("document.getElementById('screenImg').src.length")
        print("shared:", await cdp.eval("document.getElementById('shareBtn').textContent"), "| preview data length:", img_len, "| meta:", meta)
        # allow input checkbox round-trip
        await cdp.eval("document.getElementById('allowInput').click(); true")
        await wait_for(cdp, "document.getElementById('allowInput').checked === true && document.getElementById('allowInput').disabled === false", 5, "allow_input on")
        print("allow_input on, status:", await cdp.eval("document.getElementById('screenStatus').textContent"))
        await cdp.eval("document.getElementById('allowInput').click(); true")
        await wait_for(cdp, "document.getElementById('allowInput').checked === false", 5, "allow_input off")
        print("allow_input off")
        # Ask a text question with the screenshot attached (do not allow mouse control).
        await cdp.eval("document.getElementById('textInput').value = '看一下我的屏幕，用一句话告诉我屏幕上最显眼的应用是什么。不要操作鼠标。'; document.getElementById('composer').requestSubmit(); true")
        await wait_for(cdp, "(document.querySelectorAll('.msg.assistant .bubble').length>0 && Array.from(document.querySelectorAll('.msg.assistant .bubble')).some(b=>b.textContent.trim().length>8))", 30, "vision reply")
        reply = await cdp.eval("Array.from(document.querySelectorAll('.msg.assistant .bubble')).slice(-1)[0].textContent")
        print("VISION REPLY:", reply[:300])
        shot = await cdp.cmd("Page.captureScreenshot", {"format": "png"})
        out = OUT_DIR / "ui_screen_share.png"
        out.write_bytes(base64.b64decode(shot["data"]))
        print("SCREENSHOT:", out)
        # Stop sharing
        await cdp.eval("document.getElementById('shareBtn').click(); true")
        await wait_for(cdp, "document.getElementById('screenStatus').textContent === '未开启'", 8, "sharing stopped")
        print("stopped; preview has-shot:", await cdp.eval("document.getElementById('screenPreview').classList.contains('has-shot')"), "allowDisabled:", await cdp.eval("document.getElementById('allowInput').disabled"))
        errs = [e for e in cdp.errors() if 'server error' not in e.lower() or 'apiconnection' not in e.lower()]
        print("JS ERRORS:", len(errs))
        for e in errs[:5]:
            print("  ", e)
        return 0
    finally:
        if cdp and cdp.ws:
            await cdp.ws.close()
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
