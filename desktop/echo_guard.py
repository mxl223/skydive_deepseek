"""Small text-side guard against the assistant hearing its own TTS.

A laptop's microphone records the speakers as well as the user.  Before allowing a
voice barge-in during/just after TTS, we run a short ASR probe and reject candidates
that are mostly text the assistant was just reading.  Pure helper functions here so
the decision is unit-testable without audio hardware.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

_NON_WORD = re.compile(r"[^0-9a-z\u4e00-\u9fff]+")
_FILLERS = {
    "嗯", "啊", "哦", "呃", "额", "唔", "哈", "呀", "唉", "哎", "嗨",
    "嗯嗯", "啊啊", "哦哦", "呃呃", "哈哈", "呵呵", "嗯哼",
}


def normalize_echo_text(text: str | None) -> str:
    return _NON_WORD.sub("", (text or "").lower())


def looks_like_echo(candidate: str | None, recent_tts_chunks, threshold: float = 0.55) -> bool:
    """Return True when the candidate transcript is explainable by the AI's own TTS.

    ``recent_tts_chunks`` are the sentence texts attached to recent audio events.
    Empty candidates, exact substrings, and fuzzy variants (ASR errors/punctuation)
    of what the assistant just said count as echo.  A clearly different user phrase
    such as "停一下" does not.
    """
    a = normalize_echo_text(candidate)
    if not a:
        return True
    refs = [normalize_echo_text(c) for c in (recent_tts_chunks or [])]
    refs = [r for r in refs if r]
    if not refs:
        return False

    haystacks = list(refs)
    for n in (2, 3):
        if len(refs) >= n:
            haystacks.extend("".join(refs[i:i + n]) for i in range(len(refs) - n + 1))

    if len(a) >= 3:
        if any(a in b for b in haystacks):
            return True

    if len(a) < 2:
        # A single syllable not found verbatim in the AI text is most likely a real
        # interruption (e.g. "停"); avoid suppressing short user commands.
        return False

    need = min(3, len(a))
    for b in haystacks:
        matcher = SequenceMatcher(None, a, b, autojunk=False)
        matched = sum(block.size for block in matcher.get_matching_blocks())
        if matched >= need and matched / len(a) >= threshold:
            return True
    return False


def is_meaningful_barge_in(candidate: str | None) -> bool:
    """Reject empty ASR results and single-syllable noise for voice interruption.

    A high-sensitivity laptop microphone can hear keyboard taps, fans or a cough; a
    speech detector rising is not enough to cancel a running AI turn.  Short explicit
    stop words ("停", "取消") are still accepted, but "嗯"/"啊" or one stray syllable is
    treated as noise.
    """
    n = normalize_echo_text(candidate)
    if not n or n in _FILLERS:
        return False
    if n in {"停", "停一下", "停下", "停止", "暂停", "取消", "别动", "不要", "别说了", "等一下", "等等"}:
        return True
    return len(n) >= 2
