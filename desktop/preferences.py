"""Persistent desktop preferences (user-requested).

The stable backend still starts with all permissions off by default.  Only the
default Qt desktop UI reads/writes this small JSON file, so a user who turns on
麦克风/屏幕共享/允许操作 etc. does not have to re-enable them on every launch.
Set ``SKYDIVE_DESKTOP_PREFS_PATH`` to use an isolated file (tests/smoke).
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from .hotkeys import DEFAULT_HOTKEYS, sanitize_hotkeys

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PATH = ROOT / "data" / "desktop_preferences.json"

DEFAULTS: dict[str, Any] = {
    "mic_on": False,
    "wake_required": False,
    "barge_in_voice": False,
    "screen_shared": False,
    "allow_input": False,
    "mic_device_name": "",
    "mic_device_index": None,
    "hotkeys": dict(DEFAULT_HOTKEYS),
    "caption_position": "bottom_center",
    "diagnostic_transcripts": True,
}
_BOOL_KEYS = ("mic_on", "wake_required", "barge_in_voice", "screen_shared", "allow_input",
              "diagnostic_transcripts")
CAPTION_POSITION_CHOICES: list[tuple[str, str]] = [
    ("bottom_center", "底部居中（默认）"),
    ("top_center", "顶部居中"),
    ("top_right", "右上角"),
    ("bottom_right", "右下角"),
]
CAPTION_POSITION_VALUES = {value for value, _label in CAPTION_POSITION_CHOICES}
DEFAULT_CAPTION_POSITION = "bottom_center"


def sanitize_caption_position(value: Any) -> str:
    return value if isinstance(value, str) and value in CAPTION_POSITION_VALUES else DEFAULT_CAPTION_POSITION


def _sanitize(raw: dict[str, Any]) -> dict[str, Any]:
    out = dict(DEFAULTS)
    out["hotkeys"] = sanitize_hotkeys(raw.get("hotkeys") if isinstance(raw, dict) else None)
    if not isinstance(raw, dict):
        return out
    for key in _BOOL_KEYS:
        value = raw.get(key)
        if isinstance(value, bool):
            out[key] = value
    name = raw.get("mic_device_name")
    if isinstance(name, str):
        out["mic_device_name"] = name[:240]
    idx = raw.get("mic_device_index")
    if isinstance(idx, int) and not isinstance(idx, bool) and 0 <= idx <= 10_000:
        out["mic_device_index"] = idx
    if not out["screen_shared"]:
        out["allow_input"] = False
    out["caption_position"] = sanitize_caption_position(raw.get("caption_position"))
    return out


class DesktopPreferences:
    """Atomic JSON persistence for the handful of startup settings in the Qt UI."""

    def __init__(self, path: str | Path | None = None) -> None:
        env_path = os.environ.get("SKYDIVE_DESKTOP_PREFS_PATH")
        self.path = Path(path or env_path or DEFAULT_PATH)
        self._lock = threading.Lock()
        self.data: dict[str, Any] = dict(DEFAULTS)
        self.load()

    def load(self) -> dict[str, Any]:
        with self._lock:
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                self.data = _sanitize(raw if isinstance(raw, dict) else {})
            except Exception:
                self.data = dict(DEFAULTS)
            return dict(self.data)

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self.data.get(key, default)

    def update(self, **changes: Any) -> dict[str, Any]:
        with self._lock:
            merged = dict(self.data)
            merged.update(changes)
            self.data = _sanitize(merged)
            self._write_locked()
            return dict(self.data)

    def save(self) -> None:
        with self._lock:
            self._write_locked()

    def _write_locked(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.path)
        except Exception:
            # Preferences must never crash the UI; the in-memory values still work.
            pass
