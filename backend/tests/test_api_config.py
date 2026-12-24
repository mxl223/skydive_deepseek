from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

import app.config as cfg
from app.deepseek import DeepSeekClient


def _fake_settings(api_key: str = "", base_url: str = "https://api.deepseek.com",
                   model: str = "deepseek-flash"):
    return SimpleNamespace(deepseek_api_key=api_key, deepseek_base_url=base_url,
                           deepseek_model=model, deepseek_thinking=False)


def test_saved_api_config_overrides_environment_and_roundtrips(tmp_path, monkeypatch):
    path = tmp_path / "api_config.json"
    monkeypatch.setattr(cfg, "API_CONFIG_PATH", path)
    monkeypatch.setattr(cfg, "settings", _fake_settings(api_key="env-key-should-be-fallback",
                                                       model="env-model"))
    assert cfg.get_api_config()["api_key"] == "env-key-should-be-fallback"
    saved = cfg.save_api_config("test-key-1234567890", "https://example.com/", "ui-model")
    assert saved == {"api_key": "test-key-1234567890", "base_url": "https://example.com", "model": "ui-model"}
    assert path.exists()
    # UI-saved values win over env/.env fallback.
    assert cfg.get_api_config() == saved
    # Updating again replaces the same local file; no trailing slash is stored.
    again = cfg.save_api_config("test-key-0987654321", "http://localhost:8000/", "other")
    assert again["base_url"] == "http://localhost:8000"
    assert cfg.get_api_config()["api_key"] == "test-key-0987654321"


def test_api_config_validates_bad_input(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "API_CONFIG_PATH", tmp_path / "api.json")
    monkeypatch.setattr(cfg, "settings", _fake_settings())
    for args in [
        ("", "https://api.deepseek.com", "deepseek-flash"),
        ("test-key-has space", "https://api.deepseek.com", "deepseek-flash"),
        ("short", "https://api.deepseek.com", "deepseek-flash"),
        ("test-key-1234567890", "ftp://bad.example", "deepseek-flash"),
        ("test-key-1234567890", "not-a-url", "deepseek-flash"),
    ]:
        with pytest.raises(ValueError):
            cfg.save_api_config(*args)
    assert not (tmp_path / "api.json").exists()


def test_deepseek_client_requires_key_and_reloads_on_config_change(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "API_CONFIG_PATH", tmp_path / "api_config.json")
    monkeypatch.setattr(cfg, "settings", _fake_settings())
    monkeypatch.setattr("app.deepseek.get_api_config", cfg.get_api_config)
    client = DeepSeekClient()
    assert client._ensure_client() is None

    async def consume():
        async for _ in client.stream_round([{"role": "user", "content": "hi"}]):
            pass

    with pytest.raises(RuntimeError, match="API Key"):
        asyncio.run(consume())

    cfg.save_api_config("test-key-1234567890", "https://example.com", "model-a")
    first = client._ensure_client()
    assert first is not None
    assert first.api_key == "test-key-1234567890"
    assert str(first.base_url).rstrip("/") == "https://example.com"
    assert client._ensure_client() is first  # unchanged config reuses the client

    cfg.save_api_config("test-key-0987654321", "https://example.org", "model-b")
    second = client._ensure_client()
    assert second is not None and second is not first
    assert second.api_key == "test-key-0987654321"
    assert str(second.base_url).rstrip("/") == "https://example.org"
