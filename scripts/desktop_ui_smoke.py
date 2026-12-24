"""Programmatic smoke test of the native Tkinter desktop UI (no manual clicking needed)."""
from __future__ import annotations

import ctypes
import sys
import time
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import ImageGrab  # noqa: E402

from desktop.tk_ui import DesktopApp  # noqa: E402

PROBE = ROOT / "data" / "probe"
PROBE.mkdir(parents=True, exist_ok=True)


class Pt(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def cursor_pos():
    p = Pt()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(p))
    return int(p.x), int(p.y)


def main() -> int:
    root = tk.Tk()
    app = DesktopApp(root)

    def pump(seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            root.update()
            time.sleep(0.012)

    def wait(pred, timeout: float, label: str) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            root.update()
            if pred():
                return True
            time.sleep(0.02)
        print("TIMEOUT:", label)
        return False

    def chat_text() -> str:
        return app.chat.get("1.0", "end")

    ok = True
    try:
        if not wait(lambda: app.ready, 30, "backend ready"):
            return 2
        print("READY:", app.conn_badge.cget("text"), "vad_loaded:", app.info.get("vad_loaded"),
              "wake_required:", app.info.get("wake_required"), "window:", app.root.winfo_width(), "x", app.root.winfo_height())
        # typed message -> reply
        initial_len = len(chat_text())
        app.entry.insert(0, "用一句简短的话介绍一下你自己。")
        app.on_send()
        if not wait(lambda: "SkyDive\n" in chat_text() and len(chat_text()) > initial_len + 35, 25, "typed reply"):
            ok = False
        pump(2.0)
        text = chat_text()
        print("TYPED REPLY visible:", "SkyDive" in text and "用一句简短的话" in text)
        # screen sharing via UI button
        app.open_settings()
        pump(0.3)
        app.on_share_click()
        if not wait(lambda: app.screen["enabled"] and app._screen_pil is not None, 12, "screen preview"):
            ok = False
        pump(0.4)
        hwnd = ctypes.windll.user32.GetParent(app.overlay.top.winfo_id()) or app.overlay.top.winfo_id()
        style = ctypes.windll.user32.GetWindowLongW(hwnd, -20)
        print("SCREEN SHARED:", app.screen_status.cget("text"), "preview", app.screen["width"], app.screen["height"],
              "overlay.visible", app.overlay.visible, "clickthrough bits", hex(style & 0x00080020))
        ImageGrab.grab().save(PROBE / "desktop_ui_share.png")
        # allow input via checkbox
        app.allow_var.set(True)
        app.on_allow_changed()
        if not wait(lambda: app.screen["allow_input"], 5, "allow input"):
            ok = False
        print("ALLOW INPUT:", app.allow_var.get())
        before = cursor_pos()
        prompt = "请把 AI 专用光标移动到屏幕正中央（x=960，y=540），不要点击任何东西，也不要移动我的鼠标。"
        app.entry.insert(0, prompt)
        app.on_send()
        moved = wait(lambda: abs(app.overlay.x - 960) <= 60 and abs(app.overlay.y - 540) <= 60, 20, "AI cursor move")
        pump(2.0)
        after = cursor_pos()
        print("AI CURSOR:", (app.overlay.x, app.overlay.y), "moved", moved, "physical cursor unchanged:", before == after, before, after)
        if not moved or before != after:
            ok = False
        print("CHAT TAIL:", chat_text()[-320:].replace("\n", " | "))
        ImageGrab.grab().save(PROBE / "desktop_ui_ai_cursor.png")
        # stop sharing
        app.on_share_click()
        wait(lambda: not app.screen["enabled"], 8, "stop sharing")
        pump(0.3)
        print("STOPPED:", app.screen_status.cget("text"), "overlay.visible", app.overlay.visible,
              "allow_var", app.allow_var.get(), "allow_state", app.allow_chk.cget("state"))
        print("METRICS:", app.metrics_var.get())
        print("SETTINGS:", "wake", app.wake_var.get(), "barge", app.barge_var.get(), "allow_state", app.allow_chk.cget("state"))
        print("RESULT:", "PASS" if ok else "FAIL")
        return 0 if ok else 1
    finally:
        try:
            app.on_close()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
