from __future__ import annotations

from app.session import _assistant_prompt
from app.screen import SCREEN_TOOL_NAMES, SCREEN_TOOLS
from app.uia import _SKIP_WINDOW_CLASSES, _control_matches, _type_short


def _props(**kw):
    base = {
        "control_type": "ButtonControl", "name": "保存", "automation_id": "saveBtn",
        "class_name": "Button", "rect": [10, 10, 90, 40], "offscreen": False,
    }
    base.update(kw)
    return base


def test_uia_control_filter_by_query_type_id_and_visibility():
    assert _control_matches(_props(), "保存", "", "") is True
    assert _control_matches(_props(), "保存", "button", "") is True
    assert _control_matches(_props(), "", "edit", "") is False
    assert _control_matches(_props(), "", "", "SAVEBTN") is True
    assert _control_matches(_props(), "", "", "other") is False
    assert _control_matches(_props(offscreen=True), "", "", "") is False
    assert _control_matches(_props(rect=None), "", "", "") is False
    # With no filters, only interactive controls are listed.
    assert _control_matches(_props(control_type="TextControl"), "", "", "") is False
    assert _type_short("ButtonControl") == "Button"


def test_uia_tools_exported_and_referenced_in_prompt():
    names = {t["function"]["name"] for t in SCREEN_TOOLS}
    assert {"uia_find", "uia_act"} <= names <= SCREEN_TOOL_NAMES
    prompt = _assistant_prompt()
    assert "uia_find" in prompt and "uia_act" in prompt
    assert "任务栏" in prompt and "click" in prompt
    # Windows 11 taskbar lives in Shell_TrayWnd (PaneControl), not a WindowControl.
    assert "Shell_TrayWnd" not in _SKIP_WINDOW_CLASSES
    assert "Shell_SecondaryTrayWnd" not in _SKIP_WINDOW_CLASSES
    act = next(t["function"] for t in SCREEN_TOOLS if t["function"]["name"] == "uia_act")
    assert {"invoke", "set_value", "click"} <= set(act["parameters"]["properties"]["action"]["enum"])
