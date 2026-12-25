from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

# User-saved API settings live OUTSIDE Git (data/ is ignored).  Environment/.env
# values are the fallback for existing installations and headless use; once the
# user saves the in-app API settings, those values take effect on the next model
# request without restarting SkyDive.
API_CONFIG_PATH = Path(os.environ.get("SKYDIVE_API_CONFIG_PATH") or (ROOT / "data" / "api_config.json"))
_api_config_lock = threading.Lock()
DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEFAULT_DEEPSEEK_MODEL = "deepseek-flash"


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    root: Path = ROOT
    models_dir: Path = ROOT / "models"
    deepseek_api_key: str = os.getenv("DEEPSEEK_API_KEY", "")
    deepseek_base_url: str = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    # deepseek-flash is the real-time / Computer Use model on the DeepSeek platform.
    deepseek_model: str = os.getenv("DEEPSEEK_MODEL", "deepseek-flash")
    deepseek_thinking: bool = os.getenv("DEEPSEEK_THINKING", "0") in {"1", "true", "True"}
    host: str = os.getenv("SKYDIVE_HOST", "127.0.0.1")
    port: int = _int_env("SKYDIVE_PORT", 8765)
    asr_engine: str = os.getenv("SKYDIVE_ASR", "local")
    tts_engine: str = os.getenv("SKYDIVE_TTS", "local")
    tts_voice: str = os.getenv("SKYDIVE_TTS_VOICE", "0")
    tts_speed: float = float(os.getenv("SKYDIVE_TTS_SPEED", "1.2"))
    sample_rate: int = 16000
    # Use the DeepSeek file-ASR endpoint as an optional accuracy refiner.
    deepseek_asr_refine: bool = os.getenv("SKYDIVE_DEEPSEEK_ASR_REFINE", "1") in {"1", "true", "True"}
    # Let a fast DeepSeek call decide whether a voice transcript is a command for the
    # assistant or background chatter/music/noise, and extract the command from mixed
    # speech before anything reaches the main conversation. Set to 0 to disable.
    voice_intent_gate: bool = os.getenv("SKYDIVE_VOICE_INTENT_GATE", "1").strip().lower() not in {"0", "false", "off", "no"}


settings = Settings()


def _read_saved_api_config() -> dict[str, str]:
    try:
        raw = json.loads(API_CONFIG_PATH.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
        out: dict[str, str] = {}
        for key in ("api_key", "base_url", "model"):
            value = raw.get(key)
            if isinstance(value, str) and value.strip():
                out[key] = value.strip()
        return out
    except Exception:
        return {}


def get_api_config() -> dict[str, str]:
    """Return the effective DeepSeek settings (UI-saved > .env/environment > defaults)."""
    saved = _read_saved_api_config()
    api_key = saved.get("api_key") or settings.deepseek_api_key or ""
    base_url = saved.get("base_url") or settings.deepseek_base_url or DEFAULT_DEEPSEEK_BASE_URL
    model = saved.get("model") or settings.deepseek_model or DEFAULT_DEEPSEEK_MODEL
    return {
        "api_key": api_key.strip(),
        "base_url": base_url.strip().rstrip("/"),
        "model": model.strip(),
    }


def save_api_config(api_key: str, base_url: str, model: str) -> dict[str, str]:
    """Persist API settings locally (ignored by Git). Returns the normalized config."""
    key = str(api_key or "").strip()
    base = str(base_url or "").strip().rstrip("/")
    mdl = str(model or "").strip() or DEFAULT_DEEPSEEK_MODEL
    if not key:
        raise ValueError("DeepSeek API Key 不能为空。")
    if not (base.startswith("https://") or base.startswith("http://")):
        raise ValueError("API Base URL 必须以 https:// 或 http:// 开头。")
    if any(ch.isspace() for ch in key):
        raise ValueError("DeepSeek API Key 不能包含空白字符。")
    if len(key) < 8:
        raise ValueError("DeepSeek API Key 看起来过短。")
    data = {"api_key": key, "base_url": base, "model": mdl}
    with _api_config_lock:
        API_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = API_CONFIG_PATH.with_name(API_CONFIG_PATH.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(API_CONFIG_PATH)
        try:
            os.chmod(API_CONFIG_PATH, 0o600)
        except Exception:
            pass
    return get_api_config()
