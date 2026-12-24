"""Smoke: saved startup prefs auto-restore, and turning them off persists again.

Uses an isolated prefs file (SKYDIVE_DESKTOP_PREFS_PATH) so the real user's saved
settings are never touched.  Starts the real DesktopBackend (local models).
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "0")
os.environ.setdefault("QT_SCALE_FACTOR", "1")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))
PREFS_PATH = ROOT / "data" / "probe" / "prefs_smoke.json"
PREFS_PATH.parent.mkdir(parents=True, exist_ok=True)
PREFS_PATH.write_text(json.dumps({
    "mic_on": True,
    "wake_required": True,
    "barge_in_voice": True,
    "screen_shared": True,
    "allow_input": True,
    "mic_device_name": "",
    "mic_device_index": None,
}, ensure_ascii=False), encoding="utf-8")
os.environ["SKYDIVE_DESKTOP_PREFS_PATH"] = str(PREFS_PATH)

from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import desktop.qt_ui as qt  # noqa: E402


def main() -> int:
    app = QApplication([])
    app.setStyle("Fusion")
    font = QFont(qt.FONT)
    font.setPixelSize(13)
    app.setFont(font)
    app.setStyleSheet(qt.QSS)

    def pump(seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)

    w = qt.SkyDiveWindow()
    w.show()
    ok = True
    try:
        end = time.monotonic() + 40
        while time.monotonic() < end and not w.ready:
            pump(0.05)
        if not w.ready:
            print("backend not ready in 40s")
            return 2
        end = time.monotonic() + 20
        while time.monotonic() < end:
            if (w.wake_required and w.barge_in_voice and w.mic_on
                    and w.screen.get("enabled") and w.screen.get("allow_input")):
                break
            pump(0.05)
        pump(0.4)
        restored = {
            "wake_required": bool(w.wake_required),
            "barge_in_voice": bool(w.barge_in_voice),
            "mic_on": bool(w.mic_on),
            "screen_enabled": bool(w.screen.get("enabled")),
            "allow_input": bool(w.screen.get("allow_input")),
        }
        restored_ok = all(restored.values())
        print("RESTORED:", restored, "| ok:", restored_ok)
        ok = ok and restored_ok

        w.open_settings()
        pump(0.5)
        sw = w.settings_window
        ui_state = {
            "wake_chk": bool(sw.wake_chk.isChecked()),
            "barge_chk": bool(sw.barge_chk.isChecked()),
            "allow_chk": bool(sw.allow_chk.isChecked()),
            "allow_enabled": bool(sw.allow_chk.isEnabled()),
            "screen_status": sw.screen_status.text(),
            "mic_btn": w.mic_btn.text(),
        }
        ui_ok = (ui_state["wake_chk"] and ui_state["barge_chk"] and ui_state["allow_chk"]
                 and ui_state["allow_enabled"] and ui_state["screen_status"] == "共享中"
                 and ui_state["mic_btn"] == "暂停聆听")
        print("SETTINGS UI:", ui_state, "| ok:", ui_ok)
        ok = ok and ui_ok
        sw.hide()
        pump(0.2)

        # Now undo everything through the same public UI actions a user would use.
        w.on_wake_changed(False)
        w.on_barge_changed(False)
        w.on_allow_changed(False)
        w.on_share_click()
        w.on_mic_click()
        end = time.monotonic() + 10
        while time.monotonic() < end:
            if (not w.wake_required and not w.barge_in_voice and not w.mic_on
                    and not w.screen.get("enabled")):
                break
            pump(0.05)
        pump(0.6)
        saved = json.loads(PREFS_PATH.read_text(encoding="utf-8"))
        keys = ("mic_on", "wake_required", "barge_in_voice", "screen_shared", "allow_input")
        persisted = {k: saved.get(k) for k in keys}
        saved_ok = all(v is False for v in persisted.values())
        print("SAVED AFTER OFF:", persisted, "| ok:", saved_ok)
        ok = ok and saved_ok
        print("RESULT:", "PASS" if ok else "FAIL")
        return 0 if ok else 1
    finally:
        try:
            w.shutdown()
            w.close()
        except Exception:
            pass
        app.processEvents()


if __name__ == "__main__":
    raise SystemExit(main())
