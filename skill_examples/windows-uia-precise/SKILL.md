---
name: Windows 精准控件定位
description: 优先用 Windows UI Automation 控件树定位并操作按钮、输入框、复选框、菜单和列表等标准控件，跳过截图猜坐标；比 OCR/视觉定位更快更准。
---

# Windows 精准控件定位（UIA）

Windows 的 UI Automation（UIA）是系统级控件树，Win32、WinForms、WPF、WinUI、Qt、Chromium/Electron 等应用通常都会暴露按钮、输入框、菜单项和它们的位置。操作标准控件时先用它，找不到时再退回截图 + 鼠标。

## 标准流程

1. 确认用户已开启屏幕共享；需要实际点击/修改控件时，还需要允许 AI 操作鼠标/键盘。`uia_find` 只读，只需共享屏幕。
2. 调用 `uia_find` 定位控件，参数按已知信息组合：
   - 知道窗口：`window="画图"`、`window="记事本"`（窗口标题/类名/句柄的一部分）
   - 知道文字：`query="保存"`（匹配控件名称/文本/AutomationId/类名）
   - 知道类型：`control_type="Button"`、`"Edit"`、`"CheckBox"`、`"ListItem"`、`"MenuItem"`、`"TabItem"`
   - 知道稳定 ID：`automation_id="..."`（精确匹配）
   - 什么都不知道：省略 `query`，列出交互控件（默认最多 20 个，可以加 `window` 缩小范围）
3. 读结果里的 `name`、`type`、`window`、`automation_id`、`patterns`、`value`、`center`。如果有多个同名控件，用 `window`、`control_type`、`automation_id` 缩小，或者先看截图确认哪个是目标；不要随便选第一个。
4. 用 `uia_act(ref=..., action=...)` 操作：
   - 按钮：`action="invoke"`（走系统 Invoke 模式，通常不移动真实鼠标，最快）
   - 输入框：`action="set_value", value="要写入的文字"`（比点击后打字更直接）
   - 复选框：`action="toggle"`
   - 单选项 / 列表项 / 标签：`action="select"`
   - 下拉框 / 菜单：`action="expand"` 后重新查找菜单项，再 `select`
   - 没有可用的 UIA 模式，或需要按在控件某一部分时：`action="click"`（点击控件中心，走现有鼠标安全租约）
   - 不确定时：`action="auto"` 会按 invoke → toggle → select → expand 自动选择
5. 操作后重新 `uia_find`（读回值或状态）或 `get_screen`/截图核对。`ref` 大约 2 分钟过期，界面变化（弹窗、切页、重绘）后要重新查找。
6. 找不到或没有匹配时：放宽过滤条件再试，或明确指定 `window`。如果目标在画布、游戏、自绘控件里（没有暴露 UIA 控件），再退回截图 + `mouse_click` / `mouse_drag` / `keyboard_*`，不要凭空猜坐标。

## Windows 11 任务栏（重要）

- `uia_find` 已支持任务栏：传 `window="任务栏"`，或用 `query="文件资源管理器"`、`query="DeepSeek Harness"`、`query="时钟"` 等直接搜。返回的 `center` 是任务栏图标中心（例如主屏 1920×1080、任务栏高 60 时 y≈1050），不要再从截图里估算任务栏坐标。
- 任务栏的“开始 / 固定应用 / 运行中应用 / 托盘图标”通常只暴露 `legacy`、`scroll_item` 等模式（开始按钮可能还有 `toggle`），**没有可靠的 invoke**。`uia_act(action="invoke")` 会明确返回失败并提示改用 click；不要重复试 invoke，也不要用 auto 硬套。
- 对任务栏图标直接调用 `uia_act(ref=..., action="click")`：它会用 UIA 返回的准确中心执行真实点击，并走现有鼠标安全租约（真实光标短暂移动后恢复）。点击后用新截图或 `uia_find` 核对窗口是否打开/置前。
- 应用名称可能带 `- 2 个运行窗口`、`已固定` 等后缀，用 `query` 里的子串即可匹配；如果同时出现同名的普通窗口和任务栏按钮，加 `window="任务栏"` 或 `control_type="Button"` 缩小。

## 注意

- UIA 操作同样受用户权限门控：屏幕共享关闭时 `uia_find` 会拒绝；未勾选“允许 AI 操作鼠标/键盘”时 `uia_act` 会拒绝。不要试图绕过。
- 付款、删除、发送消息、关闭程序、修改系统设置等敏感操作，仍然先用一句话征求用户确认。
- `ref` 只能用于同一轮会话里 `uia_find` 返回的控件；不要编造 ref。
- 浏览器页面可以尝试启用浏览器的无障碍/屏幕阅读支持后再查；如果控件树太大，优先用 `window` + `control_type` + `query` 缩小范围。
- 工具的 `ok=true` 只表示系统接受了调用；是否真的生效要用 `uia_find` 或新截图确认。
- **一次只调用一个工具**：同一条助手回复里的多个工具调用，系统只执行第一个，其余会返回 `deferred=true` 未执行。选择控件/工具后先看结果和最新截图，确认上一个动作生效再调用下一个；不要批量发“选择工具 + 直接操作”。
- **左右箭头/按钮不要靠名字猜**：屏幕上 x 向右增大，同一排两个同名箭头或微调按钮中，`center[0]` 小的是左、大的是右。先用 `uia_find` 的 `center`/`rect` 或截图核对，仍不确定就问用户。
- **核对工具是否真的选中**：`uia_find` 和 `uia_act` 会返回 `toggle_state`（on/off/indeterminate）和 `selected`（true/false）。选择画图工具（铅笔/画笔/形状等）或开关后，要重新 `uia_find` 或看 `uia_act` 的 `state`：确认目标工具 `toggle_state=on` / `selected=true`，再执行下一步；如果仍是 off/false，说明没选对，先纠正，不要直接开画或继续操作。
