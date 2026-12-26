from __future__ import annotations

import json
import zipfile

from app import diagnostics as diag


def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(diag, "LOG_DIR", tmp_path)
    monkeypatch.setattr(diag, "DIAG_PATH", tmp_path / "diagnostics.log")


def test_diagnostic_log_redacts_secrets_and_honors_transcript_privacy(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    old = diag.transcripts_enabled()
    try:
        diag.set_transcripts_enabled(True)
        diag.log_event(
            "voice", "candidate", text="打开画图", api_key="SECRET-KEY", token="SECRET-TOKEN",
            pcm="RAW-AUDIO", image_url="data:image/png;base64,IMGDATA",
            nested={"password": "SECRET-PASS", "text": "保留的文字"},
        )
        diag.set_transcripts_enabled(False)
        diag.log_event("voice", "candidate", text="不能写出的识别文字", command="不能写出的命令",
                       reason="echo")
        raw = diag.DIAG_PATH.read_text(encoding="utf-8")
        assert "SECRET" not in raw and "RAW-AUDIO" not in raw and "IMGDATA" not in raw
        records = [json.loads(line) for line in raw.splitlines()]
        assert records[0]["text"] == "打开画图"
        assert records[0]["nested"]["text"] == "保留的文字"
        assert records[1]["text"] != "不能写出的识别文字"
        assert records[1].get("command") == "<识别文字已关闭>"
        assert records[1]["reason"] == "echo"
    finally:
        diag.set_transcripts_enabled(old)


def test_diagnostic_bundle_contains_logs_without_api_secret(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    diag.log_event("voice", "probe_start", periodic=True)
    (tmp_path / "desktop.log").write_text("regular log\n", encoding="utf-8")
    dest = tmp_path / "out" / "bundle.zip"
    diag.export_bundle(dest, prefs={"barge_in_voice": True, "api_key": "SECRET", "mic_on": True})
    assert dest.exists()
    with zipfile.ZipFile(dest) as zf:
        names = set(zf.namelist())
        assert "logs/diagnostics.log" in names and "logs/desktop.log" in names
        assert "system.json" in names and "settings_snapshot.json" in names
        snapshot = zf.read("settings_snapshot.json").decode("utf-8")
        assert "SECRET" not in snapshot and "barge_in_voice" in snapshot
        assert json.loads(zf.read("system.json"))["app_version"] == diag.APP_VERSION
