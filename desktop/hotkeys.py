"""User-configurable global shortcuts for SkyDive.

Parsing/formatting lives here (pure Python) so it can be tested without Qt/Win32.
Global registration and key-release polling are implemented in qt_ui.GlobalHotkey.
"""
from __future__ import annotations

from collections import OrderedDict
from typing import Any

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

# Order is also the order shown in the shortcuts dialog.
ACTIONS: "OrderedDict[str, str]" = OrderedDict([
    ("ptt", "按住说话"),
    ("toggle_mic", "打开 / 关闭麦克风"),
    ("text_input", "文字输入"),
    ("resume_ai", "恢复 AI"),
])

DEFAULT_HOTKEYS: dict[str, str] = {
    "ptt": "Ctrl+Alt+V",
    "toggle_mic": "Ctrl+Alt+Shift+M",
    "text_input": "Ctrl+Alt+Space",
    "resume_ai": "Ctrl+Alt+R",
}

_NAMED_KEYS = {
    "space": 0x20, "tab": 0x09, "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B,
    "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D, "ins": 0x2D,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "pause": 0x13, "printscreen": 0x2C,
    ",": 0xBC, ".": 0xBE, "/": 0xBF, ";": 0xBA, "'": 0xDE,
    "[": 0xDB, "]": 0xDD, "\\": 0xDC, "-": 0xBD, "=": 0xBB, "`": 0xC0,
}
_VK_TO_NAME: dict[int, str] = {
    0x20: "Space", 0x09: "Tab", 0x0D: "Enter", 0x1B: "Esc", 0x08: "Backspace",
    0x2E: "Delete", 0x2D: "Insert", 0x24: "Home", 0x23: "End",
    0x21: "PageUp", 0x22: "PageDown", 0x26: "Up", 0x28: "Down",
    0x25: "Left", 0x27: "Right", 0x13: "Pause", 0x2C: "PrintScreen",
    0xBC: ",", 0xBE: ".", 0xBF: "/", 0xBA: ";", 0xDE: "'",
    0xDB: "[", 0xDD: "]", 0xDC: "\\", 0xBD: "-", 0xBB: "=", 0xC0: "`",
}
for _i in range(1, 25):
    _NAMED_KEYS[f"f{_i}"] = 0x70 + _i - 1
    _VK_TO_NAME[0x70 + _i - 1] = f"F{_i}"


def _key_to_vk(name: str) -> int | None:
    raw = str(name or "").strip()
    low = raw.lower()
    if low in _NAMED_KEYS:
        return _NAMED_KEYS[low]
    if len(raw) == 1 and raw.isascii() and raw.isalnum():
        return ord(raw.upper())
    return None


def parse_hotkey(text: Any) -> tuple[int, int] | None:
    """Parse 'Ctrl+Alt+V' -> (RegisterHotKey modifier mask, virtual key).

    A bare letter/digit is rejected so a global shortcut can never swallow ordinary
    typing; function keys F1-F24 may be used without modifiers.
    """
    if not isinstance(text, str):
        return None
    parts = [p.strip() for p in text.replace(" ", "").split("+") if p.strip()]
    if not parts:
        return None
    mods = 0
    key: int | None = None
    for part in parts:
        low = part.lower()
        if low in {"ctrl", "control"}:
            mods |= MOD_CONTROL
        elif low == "alt":
            mods |= MOD_ALT
        elif low == "shift":
            mods |= MOD_SHIFT
        elif low in {"win", "windows", "meta", "super"}:
            mods |= MOD_WIN
        else:
            if key is not None:
                return None
            key = _key_to_vk(part)
            if key is None:
                return None
    if key is None:
        return None
    if not mods and not (0x70 <= key <= 0x87):
        return None
    return mods, key


def format_hotkey(mods: int, key: int) -> str:
    parts: list[str] = []
    if mods & MOD_CONTROL:
        parts.append("Ctrl")
    if mods & MOD_ALT:
        parts.append("Alt")
    if mods & MOD_SHIFT:
        parts.append("Shift")
    if mods & MOD_WIN:
        parts.append("Win")
    if 0x41 <= key <= 0x5A or 0x30 <= key <= 0x39:
        parts.append(chr(key))
    else:
        parts.append(_VK_TO_NAME.get(key, f"VK_0x{key:02X}"))
    return "+".join(parts)


def normalize_hotkey(text: Any) -> str | None:
    parsed = parse_hotkey(text)
    if parsed is None:
        return None
    return format_hotkey(*parsed)


def sanitize_hotkeys(raw: Any) -> dict[str, str]:
    """Return all action keys with valid canonical shortcuts or '' (disabled)."""
    out = dict(DEFAULT_HOTKEYS)
    if not isinstance(raw, dict):
        return out
    for action in ACTIONS:
        if action not in raw:
            continue
        value = raw.get(action)
        if value == "":
            out[action] = ""
            continue
        normalized = normalize_hotkey(value)
        if normalized is not None:
            out[action] = normalized
    return out


def hotkey_labels() -> dict[str, str]:
    return dict(ACTIONS)
