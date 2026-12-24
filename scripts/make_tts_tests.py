"""Generate a small Chinese TTS test set with known reference text using DeepSeek TTS."""
from __future__ import annotations

import asyncio
import json
import wave
from pathlib import Path

from probe_deepseek_tools import OUT, TEXT, synth_ws, pcm_to_wav

SENTENCES = [
    TEXT,
    "明天下午三点半，提醒我去上海交通大学参加技术分享会。",
    "请把刚才的演示任务取消，然后查询一下还有没有其他的后台任务。",
    "这个方案还不太行，先停一下，我们换一个更简单的做法。",
    "请打开浏览器搜索 Skydive 的最新消息，并且总结成三句话。",
]


async def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    refs = []
    for i, text in enumerate(SENTENCES, 1):
        pcm, meta = await synth_ws(text)
        wav = pcm_to_wav(pcm, 24000)
        (OUT / f"test_{i}.wav").write_bytes(wav)
        refs.append({"file": f"test_{i}.wav", "text": text, "meta": meta})
        print(i, len(text), meta.get("first_audio_ms"), meta.get("total_ms"), len(pcm), flush=True)
    (OUT / "test_refs.json").write_text(json.dumps(refs, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
