"""Smoke: user text input has priority over AI actions, and own input window is protected.

Uses a separate-process Tk canvas as the drawing fixture so the real SkyDive own-window
protection still applies.  Real DesktopBackend + local models; isolated prefs path.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "0")
os.environ.setdefault("QT_SCALE_FACTOR", "1")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))
_PREFS = ROOT / "data" / "probe" / "input_priority_smoke_prefs.json"
_PREFS.parent.mkdir(parents=True, exist_ok=True)
try:
    _PREFS.unlink()
except FileNotFoundError:
    pass
os.environ["SKYDIVE_DESKTOP_PREFS_PATH"] = str(_PREFS)

from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import desktop.qt_ui as qt  # noqa: E402
from app.screen import _foreground_is_own_input  # noqa: E402

CHILD = r"""
import json, os, sys, time, tkinter as tk
coord, stop = sys.argv[1], sys.argv[2]
root = tk.Tk(); root.title("SkyDive input-priority fixture")
root.geometry("700x560+560+220"); root.attributes("-topmost", True)
canvas = tk.Canvas(root, width=660, height=500, bg="#0b1322", highlightthickness=1, highlightbackground="#55d7ff")
canvas.pack(padx=20, pady=20)
def report():
    for _ in range(8): root.update(); time.sleep(0.01)
    with open(coord, "w", encoding="utf-8") as f:
        json.dump([canvas.winfo_rootx(), canvas.winfo_rooty(), canvas.winfo_width(), canvas.winfo_height()], f)
def poll():
    if os.path.exists(stop):
        root.destroy()
    else:
        root.after(100, poll)
root.after(200, report); root.after(250, poll); root.mainloop()
"""


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="skydive_input_priority_"))
    coord, stop = tmp / "coords.json", tmp / "stop.flag"
    child = subprocess.Popen([sys.executable, "-c", CHILD, str(coord), str(stop)],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    app = QApplication([])
    app.setStyle("Fusion")
    font = qt.QFont(qt.FONT)
    font.setPixelSize(13)
    app.setFont(font)
    app.setStyleSheet(qt.QSS)

    def pump(seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)

    w = None
    try:
        end = time.monotonic() + 6
        while time.monotonic() < end and not coord.exists():
            time.sleep(0.05)
        cx0, cy0, cw, ch = json.loads(coord.read_text(encoding="utf-8"))
        fx, fy, radius = cx0 + cw // 2, cy0 + ch // 2, 90
        w = qt.SkyDiveWindow()
        w.show()
        end = time.monotonic() + 40
        while time.monotonic() < end and not w.ready:
            pump(0.05)
        ok = bool(w.ready)
        sc = w.backend.screen
        sc.shared = True
        sc.allow_input = True
        w.input_window.show_floating()
        pump(0.4)

        # The AI must never click/type into SkyDive's own visible floating input.
        ix = w.input_window.x() + w.input_window.width() // 2
        iy = w.input_window.y() + w.input_window.height() // 2
        own_click = sc.execute("mouse_click", {"x": ix, "y": iy})
        # Only run the keyboard refusal check when the floating input really owns the
        # foreground; in a headless/smoke desktop another window may still be active and
        # typing there would be an unwanted side effect.
        if _foreground_is_own_input():
            own_keys = sc.execute("keyboard_type", {"text": "hello"})
            keys_ok = own_keys.get("ok") is False
        else:
            own_keys = {"ok": False, "skipped": "foreground was not the floating input"}
            keys_ok = True
        own_ok = own_click.get("ok") is False and keys_ok
        print("OWN INPUT PROTECTED:", own_ok, "| click:", str(own_click.get("error", ""))[:24],
              "| keys:", str(own_keys.get("error", ""))[:24])
        ok = ok and own_ok

        # Slow AI drawing on the other-process fixture; user types in the floating input.
        w.ui_state = "thinking"
        w.active_turn_id = 1
        w._last_typing_preempt = 0.0
        res: dict = {}

        def worker() -> None:
            t0 = time.perf_counter()
            res["r"] = sc.execute("mouse_draw", {
                "shape": "circle", "center_x": fx, "center_y": fy, "radius": radius,
                "duration_ms": 1600, "steps": 96,
            })
            res["elapsed"] = time.perf_counter() - t0

        th = threading.Thread(target=worker)
        th.start()
        pump(0.28)
        QTest.keyClicks(w.input_window.edit, "7")
        th.join(timeout=3.0)
        pump(0.3)
        aborted_ok = bool(
            not th.is_alive()
            and res.get("r", {}).get("ok") is False
            and res.get("r", {}).get("aborted") is True
            and res.get("elapsed", 9) < 1.0
            and w.input_window.isVisible()
            and w.input_window.edit.text() == "7"
        )
        print("TYPING PREEMPTS AI DRAW:", aborted_ok, "| elapsed_ms:", round(res.get("elapsed", 0) * 1000),
              "| result:", {k: res.get("r", {}).get(k) for k in ("ok", "aborted")},
              "| input visible:", w.input_window.isVisible(), "| edit:", repr(w.input_window.edit.text()))
        ok = ok and aborted_ok

        # Global hotkey should summon/focus the floating input (registered from window init).
        w.input_window.hide()
        w.ui_state = "idle"
        w.active_turn_id = None
        pump(0.2)
        hotkey_registered = bool(w._hotkey.registered)
        w.on_global_hotkey()
        pump(0.4)
        hotkey_ok = hotkey_registered and w.input_window.isVisible()
        print("HOTKEY Ctrl+Alt+Space:", hotkey_ok, "| registered:", hotkey_registered,
              "| input visible:", w.input_window.isVisible())
        ok = ok and hotkey_ok
        print("RESULT:", "PASS" if ok else "FAIL")
        return 0 if ok else 1
    finally:
        stop.write_text("stop", encoding="utf-8")
        try:
            child.wait(timeout=3)
        except Exception:
            child.terminate()
        if w is not None:
            try:
                w.shutdown()
                w.close()
            except Exception:
                pass
        app.processEvents()


if __name__ == "__main__":
    raise SystemExit(main())
