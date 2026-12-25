from __future__ import annotations

from desktop.hotkeys import (ACTIONS, DEFAULT_HOTKEYS, format_hotkey, normalize_hotkey,
                             parse_hotkey, sanitize_hotkeys)


def test_parse_and_format_hotkeys():
    assert parse_hotkey("Ctrl+Alt+V") == (0x0001 | 0x0002, ord("V"))
    assert parse_hotkey("control + alt + space") == (0x0001 | 0x0002, 0x20)
    assert parse_hotkey("Ctrl+Shift+F8") == (0x0002 | 0x0004, 0x77)
    assert normalize_hotkey("alt+ctrl+v") == "Ctrl+Alt+V"
    assert normalize_hotkey("win+alt+t") == "Alt+Win+T"
    # Bare letters/digits are rejected; F-keys are allowed alone.
    assert parse_hotkey("v") is None and parse_hotkey("5") is None
    assert parse_hotkey("F8") == (0, 0x77)
    assert parse_hotkey("Ctrl+") is None and parse_hotkey("") is None
    assert parse_hotkey("Ctrl+A+B") is None and parse_hotkey("Ctrl+NotAKey") is None
    assert format_hotkey(0x0001 | 0x0002, ord("V")) == "Ctrl+Alt+V"
    assert set(DEFAULT_HOTKEYS) == set(ACTIONS)


def test_sanitize_hotkeys_defaults_clears_and_rejects_invalid():
    assert sanitize_hotkeys(None) == DEFAULT_HOTKEYS
    custom = sanitize_hotkeys({
        "ptt": "alt+ctrl+v", "toggle_mic": "", "text_input": "invalid",
        "resume_ai": "Ctrl+Shift+F4", "unknown": "Ctrl+Alt+Z",
    })
    assert custom["ptt"] == "Ctrl+Alt+V"
    assert custom["toggle_mic"] == ""  # explicit clear = disabled
    assert custom["text_input"] == DEFAULT_HOTKEYS["text_input"]  # invalid -> default
    assert custom["resume_ai"] == "Ctrl+Shift+F4"
    assert "unknown" not in custom
