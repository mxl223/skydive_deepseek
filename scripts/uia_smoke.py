"""Controlled UIA smoke test: find + permission gates + invoke/set_value/toggle/click/auto.

Creates a real PySide6 test window in this process and drives it through the
ScreenController's UIA tools.  The window is only the fixture; production UIA
calls search other processes' windows (own pid is excluded).
"""
from __future__ import annotations

import os
import sys
import threading
import time
import traceback
from pathlib import Path

os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "0")
os.environ.setdefault("QT_SCALE_FACTOR", "1")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import (QApplication, QCheckBox, QLineEdit, QPushButton,  # noqa: E402
                               QVBoxLayout, QWidget)

import app.uia as uia  # noqa: E402
from app.screen import ScreenController  # noqa: E402


def main() -> int:
    app = QApplication([])
    win = QWidget(None, Qt.WindowStaysOnTopHint)
    win.setWindowTitle("SkyDive UIA Smoke Fixture")
    win.resize(420, 230)
    lay = QVBoxLayout(win)
    edit = QLineEdit()
    edit.setAccessibleName("名称输入框")
    lay.addWidget(edit)
    button = QPushButton("提交保存")
    button.setAccessibleName("提交保存按钮")
    lay.addWidget(button)
    box = QCheckBox("启用选项")
    box.setAccessibleName("启用选项开关")
    lay.addWidget(box)
    win.show()
    win.raise_()
    win.activateWindow()
    for _ in range(12):
        app.processEvents()
        time.sleep(0.01)
    state = {"clicks": 0}
    button.clicked.connect(lambda: state.__setitem__("clicks", state["clicks"] + 1))

    # The fixture lives in this process; production excludes SkyDive's own windows.
    original_getpid = uia.os.getpid
    uia.os.getpid = lambda: -1  # type: ignore[assignment]
    out: dict = {}
    sc = ScreenController()
    sc.shared = True
    sc.allow_input = False

    def worker() -> None:
        try:
            r = sc.execute("uia_find", {"query": "提交保存", "control_type": "Button",
                                        "window": "SkyDive UIA Smoke Fixture"})
            out["find_btn"] = r
            if r.get("matches"):
                out["denied"] = sc.execute("uia_act", {"ref": r["matches"][0]["ref"], "action": "invoke"})
            sc.allow_input = True
            if r.get("matches"):
                out["invoke"] = sc.execute("uia_act", {"ref": r["matches"][0]["ref"], "action": "invoke"})
            r = sc.execute("uia_find", {"query": "名称输入框", "control_type": "Edit",
                                        "window": "SkyDive UIA Smoke Fixture"})
            out["find_edit"] = r
            if r.get("matches"):
                out["set_value"] = sc.execute("uia_act", {"ref": r["matches"][0]["ref"], "action": "set_value",
                                                           "value": "你好 SkyDive"})
            r = sc.execute("uia_find", {"query": "启用选项", "control_type": "CheckBox",
                                        "window": "SkyDive UIA Smoke Fixture"})
            out["find_check"] = r
            if r.get("matches"):
                out["toggle"] = sc.execute("uia_act", {"ref": r["matches"][0]["ref"], "action": "toggle"})
            r = sc.execute("uia_find", {"query": "提交保存", "control_type": "Button",
                                        "window": "SkyDive UIA Smoke Fixture"})
            if r.get("matches"):
                out["click"] = sc.execute("uia_act", {"ref": r["matches"][0]["ref"], "action": "click"})
            time.sleep(0.2)
            out["bad_ref"] = sc.execute("uia_act", {"ref": "uia-999999", "action": "invoke"})
            out["missing"] = sc.execute("uia_find", {"query": "绝对不存在的控件XYZ",
                                                     "window": "SkyDive UIA Smoke Fixture"})
            sc.stop_sharing()
            out["stopped"] = sc.execute("uia_find", {"query": "提交保存"})
        except Exception:
            out["error"] = traceback.format_exc()

    try:
        th = threading.Thread(target=worker)
        th.start()
        while th.is_alive():
            app.processEvents()
            time.sleep(0.005)
        for _ in range(12):
            app.processEvents()
            time.sleep(0.01)
        find_btn = out.get("find_btn", {})
        find_edit = out.get("find_edit", {})
        find_check = out.get("find_check", {})
        print("FIND button:", find_btn.get("ok"), find_btn.get("count"),
              "patterns:", (find_btn.get("matches") or [{}])[0].get("patterns"))
        print("FIND edit:", find_edit.get("ok"), find_edit.get("count"))
        print("FIND check:", find_check.get("ok"), find_check.get("count"))
        print("GATE denied without allow:", out.get("denied", {}).get("ok") is False,
              "| denied text:", str(out.get("denied", {}).get("error", ""))[:36])
        ok = expected_ok(out, state, edit, box)
        for key in ("invoke", "set_value", "toggle", "click"):
            print(key.upper() + ":", out.get(key, {}).get("ok"), "|", out.get(key, {}).get("message"))
        print("STATE: clicks=", state["clicks"], "edit=", repr(edit.text()), "checked=", box.isChecked())
        print("MISSING count:", out.get("missing", {}).get("count"), "| bad ref ok:", out.get("bad_ref", {}).get("ok"))
        print("STOPPED find ok:", out.get("stopped", {}).get("ok"), "| error:", out.get("error"))
        print("RESULT:", "PASS" if ok else "FAIL")
        return 0 if ok else 1
    finally:
        uia.os.getpid = original_getpid  # type: ignore[assignment]
        try:
            sc.stop_sharing()
        except Exception:
            pass
        win.close()
        app.processEvents()


def expected_ok(out: dict, state: dict, edit, box) -> bool:
    return bool(
        out.get("find_btn", {}).get("count") == 1
        and out.get("find_edit", {}).get("count") == 1
        and out.get("find_check", {}).get("count") == 1
        and out.get("denied", {}).get("ok") is False
        and out.get("invoke", {}).get("ok") is True
        and out.get("set_value", {}).get("ok") is True
        and out.get("toggle", {}).get("ok") is True
        and out.get("click", {}).get("ok") is True
        and state.get("clicks") == 2
        and edit.text() == "你好 SkyDive"
        and bool(box.isChecked())
        and out.get("missing", {}).get("count") == 0
        and out.get("bad_ref", {}).get("ok") is False
        and out.get("stopped", {}).get("ok") is False
        and not out.get("error")
    )


if __name__ == "__main__":
    raise SystemExit(main())
