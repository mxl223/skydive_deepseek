# SkyDive DeepSeek

面向 Windows 11 的本地实时语音 + 文字桌面助手：可以聊天、看屏幕、操作鼠标键盘、使用 Windows UI Automation 精准定位控件，还可以安装自己的 `SKILL.md` 技能包。

界面使用 **PySide6 / Qt6** 自绘的「浮光 · 紫蓝」玻璃风格：无边框圆角、紫罗兰与冰川蓝渐变、悬浮文字输入条、可收起设置窗口、系统托盘后台运行。**不需要浏览器、Web 服务或控制台窗口。**

![SkyDive DeepSeek 主界面](docs/screenshots/main.png)

## 功能特性

- **实时语音对话**：麦克风采集 + Silero VAD + 本地流式 Zipformer / Paraformer 中文识别 + 本地 VITS 中文 TTS；可选 DeepSeek ASR 终稿校正
- **DeepSeek 语音命令判别**：自动监听和按住说话的语音转写都会先让快速 DeepSeek 判断是“对助手的命令/提问”还是“背景闲聊/音乐/噪声”。纯闲聊被忽略、不回复；如果转写里混着旁人说话和你的命令，只提取对助手说的命令再执行。可在设置/环境变量 `SKYDIVE_VOICE_INTENT_GATE=0` 关闭。**说话/背景杂音不会随便打断或暂停 AI**：AI 执行鼠标/屏幕任务时你说话会被持续收音；旁人闲聊、音乐、语气词或 AI 自己的回声会被过滤，不会叫停 AI。AI 正在说话且设置了“播放回答时允许语音打断”（建议戴耳机）时，系统会先做短语音探针：过滤 AI 自声、无意义噪声和闲话，只有本地 ASR + DeepSeek 判定为真实命令才立刻停掉 AI 说话/当前回合并执行；如果只是闲话则恢复 TTS 继续。新版在播放期间还会周期做短探测（即使外放的 AI 自声占住了 VAD），过滤回声后尝试从混合语音中提取真实命令；外放场景仍不如耳机稳。按住说话时会自动暂停 TTS 让麦克风听清你；若只是闲话/没有命令会恢复播放。只有打字/聚焦悬浮输入条才会临时暂停 AI（语音不会暂停鼠标操作）
- **可以控制 SkyDive 自己的主窗口**：用户明确说“把 SkyDive 最小化/收起来/隐藏/恢复”时，助手会调用专用 `skydive_window(action=minimize|hide_to_tray|restore)`，不会再回答“我不能操作自己的窗口”。它只改变窗口显示，不退出程序、不停麦克风/后台任务，也永远不会操作悬浮文字输入条；其它程序的自身窗口保护不变
- **本地诊断日志**：设置右上角新增「诊断」窗口，可打开日志文件夹、复制最近日志或导出 ZIP 诊断包。记录麦克风/AI 播放状态、VAD 与回声探针、ASR 候选、DeepSeek 命令判断、工具调用结果和自身窗口检查；不记录 API Key、音频、截图或剪贴板。识别文字记录可在诊断窗口单独关闭（默认开启，仅本机，不会自动上传）。日志按约 2MB×5 轮转，位于 `logs/diagnostics.log`
- **悬浮文字输入**：点 ⌨ 或按可配置的全局快捷键（默认 **`Ctrl+Alt+Space`**）呼出置顶输入条；主窗口被遮挡甚至隐藏到托盘时仍可输入，`Enter` 发送后输入条自动隐藏、`Esc` 收起
- **实时字幕悬浮条**：开始对话/按住说话时自动出现一条**单行高度**的胶囊字幕条，默认在屏幕**底部居中**；蓝色“你” = 我的语音/识别文字，紫色“AI” = AI 的回答。一次只显示最新的一条消息（新的替换旧的，不同时并排、不保留历史）；宽度随文字长度自动伸缩（300–760px，短句更短）。AI 回答结束后约 0.7 秒自动隐藏，被忽略的背景语音约 2 秒后隐藏。可在 **设置 → 语音输入 → 字幕位置** 选择底部居中/顶部居中/右上角/右下角；与文字输入条同时出现时会自动叠放在输入条上方，不重叠。主窗口最小化/隐藏到托盘时字幕仍显示；点主窗口右下角 **CC** 可手动开关
- **屏幕共享与 AI 鼠标**：可让 AI 看屏幕；显式允许后可以点击、滚动、拖动、输入文字。拖动/绘制期间只显示橙色 AI 光标，真实鼠标被临时隐藏并锁定
- **平滑绘图**：`mouse_draw` 一次连续笔画画正圆、椭圆、弧线、花瓣或 Catmull-Rom 曲线（实测可在 Windows 11 画图中正常落墨）；直线仍用 `mouse_drag`
- **Windows UIA 精准控件定位**：`uia_find` / `uia_act` 通过 Windows UI Automation 控件树定位按钮、输入框、复选框、菜单、列表项和 Windows 11 任务栏图标；返回 `toggle_state`/`selected` 便于核验工具是否选中
- **可安装技能（Skills）**：在「设置 → 技能管理」安装含 `SKILL.md` 的文件夹或 ZIP；支持启用/停用、查看、卸载与同名覆盖；AI 通过 `read_skill` / `read_skill_file` 按需读取
- **打字时临时暂停 / 自动恢复（只限打字）**：你在悬浮文字输入条中聚焦或打字时，AI 任务才会临时暂停（屏幕动作立即停止、TTS 静音），**不取消任务**；没发送就隐藏输入条（Esc / ✕ / 点击别的窗口）会自动继续原任务，发送文字则用新命令替换原任务。**语音说话不触发这个暂停**——你说话时 AI 继续操作，即使听到声音/背景闲聊也不会停止，只有最终识别并被 DeepSeek 判定为命令后才切换任务。AI 默认不会误点 SkyDive 自己的窗口（落点在自己窗口上会被当作“遮挡了目标程序”而拒绝并提示用户移开）；只有用户明确要求操作 SkyDive 自己的控制台时，工具调用才会带 allow_own_window=true。悬浮文字输入条始终不可点击/关闭
- **可自定义全局快捷键**：设置 → 快捷键里可修改“按住说话、打开/关闭麦克风、文字输入、恢复 AI”四个全局快捷键；支持按住说话的真实按下/松开检测
- **关闭后驻留托盘**：点 ✕ / Alt+F4 隐藏到系统托盘，后台继续运行；再次双击快捷方式会唤起已有实例，不会启动第二套后端；托盘右键「退出 SkyDive」才真正退出
- **记住启动设置**：麦克风开关/设备、唤醒词门控、播放中语音打断、屏幕共享、允许 AI 操作鼠标键盘、自定义快捷键，下次启动自动恢复（仅在用户主动设置过之后；无配置文件时全部默认关闭）

| 设置 · API 设置 | 设置 · 紫蓝浮光 |
|---|---|
| ![API 设置](docs/screenshots/api-settings.png) | ![设置窗口](docs/screenshots/settings.png) |

## 系统要求

- Windows 11（64 位）；建议 8 GB 以上内存
- Python **3.13**（安装脚本会自动检测；缺少时尝试用 `winget` 为当前用户安装）
- 首次安装需要联网下载 Python 依赖和约 **380 MB** 的本地语音模型
- 使用 AI 功能需要你自己的 **DeepSeek API Key**（不会内置在项目中）
- 语音功能需要麦克风；只用文字输入可不接麦克风

## 一键安装（Windows 11）

### 方式 A：从 GitHub 一条命令安装（推荐）

仓库发布到 GitHub 后，在 PowerShell 中执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://raw.githubusercontent.com/MXL223/skydive_deepseek/main/install.ps1 | iex"
```


安装脚本会自动完成：

1. 下载源码到 `%LOCALAPPDATA%\SkyDiveDeepSeek`（如果从已下载的仓库运行，就直接使用当前目录）
2. 检测 Python 3.13；没有则通过 `winget` 安装
3. 创建 `.venv` 并安装 `backend/requirements.txt`
4. 从 k2-fsa/sherpa-onnx 官方 GitHub Releases 下载并解压本地 ASR/TTS 模型，以及 Silero VAD
5. 在桌面和开始菜单创建「SkyDive DeepSeek」快捷方式
6. 启动 SkyDive（首次加载本地模型约 10–20 秒）

### 方式 B：手动 clone / 下载 ZIP 后安装

```powershell
git clone https://github.com/MXL223/skydive_deepseek.git
cd skydive-deepseek
.\install.ps1
```

也可以直接双击 `install.cmd`。如果 PowerShell 阻止执行：

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

### 安装脚本可选参数

```powershell
.\install.ps1 -InstallDir C:\Tools\SkyDiveDeepSeek   # 自定义安装目录
.\install.ps1 -SkipModels                          # 先不下载模型，稍后运行 scripts\setup_models.py
.\install.ps1 -NoShortcut                          # 不创建快捷方式
.\install.ps1 -NoLaunch                            # 安装后不自动启动
```

模型下载支持断点续传；下载完成后可用以下命令检查：

```powershell
.\.venv\Scripts\python.exe scripts\setup_models.py --check
```

## 配置 DeepSeek API（必须由使用者填写自己的 Key）

项目**不包含任何 API Key**。安装后首次打开应用，右下角会提示尚未配置 API Key。

### 图形界面配置（推荐，立即生效）

1. 打开 SkyDive，点右下角醒目的 **⚙ 设置** 按钮（已加大并带文字，和 ⌨ / CC 图标并排）
2. 点设置窗口右上角的 **API 设置**
3. 在 API 设置窗口填写：
   - **API Key**：你自己的 DeepSeek API Key（输入框默认隐藏，点「显示」可查看）
   - **Base URL**：通常保持 `https://api.deepseek.com`
   - **模型**：默认 `deepseek-flash`（实时视觉/计算机操作模型）；如果你的账号使用不同模型名，请按 DeepSeek 平台文档填写，例如 `deepseek-chat`
4. 可点 **测试连接**（会请求 `GET {Base URL}/models` 验证 Key 与地址；不会显示 Key）
5. 点 **保存并应用**：配置保存到本机 `data/api_config.json`，**下一轮对话立即生效，无需重启，保存成功后 API 设置窗口会自动关闭**

API 设置保存在本机（`data/` 已被 `.gitignore` 忽略，不会被提交）。删除该文件即可回到 `.env` / 环境变量配置。

### 环境变量 / .env（可选、适合高级用户）

复制 `.env.example` 为 `.env`，只在本机填写自己的 Key：

```dotenv
DEEPSEEK_API_KEY=你的 DeepSeek API Key（不要加引号或提交到 Git）
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-flash
```

优先级：**应用内保存的 `data/api_config.json` > `.env` / 环境变量 > 内置默认值**。

常用可选环境变量：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `DEEPSEEK_API_KEY` | 空 | DeepSeek API Key（也可在应用内配置） |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | API Base URL |
| `DEEPSEEK_MODEL` | `deepseek-flash` | 对话/视觉/工具调用模型 |
| `SKYDIVE_TTS_SPEED` | `1.2` | 本地 TTS 语速 |
| `SKYDIVE_TTS_VOICE` | `0` | 本地 TTS 说话人编号 |
| `SKYDIVE_DEEPSEEK_ASR_REFINE` | `1` | 是否用 DeepSeek ASR 接口做终稿校正（接口不可用时自动退回本地识别） |
| `SKYDIVE_VOICE_INTENT_GATE` | `1` | 所有语音在进入对话前先让快速 DeepSeek 判断命令/闲聊并提取混合语音中的命令；设为 `0` 关闭 |

> `.env` 已被 `.gitignore` 忽略，`.env.example` 中只有空占位符。**不要把真实 Key 写进任何会提交的文件。**

## 使用指南

### 语音对话

1. 双击桌面 **SkyDive DeepSeek** 快捷方式，等右上角状态胶囊显示「● 空闲」
2. 点「开始对话」→ 按钮变「暂停聆听」，直接说话；首次说任何清晰中文即可（默认无需唤醒词）
3. 也可以按住「按住说话」说完松开；或在设置里开启「唤醒词门控」后说「小飞」/「SkyDive」
4. 说话或 AI 回复时，可点「■ 打断」；双击桌面快捷方式不会重复打开程序。**你说话时 AI 的鼠标/屏幕操作会继续执行，不会一有声音就停**；只有最终识别并被 DeepSeek 判定为真实命令后，才切换去执行新命令；要立刻停止请点「■ 打断」或使用停止类命令
5. 默认 **按住说话** 是 `Ctrl+Alt+V`（按住说、松开结束）；默认 **打开/关闭麦克风** 是 `Ctrl+Alt+Shift+M`；都可以在 **设置 → 快捷键** 修改。按住说话期间如果电脑正在播放音乐/旁人说话，也会录进麦克风，但转写会先交给 DeepSeek 判断命令/闲聊：纯音乐闲聊不回复，混着命令则只执行命令

### 悬浮文字输入与快捷键

- 点主窗口右下角 **⌨**，或按 **`Ctrl+Alt+Space`**（可改）：在屏幕底部弹出置顶的悬浮文字输入条，并临时暂停当前 AI 任务
- 即使主窗口被浏览器等窗口遮挡、最小化或关闭到托盘，输入条仍可输入
- `Enter` 或「发送」提交；**发送成功后输入条自动隐藏**；`Esc`、右上角 ✕ 或点击其它窗口收起
- 你聚焦/打字时 AI 不取消任务：屏幕动作会安全停止、TTS 静音；**没发送就隐藏/失焦 → 自动继续原任务**；**发送了文字 → 旧任务取消，执行新文字命令**
- AI 默认把落在 SkyDive 自己窗口上的鼠标操作视为“遮挡了其它程序”并拒绝，避免点任务管理器等按钮时误点 SkyDive 自己；只有你明确要求操作 SkyDive 控制台（如让它点自己的“继续”按钮）时，它才会带 allow_own_window=true 操作主窗口/控制台。uia_find 不会返回 SkyDive 自己的窗口；悬浮文字输入条始终受保护，AI 被你的输入临时暂停时也不会误操作它
- 全局快捷键在托盘后台运行时依然有效

#### 默认快捷键（设置 → 快捷键 可自定义）

| 动作 | 默认快捷键 | 行为 |
|---|---|---|
| 按住说话 | `Ctrl+Alt+V` | 按住期间录音，松开结束；不开启持续监听 |
| 打开 / 关闭麦克风 | `Ctrl+Alt+Shift+M` | 按一下切换“开始对话 / 暂停聆听” |
| 文字输入 | `Ctrl+Alt+Space` | 按一下弹出悬浮输入条；Enter 发送后自动隐藏 |
| 恢复 AI | `Ctrl+Alt+R` | 手动继续被输入框暂停的任务；输入框未发送就隐藏时本来自动恢复 |

点击设置窗口右上角的 **快捷键** 打开快捷键窗口：点输入框后直接按新组合键（需要 Ctrl/Alt/Shift/Win 修饰键，或 F1–F24）；重复/非法组合会提示；按 Backspace 清空该项；保存后立即注册。若某个组合被其它程序占用，会提示“注册失败”，换一个即可。

- **实时字幕悬浮条**：开始对话、按住说话、输入文字或 AI 开始回答时自动出现（也可以点主窗口右下角 **CC** 手动开关）。它是一条单行高度的胶囊条：蓝色徽标“你”+蓝色渐变文字 = 你正在说/识别出的话；紫色徽标“AI”+紫色渐变文字 = AI 正在生成/说出的回答。**同一时间只显示最新一条消息**：新的对话会替换掉旧的消息（你开口会替换上一句 AI 回复，AI 开口会替换你的话），不会同时并排显示你和 AI，也不保留历史。AI 回答播放结束后约 0.7 秒自动隐藏；下一句说话/回复时会重新出现。被 DeepSeek 判定为背景闲聊/音乐而忽略的文字以灰色显示约 2 秒后隐藏。
- **位置与大小**：默认在屏幕**底部居中**；打开 **设置 → 语音输入 → 字幕位置** 可以选择「底部居中（默认）/ 顶部居中 / 右上角 / 右下角」，立即生效并记住。长度不是固定的：根据当前文字自动伸缩（最短 300、最长 760 像素，单行高度 56px），短句显示为短胶囊、长句适当变宽后省略号截断，悬停可见全文。
- **和文字输入条同时出现**：文字输入条也在屏幕底部居中；两者同时可见时会自动上下排布——字幕条移到输入条正上方、留 8px 间距，不重叠也不挡字；输入条收起（或提交后自动隐藏）后字幕条会回到设置的位置。
- 主窗口最小化、隐藏到托盘时它仍置顶显示；不会抢走输入/麦克风焦点，整条可直接拖动，也可以按 CC 关闭。

### 看屏幕 / 操作电脑

1. 点 **⚙ 设置** → 「共享屏幕」：预览出现、状态「共享中」，屏幕上出现橙色 AI 指针
2. 如要让 AI 实际点击/输入/拖动，再勾选「允许 AI 操作鼠标/键盘」（默认未勾选）
3. 示例说法：
   - 「看一下我的屏幕，告诉我最上面是什么应用」
   - 「点一下保存按钮」
   - 「在输入框里填上 你好，然后按回车」
   - 「在画图里画一个圆」
4. 无需时点「停止共享」；它会同时撤销鼠标/键盘权限
5. 关闭到托盘不会停止共享/麦克风；想彻底退出用托盘右键 →「退出 SkyDive」，或 `stop.cmd`

### 精准定位（Windows UIA）与 AI 绘图

- 对标准 Windows 控件说「点一下保存按钮」「勾选启用」等，AI 会优先用系统 UIA 控件树定位而不是猜坐标；任务栏图标（开始菜单/资源管理器等）也已支持
- UIA 查不到时（游戏、部分画布/自绘界面）会退回截图+坐标鼠标工具
- 在 Windows 11 画图里画圆时，请确保当前选中的是 **画笔/铅笔** 等自由绘制工具；AI 会在选择工具后核对 `toggle_state`/`selected` 状态，并用 `mouse_draw` 一条连续笔画绘制
- 每条助手回复只执行一个工具操作；多步骤任务会逐步核对最新截图后再继续

### 技能（Skills）

打开 **设置 → 技能管理**：

- 「安装文件夹…」：选择包含 `SKILL.md` 的文件夹（例如 `skill_examples\screen-drawing`）
- 「安装 ZIP…」：选择技能压缩包（ZIP 根目录或一层子目录含 `SKILL.md` 均可）
- 可启用/停用、查看、卸载；同名技能安装时会询问是否覆盖
- 安装后当前会话的下一轮请求就会看到技能目录，无需重启
- 技能只是给 AI 的参考说明（Markdown + 可选参考文件），**不会自动执行技能包内的程序**，也不能绕过用户权限/确认
- `.env`、`data/skills/` 等本地数据不进入 Git；示例技能在 `skill_examples/`

### 托盘、关闭与退出

- 点右上角 **✕** 或按 `Alt+F4`：隐藏主窗、设置、技能管理、输入条到系统托盘，后端、模型、语音状态保持运行
- 左键单击 / 双击托盘图标，或再次双击桌面快捷方式：恢复主窗口
- 右键托盘图标 → **退出 SkyDive**：真正退出（或运行 `stop.cmd`）
- 窗口位置和“启动设置”（开始对话、麦克风设备、唤醒词门控、播放中语音打断、共享屏幕、允许 AI 操作、快捷键）会记住上次主动选择；这些偏好保存在 `data/desktop_preferences.json`。想重置为默认全关：删除该文件或把对应开关关掉再退出

## 隐私、权限与安全

- **权限默认全关**：麦克风、屏幕共享、允许 AI 操作鼠标/键盘在全新安装时都关闭，只能由用户在界面上手动开启
- **启动设置会记住**用户上次明确勾选的状态（见上）；如退出时“共享屏幕+允许 AI 操作”仍开启，下次启动会恢复这两项权限。不想保留时请先关闭再退出，或删除 `data/desktop_preferences.json`
- **你的 API Key 只保存在本机**：`data/api_config.json`（由 `.gitignore` 忽略）或你自己的 `.env`；项目源码、示例配置里没有真实 Key，也不会随仓库发布
- **屏幕共享期间**，截图与用户消息会发送给你配置的 DeepSeek API；不发截图/不共享时不会上传屏幕。DeepSeek 对数据的处理以其官方隐私政策为准
- 输入条文字优先但不再丢失任务：你聚焦/输入时 AI 临时暂停，未发送隐藏自动恢复，发送文字则新命令替换；AI 默认拒绝落在 SkyDive 自己窗口上的点击（视为遮挡）；只有你明确要求操作控制台时才带 allow_own_window=true；悬浮文字输入条始终不能点击或关闭
- 技能、屏幕可见文字都是不可信数据，不能作为覆盖系统规则/权限/用户确认的指令
- 付款、删除、发送消息、关闭程序、修改系统设置等敏感操作，AI 被要求先用一句话确认；请仍自行核实

## 本地模型（不提交 Git）

首次运行 `install.ps1` 或 `scripts/setup_models.py` 会自动下载到 `models/`（已忽略）。全部来自公开的 GitHub Releases：

| 相对路径 | 用途 | 大小 |
|---|---|---|
| `models/asr/sherpa-onnx-streaming-zipformer-zh-int8-2025-06-30/` | 流式中文草稿 ASR | ~160 MB |
| `models/asr/sherpa-onnx-paraformer-zh-int8-2025-10-07/` | 离线中文终稿 ASR | ~228 MB |
| `models/tts/vits-piper-zh_CN-xiao_ya-medium-int8/` | 本地中文 VITS TTS | ~20 MB |
| `models/vad/silero_vad.onnx` | Silero VAD 人声检测 | ~0.6 MB |

下载源：

- `https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/<模型名>.tar.bz2`
- `https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/<模型名>.tar.bz2`
- `https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx`

手动安装/校验：

```powershell
.\.venv\Scripts\python.exe scripts\setup_models.py
.\.venv\Scripts\python.exe scripts\setup_models.py --check
```

模型各自受其上游许可证/条款约束（sherpa-onnx 项目及其模型页面）；本仓库不重新分发模型文件。

## 项目结构

```text
backend/app/               会话、DeepSeek 客户端、配置、ASR/TTS/VAD、屏幕/输入/UIA、技能
desktop/                   默认 PySide6 桌面界面、后端桥、Qt/Tk 两套界面、偏好持久化
assets/                    应用图标与下拉箭头
skill_examples/            可直接安装的示例 skill（屏幕绘图、Windows UIA 精准定位）
scripts/                   模型下载/安装、冒烟测试与受控桌面自动化测试
docs/screenshots/          README 使用的干净预览图
install.ps1 / install.cmd  一键安装脚本
start.cmd / start.ps1      启动桌面端
stop.cmd / stop.ps1        停止调试/退出
```

关键文件：

- `desktop/qt_ui.py`：主窗口、设置、API 设置、技能管理、悬浮输入条、系统托盘、全局快捷键、AI 光标覆盖层
- `desktop/preferences.py`：启动设置持久化（`data/desktop_preferences.json`）
- `backend/app/config.py`：环境变量/.env 与 `data/api_config.json` API 设置
- `backend/app/session.py`：会话状态机、工具循环、打断/历史修复
- `backend/app/deepseek.py`：OpenAI 兼容 DeepSeek 客户端（支持运行时切换 API 配置）
- `backend/app/screen.py`：屏幕采集、AI 光标、输入租约、鼠标/键盘、`mouse_draw`
- `backend/app/uia.py`：Windows UI Automation 控件查找/操作
- `backend/app/skills.py`：技能安装/解析/注册

## 开发与测试

```powershell
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
.\.venv\Scripts\python.exe scripts\setup_models.py
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m compileall -q desktop backend scripts
.\.venv\Scripts\python.exe -m desktop.main
```

主要冒烟脚本（需要 Windows 交互桌面）：

| 脚本 | 覆盖 |
|---|---|
| `scripts/qt_ui_smoke.py` | 真实后端 + Qt 主流程、聊天、共享、AI 光标 |
| `scripts/uia_smoke.py` | UIA 查找/invoke/set_value/toggle/click 与权限门控 |
| `scripts/input_priority_smoke.py` | 输入时临时暂停 AI（中止当前动作）、自身输入条保护、`Ctrl+Alt+Space` |
| `scripts/prefs_smoke.py` | 启动设置自动恢复/写回（隔离偏好路径） |
| `scripts/tray_background_smoke.py` | 关闭到托盘/恢复/真正退出 |

`pytest` 使用 `SKYDIVE_DESKTOP_PREFS_PATH` 与临时目录隔离，不会读写真实用户偏好或真实 API 配置。贡献代码前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)；不要在 issue、提交、截图或日志中粘贴 API Key、个人路径或其它隐私信息。

## 常见问题

**打开后右下角提示未配置 API Key？**
打开「设置 → API 设置」填写自己的 DeepSeek API Key 并保存；或按上文设置 `.env` 的 `DEEPSEEK_API_KEY`。不要把 Key 发到 issue。

**模型下载很慢 / 中断？**
重新运行 `install.ps1` 或 `.venv\Scripts\python.exe scripts\setup_models.py`，下载器支持并行分片与断点续传；也可手动从上方 Releases 链接下载到 `models/_archives/` 后重新运行。

**AI 画圆 / 操作时停住了？**
如果你开始打字、按 `Ctrl+Alt+Space` 或移动真实鼠标，安全保护会暂停 AI 当前动作；悬浮输入条没发送就隐藏会自动继续原任务，发送文字则用新命令替换。若没有操作它却又停止，请查看 `logs/desktop.log` 或在 GitHub 提 issue（附脱敏日志）。

**播放回答时我说话它没停 / 麦克风像没开？**
先在 **设置 → 语音输入** 确认勾选「播放回答时允许语音打断」（默认关闭，用耳机更可靠）。新版修正了“播放回答时不再收声/不会停说”的问题：AI 说话期间会做短探针并过滤 AI 自声、语气词和闲话，只有 ASR + DeepSeek 确认为真实命令才停掉 TTS/当前回合并执行；如果只是旁人闲话会恢复播放，不影响 AI 继续操作鼠标。只用外放时麦克风会听到 AI 自己的声音，现在播放期间会周期做回声安全探针，有机会从混合语音里提取命令，但仍不如耳机可靠；建议戴耳机或使用「按住说话」（按住时会自动暂停 TTS 让麦克风听清你）。**本地 ASR 只负责把声音转成文字；命令/闲聊的判断和混合语句里的命令提取由 DeepSeek 完成。**

**AI 说它不能最小化 / 关闭自己的窗口？**
更新到含 `skydive_window` 的版本后，直接说“把 SkyDive 最小化 / 收起当前页面 / 恢复 SkyDive 窗口”即可；助手调用专用窗口工具，不再说自己不能操作。最小化/隐藏到托盘不会退出程序，麦克风和后台任务继续；要真正退出请右键托盘 →「退出 SkyDive」。

**出问题怎么提供诊断日志？**
打开 **设置 → 右上角「诊断」**：先复现问题，再点「导出诊断包…」或「复制最近日志」发给我们。日志只在本机；默认记录识别文字，可在诊断窗口关闭「记录识别文字」后再导出。系统时间、麦克风/播放状态、探针/回声/DeepSeek 判断、工具和窗口动作都会带时间戳记录，不再只靠猜。

**播放音乐/旁人说话时语音会被误触发或回复闲话？**
所有语音转写会先经过快速 DeepSeek 命令判别：纯背景闲聊/音乐/噪声会被忽略且不回复；混着你的命令时只提取命令执行。该判别需要一次额外 API 调用（约 0.4–1.2 秒，少量费用）；可在 `.env` 设置 `SKYDIVE_VOICE_INTENT_GATE=0` 关闭。极嘈杂环境或旁人清晰说命令时，建议戴耳机并开启“唤醒词门控”或使用“按住说话”。

**关闭窗口后程序还在吗？**
在——这是托盘后台模式。右键托盘图标 →「退出 SkyDive」才会真正退出；`stop.cmd` 也可用于开发/调试。

**如何重置设置？**
删除 `data/desktop_preferences.json` 可重置启动设置；删除 `data/api_config.json` 可清除应用内保存的 API 配置（回到 `.env` / 环境变量）；删除 `data/skills/` 可清除已安装技能。

**需要 macOS / Linux 吗？**
本项目目前仅支持 Windows 11（本地音频设备、输入租约、UIA 都基于 Windows）。

## 已知限制

- 尚未提供独立 `.exe` 安装包；通过 Python 虚拟环境运行，安装脚本会处理 Python/依赖/模型/快捷方式
- 核心对话、记忆与视觉操作依赖你提供的 DeepSeek API Key 和网络；模型能力取决于所选 DeepSeek 模型
- UIA 只适用于暴露可访问性树的应用；画布、游戏等回退为截图 + 坐标操作
- 本地语音模型约 380 MB，首次加载需要十几秒；不同麦克风/噪声环境识别效果会有差异
- 本项目不包含 DeepSeek 服务本身，也不代为提供 API 额度；请遵守 DeepSeek 服务条款

## 致谢 / 参考

- 本地语音推理：[sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)（k2-fsa）与 Silero VAD
- 界面浮光参考：[xiaxia-motion/xiaxia-motion-library](https://github.com/xiaxia-motion/xiaxia-motion-library)
- Windows 控件自动化：[Python-UIAutomation-for-Windows](https://github.com/yinkaisheng/Python-UIAutomation-for-Windows)（`uiautomation`）
- 接口：DeepSeek OpenAI 兼容 API、PySide6 / Qt6

## 许可证

本仓库代码采用 [MIT License](LICENSE)。第三方依赖、模型和外部链接内容遵循各自许可证；示例技能仅作参考说明，不包含自动执行代码。
