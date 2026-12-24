# SkyDive 技能示例

技能是一个包含 `SKILL.md` 的文件夹（可附带 `reference/` 等参考文件），也可以打包成 ZIP 安装。

`SKILL.md` 开头用简单的 front matter 声明名称和描述：

```markdown
---
name: 屏幕绘图助手
description: 用户明确要求画图时使用的绘图步骤
---

# 正文：给 AI 的操作说明
……
```

在本目录里的 `screen-drawing` 是一个可直接试用的示例：

1. 打开 SkyDive → 设置 → 技能管理；
2. 点“安装文件夹…”，选择 `skill_examples\screen-drawing` 文件夹；
3. 下一轮对话即可生效。例如开启屏幕共享和“允许 AI 操作鼠标/键盘”后说：“帮我画一个方框和一个箭头。”

也可以把技能文件夹压缩成 ZIP 后点“安装 ZIP…”。安装后的技能保存在 `data\skills\`，可在技能管理里启用、停用、查看或卸载。技能只是给模型的参考说明，不会自动运行其中附带程序。
