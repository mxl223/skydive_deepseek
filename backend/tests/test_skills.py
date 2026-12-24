from __future__ import annotations

import asyncio
import json
import zipfile

import pytest

import app.skills as skills
from app.session import Session


@pytest.fixture()
def isolated_skills(tmp_path, monkeypatch):
    monkeypatch.setattr(skills, "SKILLS_DIR", tmp_path / "skills")
    monkeypatch.setattr(skills, "STATE_FILE", tmp_path / "skills_state.json")
    return tmp_path


def _make_skill(folder, name="画图助手", description="把画图需求拆成平滑拖动步骤"):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n\n# 使用步骤\n\n1. 先读取屏幕。\n2. 调用 mouse_drag 画线。\n",
        encoding="utf-8",
    )
    (folder / "reference").mkdir(exist_ok=True)
    (folder / "reference" / "notes.txt").write_text("参考说明", encoding="utf-8")
    return folder


def test_parse_skill_md_front_matter_and_fallback():
    parsed = skills.parse_skill_md("---\nname: 测试技能\ndescription: 一段描述\n---\n# 标题\n正文", "fallback")
    assert parsed["name"] == "测试技能"
    assert parsed["description"] == "一段描述"
    assert "# 标题" in parsed["body"]
    fallback = skills.parse_skill_md("# 只有标题\n\n这是描述。\n", "目录名")
    assert fallback["name"] == "只有标题"
    assert fallback["description"] == "这是描述。"


def test_install_folder_list_enable_read_and_remove(isolated_skills):
    src = _make_skill(isolated_skills / "source")
    result = skills.install_from_folder(src)
    assert result["name"] == "画图助手"
    assert result["files"] == ["reference/notes.txt"]
    listed = skills.list_skills()
    assert len(listed) == 1 and listed[0]["name"] == "画图助手"
    assert skills.CATALOG_PREFIX in skills.skills_catalog_message()
    assert "画图助手" in skills.skills_catalog_message()
    # read full instructions + read supporting file; block path traversal
    info = skills.get_skill_instructions("画图助手")
    assert info["ok"] and "mouse_drag" in info["content"] and "reference/notes.txt" in info["files"]
    note = skills.read_skill_file("画图助手", "reference/notes.txt")
    assert note["ok"] and note["content"] == "参考说明"
    assert skills.read_skill_file("画图助手", "../outside.txt")["ok"] is False
    # disable hides it from the assistant and blocks read_skill
    assert skills.set_skill_enabled(result["id"], False) is True
    assert skills.list_skills() == []
    assert len(skills.list_skills(include_disabled=True)) == 1
    assert skills.skills_catalog_message() == ""
    assert skills.get_skill_instructions("画图助手")["ok"] is False
    # duplicate requires overwrite
    with pytest.raises(skills.SkillExistsError):
        skills.install_from_folder(src)
    again = skills.install_from_folder(src, overwrite=True)
    assert again["id"] == result["id"] and again["replaced"] is True
    assert skills.set_skill_enabled(result["id"], True) is True
    assert skills.get_skill_instructions("画图助手")["ok"] is True
    assert skills.remove_skill(result["id"]) is True
    assert skills.list_skills() == []
    assert skills.remove_skill("不存在") is False
    # choosing the parent folder of a single extracted skill also works
    parent_install = skills.install_from_folder(isolated_skills)
    assert parent_install["name"] == "画图助手"
    assert skills.remove_skill(parent_install["id"]) is True


def test_install_zip_and_unsafe_zip_rejected(isolated_skills):
    src = _make_skill(isolated_skills / "zip_src" / "wrapped", name="写作助手", description="起草与润色文档")
    archive = isolated_skills / "writer.zip"
    with zipfile.ZipFile(archive, "w") as z:
        for p in src.rglob("*"):
            if p.is_file():
                z.write(p, "wrapped/" + p.relative_to(src).as_posix())
    result = skills.install_from_zip(archive)
    assert result["name"] == "写作助手"
    assert skills.get_skill_instructions("写作助手")["ok"] is True

    bad = isolated_skills / "bad.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("../evil.txt", "no")
        z.writestr("SKILL.md", "---\nname: bad\n---\n")
    with pytest.raises(skills.SkillError):
        skills.install_from_zip(bad)
    no_md = isolated_skills / "nomd.zip"
    with zipfile.ZipFile(no_md, "w") as z:
        z.writestr("readme.txt", "nothing")
    with pytest.raises(skills.SkillError):
        skills.install_from_zip(no_md)


class _CaptureDeepSeek:
    def __init__(self):
        self.messages = None
        self.tools = None

    async def stream_round(self, messages, tools=None, **kwargs):
        self.messages = [dict(m) for m in messages]
        self.tools = tools or []
        await asyncio.sleep(0)
        yield {"type": "done", "content": "好的。", "reasoning_content": "", "tool_calls": [], "usage": None}


@pytest.mark.asyncio
async def test_session_exposes_enabled_skill_catalog_and_tools(isolated_skills):
    _make_skill(isolated_skills / "source", name="屏幕绘图", description="按步骤画图")
    skills.install_from_folder(isolated_skills / "source")
    events = []

    async def send(ev):
        events.append(ev)

    ds = _CaptureDeepSeek()
    s = Session(send=send, deepseek=ds, tts=None, tasks=None, screen=None)
    result = await s.execute_tool("read_skill", {"name": "屏幕绘图"})
    assert result["ok"] and "mouse_drag" in result["content"]
    await s.on_user_utterance("帮我画图")
    for _ in range(200):
        if s._turn is None or s._turn.done():
            break
        await asyncio.sleep(0.005)
    assert ds.messages is not None
    assert any(m.get("role") == "system" and str(m.get("content", "")).startswith(skills.CATALOG_PREFIX) for m in ds.messages)
    assert "屏幕绘图" in "\n".join(str(m.get("content", "")) for m in ds.messages)
    names = {t.get("function", {}).get("name") for t in ds.tools}
    assert {"read_skill", "read_skill_file"} <= names
    # disabling removes the catalog from the next request
    skills.set_skill_enabled(skills.list_skills()[0]["id"], False)
    ds.messages = None
    await s.on_user_utterance("再来一次")
    for _ in range(200):
        if s._turn is None or s._turn.done():
            break
        await asyncio.sleep(0.005)
    assert ds.messages is not None
    assert not any(str(m.get("content", "")).startswith(skills.CATALOG_PREFIX) for m in ds.messages)
    await s.close()
