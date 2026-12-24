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
