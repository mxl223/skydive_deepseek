"""Live end-to-end screen-control smoke test with a controlled Tk window.

Opens a topmost test window, enables screen sharing + input permission over WebSocket,
asks DeepSeek (through the real server) to click a large button, and verifies the click.

Run with the SkyDive backend running on 127.0.0.1:8765:
    .venv\\Scripts\\python.exe scripts\\screen_control_smoke.py
"""
from __future__ import annotations

import asyncio
import ctypes
import json
import sys
import time
import tkinter as tk

import websockets

URL = "ws://127.0.0.1:8765/ws"

try:  # keep Tk's reported coordinates in physical pixels, matching mss and SendInput
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass


async def main() -> int:
    state = {"count": 0, "clicked_at": None}
    root = tk.Tk()
    root.title("SkyDive 屏幕控制测试窗口")
    root.geometry("640x420+640+300")
    root.attributes("-topmost", True)
    root.configure(bg="#0f1a2c")
    tk.Label(root, text="SkyDive 屏幕控制自测（自动关闭）", bg="#0f1a2c", fg="#dbeaff",
             font=("Microsoft YaHei", 15)).pack(pady=(22, 6))
    status = tk.Label(root, text="点击次数：0", bg="#0f1a2c", fg="#6de8ff", font=("Microsoft YaHei", 14))
    status.pack(pady=4)

    def on_click() -> None:
        state["count"] += 1
        state["clicked_at"] = time.time()
        status.config(text=f"点击次数：{state['count']}")

    btn = tk.Button(root, text="点击我", command=on_click, font=("Microsoft YaHei", 18),
                    width=18, height=3)
    btn.pack(pady=18)
    tk.Label(root, text="请不要手动点击这个窗口，让 AI 来完成。", bg="#0f1a2c", fg="#8ea2bd",
             font=("Microsoft YaHei", 11)).pack()
    root.update()
    await asyncio.sleep(0.2)
    root.update()
    bx = btn.winfo_rootx() + btn.winfo_width() // 2
    by = btn.winfo_rooty() + btn.winfo_height() // 2
    print(f"test button center: ({bx},{by})")

    class P(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    def getpos():
        p = P(); ctypes.windll.user32.GetCursorPos(ctypes.byref(p)); return p.x, p.y

    original = getpos()
    ok = False
    try:
        async with websockets.connect(URL, max_size=64 * 1024 * 1024) as ws:
            ready = json.loads(await ws.recv())
            await ws.recv()  # screen_state
            print("ready:", ready.get("model"))
            await ws.send(json.dumps({"type": "screen_share_start"}))
            while True:
                e = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
                if e.get("type") == "screen_preview":
                    print("preview:", e["width"], e["height"], "bytes", e["jpeg_bytes"])
                    break
            await ws.send(json.dumps({"type": "allow_input", "value": True}))
            while True:
                e = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
                if e.get("type") == "screen_state" and e.get("allow_input"):
                    break
            prompt = (
                "请点击屏幕上标题为“SkyDive 屏幕控制测试窗口”的窗口里那个写着“点击我”的大按钮，只点一次。"
                "点完以后用一句话告诉我按钮上显示的点击次数。不要点错别的窗口或按钮。"
            )
            await ws.send(json.dumps({"type": "user_text", "text": prompt}))
            started = time.monotonic()
            text: list[str] = []
            calls: list[tuple[str, dict]] = []
            errors: list[str] = []
            last_event_at = started
            while time.monotonic() - started < 45:
                root.update()
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=0.15)
                except asyncio.TimeoutError:
                    if state["count"] >= 1 and time.monotonic() - state["clicked_at"] > 3.0 and time.monotonic() - last_event_at > 1.2:
                        break
                    if time.monotonic() - last_event_at > 8.0 and text:
                        break
                    continue
                e = json.loads(raw)
                last_event_at = time.monotonic()
                t = e.get("type")
                if t == "tool_call":
                    calls.append((e["name"], e["arguments"]))
                    print("  tool_call:", e["name"], e["arguments"], f"t={time.monotonic()-started:.1f}s")
                elif t == "screen_action":
                    print("  screen_action:", e["name"])
                elif t == "screen_preview":
                    print("  preview update", e.get("width"), e.get("height"))
                elif t == "assistant_delta":
                    text.append(e["text"])
                    print("  assistant:", e["text"], end="", flush=True)
                elif t == "error":
                    errors.append(e.get("message", ""))
                    print("  ERROR", e.get("message"))
                elif t == "toast":
                    print("  toast:", e.get("text"))
            print()
            ok = state["count"] == 1
            print("RESULT:", "PASS" if ok else "FAIL", "| click_count =", state["count"],
                  "| button_center =", (bx, by), "| calls =", calls, "| errors =", errors)
            print("reply:", "".join(text)[:480])
            await ws.send(json.dumps({"type": "screen_share_stop"}))
            await asyncio.sleep(0.3)
    except Exception as exc:
        print("EXCEPTION:", type(exc).__name__, exc)
    finally:
        try:
            ctypes.windll.user32.SetCursorPos(*original)
        except Exception:
            pass
        root.destroy()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
