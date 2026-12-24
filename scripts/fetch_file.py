"""Parallel, resumable downloader for large model archives (slow single connections)."""
from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from pathlib import Path

import httpx


def human(n: float) -> str:
    return f"{n / 1024 / 1024:.1f} MB"


def fetch(url: str, out: Path, workers: int = 8, min_chunk: int = 2 * 1024 * 1024) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": "Mozilla/5.0 skydive-model-fetch"}
    size = 0
    accept = ""
    last_exc: Exception | None = None
    for attempt in range(10):
        try:
            with httpx.Client(follow_redirects=True, timeout=httpx.Timeout(30.0, connect=15.0), headers=headers) as c:
                head = c.head(url)
                head.raise_for_status()
                size = int(head.headers.get("content-length", "0"))
                accept = head.headers.get("accept-ranges", "")
            last_exc = None
            break
        except Exception as exc:
            last_exc = exc
            print(f"[fetch] HEAD attempt {attempt + 1} failed: {type(exc).__name__}: {str(exc)[:100]}", flush=True)
            time.sleep(2 + attempt)
    if last_exc is not None:
        raise last_exc
    print(f"[fetch] {url}\n        size={human(size) if size else '?'} ranges={accept!r}", flush=True)
    if not size or size <= min_chunk or "bytes" not in accept.lower():
        with httpx.Client(follow_redirects=True, timeout=120, headers=headers) as c:
            with c.stream("GET", url) as r:
                r.raise_for_status()
                with open(out, "wb") as f:
                    for chunk in r.iter_bytes(1024 * 256):
                        f.write(chunk)
        print(f"[fetch] saved {out} ({human(out.stat().st_size)})", flush=True)
        return

    n = max(1, min(workers, size // (512 * 1024)))
    chunk = size // n
    ranges = [(i * chunk, (i + 1) * chunk - 1 if i < n - 1 else size - 1) for i in range(n)]
    parts = [out.with_suffix(out.suffix + f".part{i}") for i in range(n)]
    state = {"done": sum(p.stat().st_size for p in parts if p.exists()), "lock": threading.Lock()}
    started = time.monotonic()
    errors: list[str] = []

    def worker(i: int, start: int, end: int) -> None:
        part = parts[i]
        for attempt in range(6):
            try:
                have = part.stat().st_size if part.exists() else 0
                want = end - start + 1
                if have >= want:
                    return
                h = dict(headers)
                h["Range"] = f"bytes={start + have}-{end}"
                with httpx.Client(follow_redirects=True, timeout=httpx.Timeout(20.0, connect=12.0), headers=h) as c:
                    with c.stream("GET", url) as r:
                        if r.status_code not in (200, 206):
                            raise RuntimeError(f"HTTP {r.status_code}")
                        with open(part, "ab") as f:
                            for data in r.iter_bytes(1024 * 128):
                                f.write(data)
                                with state["lock"]:
                                    state["done"] += len(data)
                return
            except Exception as exc:  # retry from byte we already have
                errors.append(f"worker{i} attempt{attempt}: {type(exc).__name__}: {str(exc)[:120]}")
                time.sleep(1 + attempt)
        raise RuntimeError(f"worker {i} failed: {errors[-1]}")

    threads = [threading.Thread(target=worker, args=(i, s, e), daemon=True) for i, (s, e) in enumerate(ranges)]
    for t in threads:
        t.start()
    last = 0.0
    while any(t.is_alive() for t in threads):
        time.sleep(0.5)
        now = time.monotonic()
        if now - last >= 3:
            last = now
            speed = state["done"] / max(0.1, now - started) / 1024
            print(f"[fetch] {human(state['done'])} / {human(size)}  {speed:.0f} KB/s", flush=True)
    for t in threads:
        t.join()
    ok = all(p.exists() and p.stat().st_size == (e - s + 1) for p, (s, e) in zip(parts, ranges))
    if not ok:
        raise RuntimeError("one or more parts incomplete: " + "; ".join(errors[-3:]))
    with open(out, "wb") as dst:
        for p in parts:
            with open(p, "rb") as src:
                while True:
                    b = src.read(1024 * 1024)
                    if not b:
                        break
                    dst.write(b)
    for p in parts:
        p.unlink(missing_ok=True)
    print(f"[fetch] saved {out} ({human(out.stat().st_size)}) in {time.monotonic() - started:.0f}s", flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("out")
    ap.add_argument("--workers", type=int, default=8)
    a = ap.parse_args()
    fetch(a.url, Path(a.out), a.workers)
