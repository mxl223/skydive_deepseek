from __future__ import annotations

import asyncio
import time
from typing import Any, AsyncIterator

from openai import AsyncOpenAI

from .config import get_api_config, settings


class DeepSeekClient:
    def __init__(self, api_key: str | None = None, base_url: str | None = None) -> None:
        self._explicit_api_key = api_key
        self._explicit_base_url = base_url
        self.client: AsyncOpenAI | None = None
        self._client_signature: tuple[str, str] | None = None

    def _effective(self) -> tuple[str, str, str]:
        runtime = get_api_config()
        api_key = self._explicit_api_key or runtime["api_key"]
        base_url = self._explicit_base_url or runtime["base_url"]
        model = runtime["model"]
        return api_key, base_url, model

    def _new_client(self, api_key: str, base_url: str) -> AsyncOpenAI:
        return AsyncOpenAI(api_key=api_key, base_url=base_url, timeout=90.0, max_retries=1)

    def _ensure_client(self) -> AsyncOpenAI | None:
        api_key, base_url, _ = self._effective()
        if not api_key:
            self.client = None
            self._client_signature = None
            return None
        signature = (api_key, base_url)
        if self.client is None or self._client_signature != signature:
            self.client = self._new_client(api_key, base_url)
            self._client_signature = signature
        return self.client

    async def stream_round(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        model: str | None = None,
    ) -> AsyncIterator[dict]:
        """Yield delta/reasoning events and a final 'done' event for one model round."""
        client = self._ensure_client()
        if client is None:
            raise RuntimeError(
                "尚未配置 DeepSeek API Key：请在 SkyDive 右下角“设置”→“API 设置”中填写并保存，"
                "或设置环境变量 DEEPSEEK_API_KEY（也可以用 .env）。"
            )
        _, _, runtime_model = self._effective()
        kwargs: dict[str, Any] = {
            "model": model or runtime_model,
            "messages": messages,
            "stream": True,
            "max_tokens": 700,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        if settings.deepseek_thinking:
            extra_body = {"thinking": {"type": "enabled"}}
            kwargs["reasoning_effort"] = "low"
        else:
            extra_body = {"thinking": {"type": "disabled"}}
        kwargs["extra_body"] = extra_body

        attempts = 3
        for attempt in range(attempts):
            started = time.perf_counter()
            emitted = False
            try:
                stream = await client.chat.completions.create(**kwargs)
                content_parts: list[str] = []
                reasoning_parts: list[str] = []
                tool_calls: dict[int, dict] = {}
                finish_reason: str | None = None
                usage: dict | None = None

                async for chunk in stream:
                    if getattr(chunk, "usage", None) is not None:
                        usage = chunk.usage.model_dump() if hasattr(chunk.usage, "model_dump") else dict(chunk.usage)
                    if not chunk.choices:
                        continue
                    choice = chunk.choices[0]
                    delta = choice.delta
                    reasoning = getattr(delta, "reasoning_content", None)
                    if reasoning:
                        emitted = True
                        reasoning_parts.append(reasoning)
                        yield {"type": "reasoning", "text": reasoning}
                    if getattr(delta, "content", None):
                        emitted = True
                        content_parts.append(delta.content)
                        yield {"type": "delta", "text": delta.content}
                    tcs = getattr(delta, "tool_calls", None)
                    if tcs:
                        for tc in tcs:
                            idx = tc.index if getattr(tc, "index", None) is not None else 0
                            acc = tool_calls.setdefault(
                                idx, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
                            )
                            if getattr(tc, "id", None):
                                acc["id"] = tc.id
                            fn = getattr(tc, "function", None)
                            if fn is not None:
                                if getattr(fn, "name", None):
                                    acc["function"]["name"] += fn.name
                                if getattr(fn, "arguments", None):
                                    acc["function"]["arguments"] += fn.arguments
                    if choice.finish_reason:
                        finish_reason = choice.finish_reason

                ordered = [tool_calls[i] for i in sorted(tool_calls)]
                yield {
                    "type": "done",
                    "content": "".join(content_parts),
                    "reasoning_content": "".join(reasoning_parts),
                    "tool_calls": ordered,
                    "finish_reason": finish_reason,
                    "usage": usage,
                    "elapsed_ms": round((time.perf_counter() - started) * 1000),
                }
                return
            except asyncio.CancelledError:
                raise
            except Exception:
                # A transient DeepSeek connection error is retried only if nothing was
                # emitted to the user yet; retrying after partial text would duplicate words.
                if emitted or attempt == attempts - 1:
                    raise
                await asyncio.sleep(0.4 * (attempt + 1))


async def quick_check() -> None:
    """Tiny CLI smoke test: python -m backend.app.deepseek"""
    import asyncio

    async def main() -> None:
        client = DeepSeekClient()
        messages = [{"role": "user", "content": "用一句口语化中文打个招呼。"}]
        async for ev in client.stream_round(messages):
            if ev["type"] == "delta":
                print(ev["text"], end="", flush=True)
            elif ev["type"] == "done":
                print(f"\n[done in {ev['elapsed_ms']} ms]")

    asyncio.run(main())


if __name__ == "__main__":
    import asyncio

    asyncio.run(quick_check())
