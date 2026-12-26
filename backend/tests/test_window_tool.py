from __future__ import annotations

from app.session import Session, WINDOW_TOOLS
from app.tasks import TaskManager


async def test_skydive_window_tool_emits_explicit_window_command():
    events = []

    async def send(event):
        events.append(event)

    s = Session(send=send, deepseek=object(), tts=None, tasks=TaskManager(), screen=None)
    assert any(t["function"]["name"] == "skydive_window" for t in WINDOW_TOOLS)
    for action in ("minimize", "hide_to_tray", "restore"):
        result = await s.execute_tool("skydive_window", {"action": action})
        assert result["ok"] is True and result["action"] == action
        assert events[-1] == {"type": "window_command", "action": action}
    bad = await s.execute_tool("skydive_window", {"action": "exit"})
    assert bad["ok"] is False and "minimize" in bad["error"]
    await s.tasks.shutdown()
