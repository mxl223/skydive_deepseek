"""Automated smoke test for the PySide6 'afterglow' SkyDive UI."""
from __future__ import annotations

import ctypes
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "0")
os.environ.setdefault("QT_SCALE_FACTOR", "1")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
_SMOKE_PREFS = ROOT / "data" / "probe" / "qt_ui_smoke_prefs.json"
_SMOKE_PREFS.parent.mkdir(parents=True, exist_ok=True)
try:
    _SMOKE_PREFS.unlink()
except FileNotFoundError:
    pass
os.environ["SKYDIVE_DESKTOP_PREFS_PATH"] = str(_SMOKE_PREFS)

from PIL import ImageGrab  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import desktop.qt_ui as qt  # noqa: E402

PROBE = ROOT / "data" / "probe"
PROBE.mkdir(parents=True, exist_ok=True)


class Pt(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def cursor_pos():
    p = Pt()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(p))
    return int(p.x), int(p.y)


def main() -> int:
    app = QApplication([])
    app.setStyle("Fusion")
    font = QFont(qt.FONT)
    font.setPixelSize(13)
    app.setFont(font)
    app.setStyleSheet(qt.QSS)
    w = qt.SkyDiveWindow()
    w.show()
    w.raise_()
    w.activateWindow()

    def pump(sec: float) -> None:
        end = time.monotonic() + sec
        while time.monotonic() < end:
            app.processEvents()
            time.sleep(0.012)

    def wait(pred, timeout: float, label: str) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            app.processEvents()
            if pred():
                return True
            time.sleep(0.02)
        print("TIMEOUT:", label)
        return False

    ok = True
    try:
        if not wait(lambda: w.ready, 30, "backend ready"):
            return 2
        pump(0.6)
        print("READY:", w.state_pill.text(), "vad:", w.info.get("vad_loaded"), "wake:", w.wake_required,
              "geom:", w.width(), w.height(), "rounded-window:", w.testAttribute(qt.Qt.WA_TranslucentBackground))
        w.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        w.show()
        w.raise_()
        pump(0.3)
        # keyboard icon opens the always-on-top floating text-input window
        w.input_btn.click()
        pump(0.3)
        topmost = bool(w.input_window.windowFlags() & Qt.WindowStaysOnTopHint)
        print("FLOATING INPUT:", w.input_window.isVisible(), "topmost:", topmost,
              "geom:", w.input_window.width(), "x", w.input_window.height())
        if not w.input_window.isVisible() or not topmost:
            ok = False
        # Hide the main window: the floating input must stay visible, accept text and send.
        w.hide()
        pump(0.3)
        if not w.input_window.isVisible():
            print("floating input vanished when main hidden")
            ok = False
        initial = w.chat_view.text()
        w.input_window.edit.setText("用一句简短的话介绍一下你自己。")
        w.input_window.send()
        if not wait(lambda: "SkyDive" in w.chat_view.text() and len(w.chat_view.text()) > len(initial) + 30, 25, "floating typed reply"):
            ok = False
        pump(1.4)
        print("FLOATING SEND while main hidden: reply_len =", len(w.chat_view.text()) - len(initial))
        w.show()
        w.raise_()
        pump(0.4)
        w.settings_btn.click()
        pump(0.5)
        sw = w.settings_window
        if sw is None or not sw.isVisible():
            print("settings did not open")
            return 3
        sw.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        sw.show()
        sw.raise_()
        pump(0.3)
        print("SETTINGS:", sw.width(), "x", sw.height(), "wake", sw.wake_chk.isChecked(),
              "barge", sw.barge_chk.isChecked(), "allow enabled:", sw.allow_chk.isEnabled())
        ImageGrab.grab(bbox=(sw.x() - 4, sw.y() - 4, sw.x() + sw.width() + 4, sw.y() + sw.height() + 4)).save(PROBE / "qt_settings.png")

        # settings share + allow
        sw.share_btn.click()
        if not wait(lambda: w.screen["enabled"] and w._screen_pixmap is not None, 12, "screen preview"):
            ok = False
        pump(0.4)
        sw.allow_chk.setChecked(True)
        if not wait(lambda: w.screen["allow_input"], 5, "allow input"):
            ok = False
        print("SCREEN:", w.screen["enabled"], w.screen["allow_input"], "pixmap:", w._screen_pixmap.width() if w._screen_pixmap else None,
              "overlay:", w.overlay.isVisible())
        before = cursor_pos()
        w.input_window.edit.setText("请把 AI 专用光标移动到屏幕正中央（x=960，y=540），不要点击任何东西，也不要移动我的鼠标。")
        w.input_window.send_btn.click()
        moved = wait(lambda: w.overlay._has_pos and abs(w.overlay._x - 960) <= 60 and abs(w.overlay._y - 540) <= 60, 20, "AI cursor move")
        pump(1.6)
        after = cursor_pos()
        print("AI CURSOR:", (w.overlay._x, w.overlay._y), "moved", moved, "physical unchanged:", before == after)
        if not moved or before != after:
            ok = False
        hwnd = int(w.overlay.winId())
        style = ctypes.windll.user32.GetWindowLongW(hwnd, -20)
        bits = style & 0x00080020
        print("OVERLAY clickthrough bits:", hex(bits))
        if bits != 0x00080020:
            ok = False
        # hide settings for a clean main screenshot
        sw.hide()
        pump(0.3)
        w.show()
        w.raise_()
        pump(0.2)
        ImageGrab.grab(bbox=(w.x() - 4, w.y() - 4, w.x() + w.width() + 4, w.y() + w.height() + 4)).save(PROBE / "qt_main_chat.png")
        # wake checkbox signal round-trip
        sw.show()
        pump(0.2)
        sw.wake_chk.setChecked(True)
        if not wait(lambda: w.wake_required, 4, "wake signal"):
            ok = False
        sw.wake_chk.setChecked(False)
        pump(0.4)
        # stop sharing -> overlay hidden + allow revoked
        sw.share_btn.click()
        if not wait(lambda: not w.screen["enabled"], 8, "stop sharing"):
            ok = False
        pump(0.4)
        print("STOPPED:", w.overlay.isVisible(), "allow:", w.screen["allow_input"], "allow enabled:", sw.allow_chk.isEnabled())
        if w.overlay.isVisible() or w.screen["allow_input"]:
            ok = False
        print("CHAT TAIL:", w.chat_view.text()[-240:].replace("\n", " | "))
        # collapse floating input and verify the main icon returns to ghost
        if w.input_window.isVisible():
            w.input_window.hide()
            pump(0.2)
        print("INPUT HIDDEN:", not w.input_window.isVisible(), "button kind:", w.input_btn._kind)
        print("METRICS:", w.metrics_text)
        print("RESULT:", "PASS" if ok else "FAIL")
        return 0 if ok else 1
    finally:
        try:
            w.shutdown()
            w.close()
            app.processEvents()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
