from __future__ import annotations

import sys

import pytest

import math

from app.screen import (SCREEN_TOOL_NAMES, ScreenController, _catmull_rom_points,
                        _ellipse_outline_points, _InputAborted, _press_keys, _type_unicode)

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows screen/input backend only")


def test_screen_requires_user_permissions():
    c = ScreenController()
    assert c.shared is False and c.allow_input is False
    # No capture and no input before the user turns on screen sharing.
    r = c.execute("get_screen", {})
    assert r["ok"] is False and "共享" in r["error"]
    r = c.execute("mouse_click", {"x": 10, "y": 10})
    assert r["ok"] is False and "共享" in r["error"]
    c.shared = True
    # Viewing is allowed, but mouse/keyboard still needs the separate permission checkbox.
    r = c.execute("mouse_click", {"x": 10, "y": 10})
    assert r["ok"] is False and "允许" in r["error"]
    assert c.allow_input is False


def test_own_window_occlusion_guard_requires_explicit_allow_and_always_protects_input(monkeypatch):
    import app.screen as screen_mod
    assert screen_mod._is_protected_own_window("SkyDive 文字输入", 100, own_pid=100) is True
    assert screen_mod._is_protected_own_window("SkyDive DeepSeek", 100, own_pid=100) is False
    assert screen_mod._is_protected_own_window("SkyDive 设置", 100, own_pid=100) is False
    assert screen_mod._is_protected_own_window("SkyDive 文字输入", 101, own_pid=100) is False
    # UIA must never return SkyDive's own windows (chat text can mimic target names).
    from pathlib import Path
    uia_src = (Path(screen_mod.__file__).resolve().parents[1] / "app" / "uia.py").read_text(encoding="utf-8")
    assert "Never surface SkyDive's own windows" in uia_src
    monkeypatch.setattr(screen_mod, "_own_window_title_at", lambda gx, gy: "")
    assert screen_mod._own_window_target_error(10, 10, False, "点击") is None
    monkeypatch.setattr(screen_mod, "_own_window_title_at", lambda gx, gy: "SkyDive DeepSeek")
    default_error = screen_mod._own_window_target_error(10, 10, False, "点击")
    assert default_error and "挡住了" in default_error and "allow_own_window=true" in default_error
    assert screen_mod._own_window_target_error(10, 10, True, "点击") is None
    monkeypatch.setattr(screen_mod, "_own_window_title_at", lambda gx, gy: "SkyDive 文字输入")
    blocked = screen_mod._own_window_target_error(10, 10, True, "点击")
    assert blocked and "悬浮文字输入条" in blocked
    # Mouse tools expose the explicit opt-in flag.
    from app.screen import SCREEN_TOOLS
    by_name = {t["function"]["name"]: t["function"] for t in SCREEN_TOOLS}
    for tool in ("mouse_click", "mouse_drag", "mouse_scroll", "mouse_draw"):
        assert "allow_own_window" in by_name[tool]["parameters"]["properties"], tool


def test_custom_hotkeys_are_allowed_through_ai_keyboard_guard(monkeypatch):
    import app.screen as screen_mod
    from desktop.hotkeys import parse_hotkey
    monkeypatch.setattr(screen_mod, "_modifiers_down_now", lambda: 0x0001 | 0x0002)
    screen_mod.set_allowed_hotkeys([parse_hotkey("Ctrl+Alt+V"), parse_hotkey("F8")])
    assert screen_mod._hotkey_event_allowed(ord("V"), 0x0100) is True
    assert screen_mod._hotkey_event_allowed(ord("V"), 0x0101) is True   # key-up always passes
    assert screen_mod._hotkey_event_allowed(0x77, 0x0100) is True        # F8 (no modifiers)
    assert screen_mod._hotkey_event_allowed(ord("A"), 0x0100) is False
    monkeypatch.setattr(screen_mod, "_modifiers_down_now", lambda: 0)
    assert screen_mod._hotkey_event_allowed(ord("V"), 0x0100) is False
    assert screen_mod._hotkey_event_allowed(0x11, 0x0100) is True        # modifier keys pass
    # Restore the historical default so later tests in this process are unaffected.
    screen_mod.set_allowed_hotkeys([(0x0001 | 0x0002, 0x20)])


def test_screen_rejects_bad_coordinates_without_acting():
    c = ScreenController()
    c.shared = True
    c.allow_input = True
    r = c.execute("mouse_click", {"x": 99999, "y": 99999})
    assert r["ok"] is False and "超出" in r["error"]
    r = c.execute("mouse_click", {"x": 1, "y": 1, "button": "banana"})
    assert r["ok"] is False and "button" in r["error"]
    r = c.execute("keyboard_type", {"text": ""})
    assert r["ok"] is False and "text" in r["error"]
    r = c.execute("not_a_real_tool", {})
    assert r["ok"] is False
    assert "mouse_click" in SCREEN_TOOL_NAMES and "keyboard_type" in SCREEN_TOOL_NAMES
    assert "mouse_draw" in SCREEN_TOOL_NAMES


def test_mouse_click_refuses_own_window_occlusion_unless_explicitly_allowed(monkeypatch):
    import contextlib
    import app.screen as screen_mod

    class DummyGuard:
        def mouse_lease(self):
            return contextlib.nullcontext()

    c = ScreenController()
    c.shared = True
    c.allow_input = True
    c.guard = DummyGuard()
    c._monitors = [{"index": 1, "left": 0, "top": 0, "width": 1920, "height": 1080,
                    "is_primary": True, "name": "test"}]
    c.active_monitor = 1
    monkeypatch.setattr(screen_mod, "_own_window_title_at", lambda gx, gy: "SkyDive DeepSeek")
    r = c.execute("mouse_click", {"x": 100, "y": 100})
    assert r["ok"] is False and "allow_own_window=true" in r["error"] and "挡住了" in r["error"]
    # Explicit opt-in (user asked to operate SkyDive's own console) reaches the click path.
    moves, clicks, restored = [], [], []
    monkeypatch.setattr(screen_mod, "cursor_position", lambda: (5, 6))
    monkeypatch.setattr(c, "_move_global", lambda gx, gy: moves.append((gx, gy)))
    monkeypatch.setattr(screen_mod, "_mouse_event", lambda *a, **k: clicks.append(1))
    monkeypatch.setattr(c, "_restore_cursor", lambda pos: restored.append(pos))
    r2 = c.execute("mouse_click", {"x": 100, "y": 100, "allow_own_window": True})
    assert r2["ok"] is True and moves == [(100, 100)] and len(clicks) == 2 and restored == [(5, 6)]


def test_ellipse_outline_is_closed_smooth_circle():
    pts = _ellipse_outline_points(500, 420, 150, 150, -90, 360, 96)
    assert len(pts) == 97
    assert abs(pts[0][0] - pts[-1][0]) < 1e-6 and abs(pts[0][1] - pts[-1][1]) < 1e-6
    radii = [math.hypot(x - 500, y - 420) for x, y in pts]
    assert min(radii) > 149.99 and max(radii) < 150.01
    # every consecutive step is a tiny arc (smooth), not a chord across the circle
    steps = [math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) for i in range(96)]
    assert max(steps) < 11.0 and sum(steps) > 930
    arc = _ellipse_outline_points(100, 100, 80, 40, 0, 180, 48)
    assert len(arc) == 49 and arc[0] == (180.0, 100.0) and abs(arc[-1][0] - 20.0) < 1e-6


def test_catmull_rom_smooths_plot_without_changing_anchors():
    src = [(10.0, 10.0), (40.0, 10.0), (55.0, 35.0), (40.0, 60.0), (10.0, 60.0)]
    pts = _catmull_rom_points(src, closed=True, samples_per_segment=8)
    assert len(pts) == len(src) * 8 + 1
    assert pts[0] == src[0] and pts[-1] == src[0]
    for i, anchor in enumerate(src):
        x, y = pts[i * 8]
        assert abs(x - anchor[0]) < 1e-6 and abs(y - anchor[1]) < 1e-6
    open_pts = _catmull_rom_points(src, closed=False, samples_per_segment=8)
    assert open_pts[0] == src[0] and open_pts[-1] == src[-1]
    # Uniform Catmull-Rom may overshoot slightly beyond the control points.
    assert min(p[1] for p in open_pts) >= 5.0


def test_mouse_draw_validates_geometry_without_moving_cursor():
    c = ScreenController()
    c.shared = True
    c.allow_input = True
    before = None
    from app.screen import cursor_position
    before = cursor_position()
    assert c.execute("mouse_draw", {"shape": "hexagon"})["ok"] is False
    assert c.execute("mouse_draw", {"shape": "circle", "center_x": 5, "center_y": 5, "radius": 50})["ok"] is False
    assert c.execute("mouse_draw", {"shape": "circle", "center_x": 200, "center_y": 200, "radius": 20, "sweep_deg": 0})["ok"] is False
    assert c.execute("mouse_draw", {"shape": "points", "points": [[200, 200], [99999, 200]]})["ok"] is False
    assert c.execute("mouse_draw", {"shape": "points", "points": [[200, 200]]})["ok"] is False
    assert cursor_position() == before


def test_user_abort_epoch_and_keyboard_abort_hooks():
    c = ScreenController()
    c.shared = True
    c.allow_input = True
    before = c._current_action_epoch()
    c.request_action_abort()
    assert c._current_action_epoch() == before + 1
    # Pre-cancelled keyboard actions must not send even a single key.
    with pytest.raises(_InputAborted):
        _type_unicode("abc", lambda: True)
    with pytest.raises(_InputAborted):
        _press_keys("ctrl+a", lambda: True)
