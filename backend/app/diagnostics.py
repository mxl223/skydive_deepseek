"""Local-only rotating diagnostic log and ZIP export for troubleshooting.

The log is designed for the user to inspect and selectively send us when something
goes wrong.  It never records API keys, audio samples, screenshot data or clipboard
contents.  Recognized speech text can be disabled from Settings (privacy).
"""
from __future__ import annotations

import json
import platform
import sys
import threading
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
LOG_DIR = ROOT / "logs"
DIAG_PATH = LOG_DIR / "diagnostics.log"
MAX_BYTES = 2 * 1024 * 1024
BACKUP_COUNT = 4
APP_VERSION = "stable-v2.0+"

_LOCK = threading.Lock()
_TRANSCRIPTS_ENABLED = True
_SECRET_TOKENS = ("api_key", "apikey", "token", "password", "secret", "authorization", "credential")
_TEXT_KEYS = {"text", "candidate", "transcript", "command", "raw_text", "heard", "utterance", "speech_text"}


def set_transcripts_enabled(value: bool) -> None:
    global _TRANSCRIPTS_ENABLED
    _TRANSCRIPTS_ENABLED = bool(value)


def transcripts_enabled() -> bool:
    return _TRANSCRIPTS_ENABLED


def log_dir() -> Path:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    return LOG_DIR


def _clean(value: Any, *, key: str | None = None, depth: int = 0) -> Any:
    if key is not None:
        low = str(key).lower()
        if any(tok in low for tok in _SECRET_TOKENS):
            return "<redacted>"
        if low in {"pcm", "pcm_base64", "data_url", "image", "image_url", "screenshot"}:
            return "<omitted>"
    if isinstance(value, str):
        if key is not None and str(key).lower() in _TEXT_KEYS and not _TRANSCRIPTS_ENABLED:
            return "<识别文字已关闭>"
        return value[:800]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    if depth >= 4:
        return str(value)[:200]
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in list(value.items())[:40]:
            low = str(k).lower()
            if any(tok in low for tok in _SECRET_TOKENS):
                out[str(k)] = "<redacted>"
                continue
            if low in {"pcm", "pcm_base64", "data_url", "image", "image_url", "screenshot"}:
                out[str(k)] = "<omitted>"
                continue
            out[str(k)] = _clean(v, key=str(k), depth=depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_clean(v, depth=depth + 1) for v in list(value)[:20]]
    return str(value)[:300]


def _rotate_if_needed(coming: int) -> None:
    try:
        if not DIAG_PATH.exists() or DIAG_PATH.stat().st_size + coming <= MAX_BYTES:
            return
        for i in range(BACKUP_COUNT - 1, 0, -1):
            src = DIAG_PATH.with_name(DIAG_PATH.name + f".{i}")
            dst = DIAG_PATH.with_name(DIAG_PATH.name + f".{i + 1}")
            if src.exists():
                if dst.exists():
                    dst.unlink()
                src.replace(dst)
        oldest = DIAG_PATH.with_name(DIAG_PATH.name + f".{BACKUP_COUNT + 1}")
        if oldest.exists():
            oldest.unlink()
        first = DIAG_PATH.with_name(DIAG_PATH.name + ".1")
        if first.exists():
            first.unlink()
        DIAG_PATH.replace(first)
    except Exception:
        pass


def log_event(category: str, event: str, **fields: Any) -> None:
    """Append one JSON line; never raises and never blocks the app."""
    try:
        record: dict[str, Any] = {
            "ts": datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "cat": str(category)[:40],
            "event": str(event)[:80],
        }
        for key, value in fields.items():
            if any(tok in str(key).lower() for tok in _SECRET_TOKENS):
                continue
            cleaned = _clean(value, key=str(key))
            if cleaned is not None:
                record[str(key)] = cleaned
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        data = line.encode("utf-8")
        with _LOCK:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            _rotate_if_needed(len(data))
            with DIAG_PATH.open("a", encoding="utf-8") as f:
                f.write(line)
    except Exception:
        pass


def recent_text(max_lines: int = 200) -> str:
    """Recent diagnostic log lines for a 'copy diagnostics' button."""
    try:
        if not DIAG_PATH.exists():
            return ""
        lines = DIAG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(lines[-max(1, int(max_lines)):])
    except Exception:
        return ""


def export_bundle(dest_path: str | Path, prefs: dict[str, Any] | None = None) -> str:
    """Create a ZIP with diagnostics/desktop logs + sanitized settings snapshot."""
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    system = {
        "app_version": APP_VERSION,
        "exported_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "platform": platform.platform(),
        "python": sys.version.split()[0],
    }
    safe_prefs = _clean(prefs or {})
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(LOG_DIR.glob("diagnostics.log*")) + sorted(LOG_DIR.glob("desktop.log*")):
            try:
                zf.write(path, arcname="logs/" + path.name)
            except Exception:
                pass
        zf.writestr("system.json", json.dumps(system, ensure_ascii=False, indent=2))
        zf.writestr("settings_snapshot.json", json.dumps(safe_prefs, ensure_ascii=False, indent=2))
        zf.writestr(
            "README.txt",
            "SkyDive diagnostic bundle.\n\n"
            "Contains local diagnostics logs and settings snapshot (no API key, no audio, no screenshots).\n"
            "Review it before sharing. Transcript text may be included unless disabled in Settings.\n",
        )
    return str(dest)
