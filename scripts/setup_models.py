"""Download and unpack the local speech/VAD models needed by SkyDive.

Usage (from an installed checkout, with venv active):
    python scripts/setup_models.py
    python scripts/setup_models.py --check
    python scripts/setup_models.py --root C:\\path\\to\\SkyDiveDeepSeek

Everything lives under ``models/`` (ignored by Git); nothing is uploaded.
Sources: official k2-fsa/sherpa-onnx GitHub releases and the Silero VAD model
mirrored in that release, over HTTPS.
"""
from __future__ import annotations

import argparse
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARCHIVES_REL = Path("models/_archives")

ASR_MODELS = [
    {
        "name": "sherpa-onnx-streaming-zipformer-zh-int8-2025-06-30",
        "kind": "asr",
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-streaming-zipformer-zh-int8-2025-06-30.tar.bz2",
        "required": {
            "encoder.int8.onnx": 50_000_000,
            "decoder.onnx": 1_000_000,
            "joiner.int8.onnx": 500_000,
            "tokens.txt": 1_000,
        },
    },
    {
        "name": "sherpa-onnx-paraformer-zh-int8-2025-10-07",
        "kind": "asr",
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-paraformer-zh-int8-2025-10-07.tar.bz2",
        "required": {
            "model.int8.onnx": 50_000_000,
            "tokens.txt": 1_000,
        },
    },
]
TTS_MODELS = [
    {
        "name": "vits-piper-zh_CN-xiao_ya-medium-int8",
        "kind": "tts",
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-piper-zh_CN-xiao_ya-medium-int8.tar.bz2",
        "required": {
            "zh_CN-xiao_ya-medium.onnx": 5_000_000,
            "zh_CN-xiao_ya-medium.onnx.json": 1_000,
            "tokens.txt": 100,
            "lexicon.txt": 10_000,
        },
    },
]
VAD_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx"
VAD_SIZE = 643_854


def _ok_file(path: Path, min_bytes: int) -> bool:
    try:
        return path.is_file() and path.stat().st_size >= min_bytes
    except OSError:
        return False


def model_status(root: Path) -> list[tuple[str, bool, list[str]]]:
    """Return (name, ok, missing_files) for every required model."""
    out = []
    for spec in ASR_MODELS + TTS_MODELS:
        folder = root / "models" / spec["kind"] / spec["name"]
        missing = [rel for rel, size in spec["required"].items() if not _ok_file(folder / rel, size)]
        out.append((spec["name"], not missing, missing))
    vad = root / "models" / "vad" / "silero_vad.onnx"
    out.append(("silero_vad.onnx", _ok_file(vad, VAD_SIZE - 10), [] if _ok_file(vad, VAD_SIZE - 10) else ["silero_vad.onnx"]))
    return out


def _fetch(url: str, out: Path) -> None:
    try:
        from fetch_file import fetch
    except Exception as exc:  # pragma: no cover - depends on environment
        raise SystemExit("缺少 httpx/下载工具，请先安装 requirements：%s" % exc)
    out.parent.mkdir(parents=True, exist_ok=True)
    fetch(url, out)


def _safe_extract(archive: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:bz2") as tf:
        members = tf.getmembers()
        for member in members:
            name = Path(member.name)
            if name.is_absolute() or ".." in name.parts:
                raise RuntimeError("拒绝解压不安全的归档路径：" + member.name)
        # Python 3.12+ supports the 'data' extraction filter (blocks links/path escapes).
        try:
            tf.extractall(dest, filter="data")
        except TypeError:  # older Python
            tf.extractall(dest)


def ensure_models(root: Path, check_only: bool = False) -> bool:
    root = Path(root).resolve()
    status = model_status(root)
    if check_only:
        for name, ok, missing in status:
            print(("[OK]   " if ok else "[MISS] ") + name + ("" if ok else " 缺少 " + ", ".join(missing)))
        return all(ok for _, ok, _ in status)

    archives = root / ARCHIVES_REL
    for spec in ASR_MODELS + TTS_MODELS:
        folder = root / "models" / spec["kind"] / spec["name"]
        missing = [rel for rel, size in spec["required"].items() if not _ok_file(folder / rel, size)]
        if not missing:
            print("[models] OK:", spec["name"], flush=True)
            continue
        archive = archives / (spec["name"] + ".tar.bz2")
        if not archive.exists() or archive.stat().st_size < 1_000_000:
            print("[models] downloading:", spec["name"], flush=True)
            _fetch(spec["url"], archive)
        else:
            print("[models] reuse archive:", archive.name, flush=True)
        print("[models] extracting:", spec["name"], "->", root / "models" / spec["kind"], flush=True)
        _safe_extract(archive, root / "models" / spec["kind"])
        missing = [rel for rel, size in spec["required"].items() if not _ok_file(folder / rel, size)]
        if missing:
            raise RuntimeError(f"模型 {spec['name']} 解压后仍缺少：{missing}")

    vad = root / "models" / "vad" / "silero_vad.onnx"
    if not _ok_file(vad, VAD_SIZE - 10):
        print("[models] downloading: silero_vad.onnx", flush=True)
        _fetch(VAD_URL, vad)
    if not _ok_file(vad, VAD_SIZE - 10):
        raise RuntimeError("Silero VAD 模型下载不完整。")
    print("[models] OK: silero_vad.onnx", flush=True)

    bad = [name for name, ok, _ in model_status(root) if not ok]
    if bad:
        raise RuntimeError("模型校验失败：" + ", ".join(bad))
    print("[models] all required models are ready.", flush=True)
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, default=ROOT, help="app root containing models/ (default: this repo)")
    ap.add_argument("--check", action="store_true", help="only verify that models exist; do not download")
    args = ap.parse_args()
    try:
        ensure_models(args.root, check_only=args.check)
        return 0
    except Exception as exc:
        print("[models] ERROR:", type(exc).__name__, str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
