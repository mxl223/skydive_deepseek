"""Smoke: clicking X parks SkyDive in the tray (backend/timer alive), and tray Exit really exits."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "0")
os.environ.setdefault("QT_SCALE_FACTOR", "1")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))
_SMOKE_PREFS = ROOT / "data" / "probe" / "tray_smoke_prefs.json"
_SMOKE_PREFS.parent.mkdir(parents=True, exist_ok=True)
try:
    _SMOKE_PREFS.unlink()
except FileNotFoundError:
    pass
os.environ["SKYDIVE_DESKTOP_PREFS_PATH"] = str(_SMOKE_PREFS)

from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtWidgets import QApplication, QSystemTrayIcon  # noqa: E402

import desktop.qt_ui as q  # noqa: E402


def main() -> int:
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")
    font = QFont(q.FONT)
    font.setPixelSize(13)
    app.setFont(font)
    app.setStyleSheet(q.QSS)

    def pump(seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)

    w = q.SkyDiveWindow()
    w.show()
    end = time.monotonic() + 35
    while time.monotonic() < end and not w.ready:
        pump(0.05)
    ok = bool(w.ready)
    print("READY:", w.ready, "| tray available:", QSystemTrayIcon.isSystemTrayAvailable(),
          "| tray created:", w._tray is not None)
    if w._tray is None:
        ok = False
    w.close_btn.click()
    pump(0.4)
    hidden_ok = (not w.isVisible()) and (not w._closing) and w._timer.isActive() and (
        w._tray is not None and w._tray.isVisible()
    )
    print("AFTER X: visible=", w.isVisible(), "closing=", w._closing,
          "timer=", w._timer.isActive(), "tray_visible=", w._tray.isVisible() if w._tray else None)
    ok = ok and hidden_ok
    w.show_from_background()
    pump(0.4)
    shown_ok = w.isVisible() and not w._closing
    print("SHOW FROM BACKGROUND: visible=", w.isVisible(), "closing=", w._closing)
    ok = ok and shown_ok
    w.quit_application()
    pump(0.8)
    quit_ok = bool(w._closing) and not w.isVisible()
    print("AFTER TRAY EXIT: closing=", w._closing, "visible=", w.isVisible())
    ok = ok and quit_ok
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
