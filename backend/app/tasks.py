from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Awaitable, Callable

EventSink = Callable[[dict], Awaitable[None]]


@dataclass
class TaskInfo:
    id: str
    label: str
    total_seconds: float
    status: str = "running"  # running | completed | cancelled | failed
    progress: float = 0.0
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    error: str | None = None

    def to_dict(self) -> dict:
        data = asdict(self)
        data["progress_percent"] = round(self.progress * 100)
        data["finalized"] = self.status != "running"
        return data


class TaskManager:
    """Background work that keeps running while the voice dialog continues."""

    def __init__(self, on_event: EventSink | None = None) -> None:
        self._on_event = on_event
        self._tasks: dict[str, TaskInfo] = {}
        self._jobs: dict[str, asyncio.Task] = {}

    def set_event_sink(self, on_event: EventSink) -> None:
        self._on_event = on_event

    def list_tasks(self) -> list[dict]:
        return [info.to_dict() for info in self._tasks.values()]

    def get(self, task_id: str) -> dict | None:
        info = self._tasks.get(task_id)
        return info.to_dict() if info else None

    async def _emit(self, info: TaskInfo) -> None:
        if self._on_event is not None:
            await self._on_event({"type": "task_update", "task": info.to_dict()})

    async def start_demo_task(self, label: str = "演示任务", duration_seconds: int = 15) -> dict:
        duration = max(3, min(int(duration_seconds), 120))
        task_id = "t" + uuid.uuid4().hex[:6]
        info = TaskInfo(id=task_id, label=(label or "演示任务")[:60], total_seconds=float(duration))
        self._tasks[task_id] = info
        self._jobs[task_id] = asyncio.create_task(self._run_demo(info), name=f"demo-task-{task_id}")
        await self._emit(info)
        return {
            "ok": True,
            "task_id": task_id,
            "label": info.label,
            "duration_seconds": duration,
            "message": f"后台演示任务 {task_id} 已启动，大约 {duration} 秒完成。任务会继续在后台运行，可以随时向用户汇报真实进度。",
        }

    async def _run_demo(self, info: TaskInfo) -> None:
        started = time.monotonic()
        tick = 0.5
        try:
            while True:
                await asyncio.sleep(tick)
                elapsed = time.monotonic() - started
                info.progress = min(1.0, elapsed / info.total_seconds)
                info.updated_at = time.time()
                if info.progress >= 1.0:
                    info.status = "completed"
                    info.progress = 1.0
                    await self._emit(info)
                    return
                await self._emit(info)
        except asyncio.CancelledError:
            info.status = "cancelled"
            info.updated_at = time.time()
            await self._emit(info)
            raise
        except Exception as exc:  # keep the manager alive
            info.status = "failed"
            info.error = str(exc)
            info.updated_at = time.time()
            await self._emit(info)

    async def cancel(self, task_id: str = "") -> dict:
        target_ids = [task_id] if task_id else [i.id for i in self._tasks.values() if i.status == "running"]
        cancelled = []
        for tid in target_ids:
            info = self._tasks.get(tid)
            job = self._jobs.get(tid)
            if not info or not job or job.done():
                continue
            info.status = "cancelled"
            info.updated_at = time.time()
            job.cancel()
            cancelled.append(tid)
        if not cancelled:
            return {"ok": False, "message": "没有找到正在运行的后台任务。"}
        await asyncio.sleep(0)
        return {"ok": True, "cancelled": cancelled, "message": f"已取消后台任务 {', '.join(cancelled)}。"}

    async def shutdown(self) -> None:
        for job in list(self._jobs.values()):
            if not job.done():
                job.cancel()
        await asyncio.gather(*self._jobs.values(), return_exceptions=True)


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "start_demo_task",
            "description": "启动一个在后台运行的演示任务（模拟耗时工作）。它立即返回任务编号，任务在后台继续执行并广播真实进度。用户说“演示一下边说边做”“启动一个 N 秒的任务”等时调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "label": {"type": "string", "description": "任务名称，例如“整理文件”"},
                    "duration_seconds": {"type": "integer", "description": "任务持续秒数，3 到 120", "minimum": 3, "maximum": 120},
                },
                "required": ["label", "duration_seconds"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_background_task",
            "description": "取消一个或全部正在运行的后台演示任务。task_id 留空表示取消全部。",
            "parameters": {
                "type": "object",
                "properties": {"task_id": {"type": "string", "description": "要取消的任务编号，可留空"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_background_tasks",
            "description": "查看所有后台任务及其真实进度。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]
