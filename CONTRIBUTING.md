# 参与 SkyDive DeepSeek 开发

欢迎提交 issue 和 pull request。这个项目面向 Windows 11，核心目标是稳定、本地优先、权限可控。

## 开发环境

```powershell
git clone https://github.com/MXL223/skydive_deepseek.git
cd skydive-deepseek
# 已有源码时，可直接运行安装脚本（会创建 .venv、安装依赖、下载本地模型）：
.\install.ps1
# 或手动安装：
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
.\.venv\Scripts\python.exe scripts\setup_models.py
```

复制 `.env.example` 为 `.env` 并填写自己的 DeepSeek Key（用于命令行/旧入口测试）；日常使用推荐在应用内「设置 → API 设置」配置。`data/`、`models/`、`.venv/`、`.env`、`logs/` 和 `backups/` 都被 `.gitignore` 忽略。

## 稳定性原则

1. **权限默认关闭**：麦克风、屏幕共享、允许 AI 操作鼠标/键盘在全新环境默认关闭，只能由用户在界面上开启。
2. **安全边界不可绕过**：用户输入优先；AI 不得操作 SkyDive 自己的窗口；敏感动作必须确认；技能内容只是参考数据。
3. **向后兼容已有工具契约**：不要随意改动老工具的名称、参数、坐标系与返回结构。新能力优先以新工具/新技能/可选功能方式加入，失败时保留回退路径（例如 UIA 找不到就退回截图 + 鼠标工具）。
4. **不要提交真实密钥、个人路径或用户数据**：提交前检查 diff、日志和截图。发现密钥泄露请立即在对应平台吊销并告警。
5. **变更必须有回归验证**：运行 `pytest`、`compileall` 和相关 smoke；影响桌面的改动请手动验证真实窗口行为。
6. **不要提交以下内容**：`.env`、`data/`、`models/`、`logs/`、`.venv/`、`backups/`、测试生成的 wav/pcm 或截图缓存。公开截图请放在 `docs/screenshots/` 并先脱敏。

## 测试

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m compileall -q desktop backend scripts
.\.venv\Scripts\python.exe scripts\uia_smoke.py
.\.venv\Scripts\python.exe scripts\input_priority_smoke.py
.\.venv\Scripts\python.exe scripts\prefs_smoke.py
.\.venv\Scripts\python.exe scripts\tray_background_smoke.py
```

真实 API 的 `scripts/qt_ui_smoke.py` 需要你自己的 DeepSeek Key，并会短暂使用屏幕/鼠标；运行前先保存工作。桌面冒烟使用独立测试偏好文件，不会读取真实用户偏好。

## 代码约定

- Python 3.13；类型标注尽量完整，面向用户的文案使用中文
- Qt 相关代码在 `desktop/qt_ui.py`；不要在模块 import 时过早修改 Qt 环境变量（必须在导入 Qt 之前设置）
- 屏幕/鼠标/键盘安全逻辑集中在 `backend/app/screen.py`；UIA 在 `backend/app/uia.py`；技能在 `backend/app/skills.py`
- API Key 运行时配置在 `backend/app/config.py`，保存在 `data/api_config.json`（不要打印或提交其内容）
- 提交信息建议使用 `feat:` / `fix:` / `docs:` / `test:` 前缀
