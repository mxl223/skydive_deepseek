from __future__ import annotations

import json

from desktop.preferences import DEFAULTS, DesktopPreferences


def test_preferences_roundtrip_and_normalization(tmp_path, monkeypatch):
    monkeypatch.delenv("SKYDIVE_DESKTOP_PREFS_PATH", raising=False)
    path = tmp_path / "desktop_preferences.json"
    prefs = DesktopPreferences(path)
    assert prefs.data == DEFAULTS
    prefs.update(
        mic_on=True, wake_required=True, barge_in_voice=True,
        screen_shared=True, allow_input=True,
        mic_device_name="麦克风 (Realtek(R) Audio)", mic_device_index=3,
    )
    loaded = DesktopPreferences(path)
    assert loaded.get("mic_on") is True
    assert loaded.get("wake_required") is True
    assert loaded.get("barge_in_voice") is True
    assert loaded.get("screen_shared") is True
    assert loaded.get("allow_input") is True
    assert loaded.get("mic_device_name") == "麦克风 (Realtek(R) Audio)"
    assert loaded.get("mic_device_index") == 3
    # Permission consistency: allow_input cannot be true without screen sharing.
    loaded.update(screen_shared=False)
    assert loaded.get("allow_input") is False
    assert DesktopPreferences(path).get("screen_shared") is False


def test_preferences_bad_file_and_types_fall_back_safely(tmp_path, monkeypatch):
    monkeypatch.delenv("SKYDIVE_DESKTOP_PREFS_PATH", raising=False)
    path = tmp_path / "prefs.json"
    path.write_text("{not valid json", encoding="utf-8")
    assert DesktopPreferences(path).data == DEFAULTS
    path.write_text(json.dumps({
        "mic_on": "yes", "wake_required": True, "barge_in_voice": 1,
        "screen_shared": True, "allow_input": True,
        "mic_device_name": "Mic A", "mic_device_index": "5",
    }), encoding="utf-8")
    p = DesktopPreferences(path)
    assert p.get("mic_on") is False  # only real booleans are accepted
    assert p.get("wake_required") is True
    assert p.get("barge_in_voice") is False
    assert p.get("screen_shared") is True and p.get("allow_input") is True
    assert p.get("mic_device_name") == "Mic A"
    assert p.get("mic_device_index") is None


def test_preferences_env_override_used_by_default(tmp_path, monkeypatch):
    path = tmp_path / "env_prefs.json"
    monkeypatch.setenv("SKYDIVE_DESKTOP_PREFS_PATH", str(path))
    first = DesktopPreferences()
    first.update(wake_required=True, barge_in_voice=True)
    assert path.exists()
    second = DesktopPreferences()
    assert second.get("wake_required") is True and second.get("barge_in_voice") is True


def test_preferences_hotkeys_roundtrip_and_sanitize(tmp_path, monkeypatch):
    monkeypatch.delenv("SKYDIVE_DESKTOP_PREFS_PATH", raising=False)
    path = tmp_path / "hotkey_prefs.json"
    prefs = DesktopPreferences(path)
    from desktop.hotkeys import DEFAULT_HOTKEYS
    assert prefs.get("hotkeys") == DEFAULT_HOTKEYS
    prefs.update(hotkeys={"ptt": "Ctrl+Shift+F9", "toggle_mic": "", "text_input": "alt+ctrl+t",
                          "resume_ai": "Ctrl+Alt+R"})
    loaded = DesktopPreferences(path)
    assert loaded.get("hotkeys") == {
        "ptt": "Ctrl+Shift+F9", "toggle_mic": "", "text_input": "Ctrl+Alt+T", "resume_ai": "Ctrl+Alt+R",
    }
    path.write_text(json.dumps({"hotkeys": {"ptt": "bad", "text_input": 123, "resume_ai": None}}),
                    encoding="utf-8")
    p = DesktopPreferences(path)
    assert p.get("hotkeys")["ptt"] == DEFAULT_HOTKEYS["ptt"]
    assert p.get("hotkeys")["text_input"] == DEFAULT_HOTKEYS["text_input"]
    assert p.get("hotkeys")["resume_ai"] == DEFAULT_HOTKEYS["resume_ai"]


def test_caption_position_defaults_roundtrip_and_invalid_fallback(tmp_path, monkeypatch):
    monkeypatch.delenv("SKYDIVE_DESKTOP_PREFS_PATH", raising=False)
    path = tmp_path / "caption_prefs.json"
    prefs = DesktopPreferences(path)
    assert prefs.get("caption_position") == "bottom_center"
    prefs.update(caption_position="top_right")
    assert DesktopPreferences(path).get("caption_position") == "top_right"
    prefs.update(caption_position="somewhere_bad")
    assert prefs.get("caption_position") == "bottom_center"
