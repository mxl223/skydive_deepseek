"""Windows UI Automation (UIA) helpers for precise control lookup and actions.

Uses the mature ``uiautomation`` package (``pip install uiautomation``), a thin
Python wrapper around Microsoft's UI Automation COM API. Unlike screenshot/OCR
guessing, UIA exposes the real accessibility tree across Win32, WinForms, WPF,
WinUI, Qt, Chromium/Electron and many Java apps.

Only lightweight, JSON-serialisable fingerprints are cached between calls; COM
objects stay inside the worker thread that created them. Every operation runs in
a fresh ``UIAutomationInitializerInThread`` scope so ``asyncio.to_thread`` worker
threads are safe.
"""
from __future__ import annotations

import os
import threading
import time
from collections import deque
from typing import Any

REF_TTL_SECONDS = 120.0
MAX_REFS = 180
MAX_NODES = 3800
MAX_DEPTH_DEFAULT = 10
MAX_RESULTS_DEFAULT = 20

_INTERACTIVE_TYPES = {
    "Button", "CheckBox", "ComboBox", "Edit", "Hyperlink", "ListItem", "MenuItem",
    "RadioButton", "SplitButton", "TabItem", "TreeItem", "Slider", "Spinner",
    "DataItem", "Thumb", "HeaderItem", "Document", "Custom",
}
_SKIP_WINDOW_CLASSES = {
    "Progman", "WorkerW", "CEF-OSC-WIDGET", "SysShadow", "#32768",
}
_PATTERN_IDS = [
    ("invoke", "InvokePattern"),
    ("toggle", "TogglePattern"),
    ("select", "SelectionItemPattern"),
    ("expand_collapse", "ExpandCollapsePattern"),
    ("value", "ValuePattern"),
    ("range_value", "RangeValuePattern"),
    ("scroll_item", "ScrollItemPattern"),
    ("legacy", "LegacyIAccessiblePattern"),
]

_REFS: dict[str, dict[str, Any]] = {}
_REFS_LOCK = threading.Lock()
_REF_SEQ = 0


def reset_uia_cache() -> None:
    global _REF_SEQ
    with _REFS_LOCK:
        _REFS.clear()
        _REF_SEQ = 0


def _safe_str(getter) -> str:
    try:
        value = getter()
        return "" if value is None else str(value)
    except Exception:
        return ""


def _rect_of(ctrl) -> tuple[int, int, int, int] | None:
    try:
        r = ctrl.BoundingRectangle
        left, top, right, bottom = int(r.left), int(r.top), int(r.right), int(r.bottom)
        if right <= left or bottom <= top:
            return None
        return left, top, right, bottom
    except Exception:
        return None


def _runtime_of(ctrl) -> tuple[int, ...]:
    try:
        return tuple(int(x) for x in (ctrl.GetRuntimeId() or ()))
    except Exception:
        return ()


def _type_short(control_type_name: str) -> str:
    name = (control_type_name or "").strip()
    return name[:-7] if name.endswith("Control") and len(name) > 7 else name


def _patterns_of(ctrl, auto) -> list[str]:
    names: list[str] = []
    for short, pid_name in _PATTERN_IDS:
        try:
            pattern = ctrl.GetPattern(getattr(auto.PatternId, pid_name))
        except Exception:
            pattern = None
        if pattern is not None:
            names.append(short)
    return names


def _value_of(ctrl, auto, patterns: list[str]) -> str | None:
    if "value" not in patterns:
        return None
    try:
        if bool(getattr(ctrl, "IsPassword", False)):
            return None
        value = ctrl.GetPattern(auto.PatternId.ValuePattern).Value
        if value is None:
            return None
        return str(value)[:120]
    except Exception:
        return None


def _states_of(ctrl, auto) -> dict[str, Any]:
    """Expose toggle/selection state so the model can verify a tool (e.g. Paint brush) is selected."""
    out: dict[str, Any] = {}
    try:
        toggle = ctrl.GetPattern(auto.PatternId.TogglePattern)
        if toggle is not None:
            state = int(toggle.ToggleState)
            out["toggle_state"] = {0: "off", 1: "on", 2: "indeterminate"}.get(state, str(state))
    except Exception:
        pass
    try:
        sel = ctrl.GetPattern(auto.PatternId.SelectionItemPattern)
        if sel is not None:
            out["selected"] = bool(sel.IsSelected)
    except Exception:
        pass
    return out


def _add_ref(info: dict[str, Any]) -> str:
    global _REF_SEQ
    now = time.monotonic()
    with _REFS_LOCK:
        expired = [k for k, v in _REFS.items() if now - v.get("created", 0) > REF_TTL_SECONDS]
        for k in expired:
            _REFS.pop(k, None)
        while len(_REFS) >= MAX_REFS:
            oldest = min(_REFS, key=lambda k: _REFS[k].get("created", 0))
            _REFS.pop(oldest, None)
        _REF_SEQ += 1
        ref = f"uia-{_REF_SEQ}"
        info["ref"] = ref
        info["created"] = now
        _REFS[ref] = info
    return ref


def _public_match(info: dict[str, Any]) -> dict[str, Any]:
    rect = info.get("rect") or [0, 0, 0, 0]
    center = [(int(rect[0]) + int(rect[2])) // 2, (int(rect[1]) + int(rect[3])) // 2]
    out: dict[str, Any] = {
        "ref": info.get("ref"),
        "name": info.get("name", ""),
        "type": _type_short(info.get("control_type", "")),
        "automation_id": info.get("automation_id", ""),
        "class_name": info.get("class_name", ""),
        "window": info.get("window", ""),
        "rect": [int(x) for x in rect],
        "center": center,
        "enabled": bool(info.get("enabled", True)),
        "patterns": list(info.get("patterns", [])),
    }
    if info.get("value"):
        out["value"] = info["value"]
    if info.get("toggle_state"):
        out["toggle_state"] = info["toggle_state"]
    if "selected" in info:
        out["selected"] = bool(info["selected"])
    return out


def _top_windows(auto) -> list[tuple[Any, dict[str, Any]]]:
    out: list[tuple[Any, dict[str, Any]]] = []
    try:
        children = auto.GetRootControl().GetChildren()
    except Exception:
        return out
    mypid = os.getpid()
    for ctrl in children:
        try:
            hwnd = int(getattr(ctrl, "NativeWindowHandle", 0) or 0)
            if not hwnd:
                continue
            cls = _safe_str(lambda: ctrl.ClassName)
            if cls in _SKIP_WINDOW_CLASSES:
                continue
            rect = _rect_of(ctrl)
            if rect is None:
                continue
            left, top, right, bottom = rect
            if right - left < 80 or bottom - top < 50:
                continue
            pid = int(getattr(ctrl, "ProcessId", 0) or 0)
            if pid == mypid:
                # Never surface SkyDive's own windows in UIA searches: its chat text
                # can mention the same window/button names as the real target and cause
                # accidental self-clicks. Operating our own console uses screenshot
                # coordinates + mouse_* allow_own_window=true instead.
                continue
            name = _safe_str(lambda: ctrl.Name)
            meta = {
                "hwnd": hwnd, "pid": pid, "name": name, "class": cls,
                "rect": [left, top, right - left, bottom - top],
            }
            out.append((ctrl, meta))
        except Exception:
            continue
    return out


def _matches_window(meta: dict[str, Any], wanted: str) -> bool:
    if not wanted:
        return True
    w = wanted.strip().casefold()
    if not w:
        return True
    hwnd = str(meta.get("hwnd", ""))
    if w in (hwnd, hex(int(meta.get("hwnd", 0)))):
        return True
    return w in str(meta.get("name", "")).casefold() or w in str(meta.get("class", "")).casefold()


def _control_matches(props: dict[str, Any], query: str, ctype: str, aid: str) -> bool:
    if not props.get("rect"):
        return False
    if props.get("offscreen"):
        return False
    if aid and props.get("automation_id", "").casefold() != aid.casefold():
        return False
    if ctype and _type_short(props.get("control_type", "")).casefold() != ctype.casefold():
        return False
    if query:
        query = query.casefold()
        hay = " ".join([
            props.get("name", ""), props.get("automation_id", ""),
            props.get("class_name", ""), _type_short(props.get("control_type", "")),
        ]).casefold()
        if query not in hay:
            return False
    elif not ctype and not aid:
        if _type_short(props.get("control_type", "")) not in _INTERACTIVE_TYPES:
            return False
    return True


def find_controls(query: str = "", control_type: str = "", automation_id: str = "",
                  window: str = "", max_results: int = MAX_RESULTS_DEFAULT) -> dict[str, Any]:
    """Search the live UIA Control View tree and return refs for matching controls."""
    try:
        import uiautomation as auto
    except Exception as exc:
        return {"ok": False, "error": f"未安装 uiautomation 库：{type(exc).__name__}: {exc}。请先执行 pip install uiautomation。"}
    query = str(query or "").strip().casefold()
    ctype = str(control_type or "").strip().casefold()
    if ctype.endswith("control"):
        ctype = ctype[:-7]
    aid = str(automation_id or "").strip().casefold()
    wanted_window = str(window or "").strip()
    try:
        max_results = max(1, min(int(max_results or MAX_RESULTS_DEFAULT), 40))
    except (TypeError, ValueError):
        max_results = MAX_RESULTS_DEFAULT

    try:
        with auto.UIAutomationInitializerInThread(debug=False):
            windows = _top_windows(auto)
            if wanted_window:
                windows = [item for item in windows if _matches_window(item[1], wanted_window)]
            if not windows:
                available = [m["name"] or m["class"] for _, m in _top_windows(auto)]
                return {"ok": False, "error": "没有找到可访问的窗口。" + (f" 可用的窗口：{available[:12]}" if wanted_window else ""),
                        "windows": available[:20]}
            results: list[dict[str, Any]] = []
            truncated = False
            nodes = 0
            seen_handles: set[int] = set()
            for win, meta in windows:
                hwnd = meta["hwnd"]
                if hwnd in seen_handles:
                    continue
                seen_handles.add(hwnd)
                queue: deque[tuple[Any, int]] = deque()
                try:
                    for child in win.GetChildren():
                        queue.append((child, 1))
                except Exception:
                    continue
                while queue:
                    ctrl, depth = queue.popleft()
                    nodes += 1
                    if nodes > MAX_NODES:
                        truncated = True
                        break
                    try:
                        ctn = str(ctrl.ControlTypeName or "")
                        rect = _rect_of(ctrl)
                        offscreen = True
                        if rect is not None and ctn:
                            offscreen = bool(getattr(ctrl, "IsOffscreen", False))
                            props = {
                                "control_type": ctn,
                                "name": _safe_str(lambda: ctrl.Name),
                                "automation_id": _safe_str(lambda: ctrl.AutomationId),
                                "class_name": _safe_str(lambda: ctrl.ClassName),
                                "rect": list(rect),
                                "offscreen": offscreen,
                                "enabled": bool(getattr(ctrl, "IsEnabled", True)),
                            }
                            if _control_matches(props, query, ctype, aid):
                                if len(results) >= max_results:
                                    truncated = True
                                else:
                                    try:
                                        patterns = _patterns_of(ctrl, auto)
                                        rid = _runtime_of(ctrl)
                                        info = dict(props)
                                        info.update({
                                            "runtime_id": list(rid),
                                            "window": meta["name"] or meta["class"],
                                            "window_handle": hwnd,
                                            "patterns": patterns,
                                            "value": _value_of(ctrl, auto, patterns),
                                        })
                                        info.update(_states_of(ctrl, auto))
                                        _add_ref(info)
                                        results.append(_public_match(info))
                                    except Exception:
                                        pass
                        if depth < MAX_DEPTH_DEFAULT and not offscreen:
                            try:
                                children = ctrl.GetChildren()
                            except Exception:
                                children = []
                            for child in children:
                                queue.append((child, depth + 1))
                    except Exception:
                        continue
                if nodes > MAX_NODES or truncated:
                    break
            if results:
                has_taskbar = any(m.get("window") == "任务栏" for m in results)
                hint = (
                    "用 uia_act(ref=..., action=...) 操作控件。有 invoke 模式优先 invoke；Edit 用 set_value；"
                    "检查框/单选用 toggle/select；没有可用模式时再用 click。操作后重新 uia_find 或截图核对。"
                    " 结果里的 toggle_state（on/off/indeterminate）和 selected（true/false）表示控件当前是否选中；"
                    "选择画图工具（如铅笔/画笔/形状）后要重新 uia_find 或用 uia_act 返回的 state 确认目标工具 toggle_state=on 或 selected=true，"
                    "确认选对后再执行绘制，不要调用完选择工具就直接画。"
                    " 一次只执行一个工具调用，不要批量操作。若返回多个同名控件/左右箭头：按 center 的 x 坐标区分，"
                    "x 小的是左、x 大的是右；也可加 window/control_type/automation_id 缩小；仍不确定先看截图或问用户，不要凭名字猜。"
                )
                if has_taskbar:
                    hint += (
                        " 注意：Windows 11 任务栏图标（开始/固定应用/托盘图标）通常只暴露 legacy 或 toggle，"
                        "LegacyIAccessiblePattern 对任务栏应用图标不可靠；任务栏条目请直接用 action=\"click\"，"
                        "其 center 是 UIA 返回的准确屏幕中心。"
                    )
                return {
                    "ok": True, "count": len(results), "truncated": bool(truncated or len(results) >= max_results),
                    "matches": results, "hint": hint,
                }
            return {
                "ok": True, "count": 0, "truncated": truncated, "matches": [],
                "hint": "未找到匹配控件。可去掉 query/control_type 重试，或指定 window。若目标在画布/游戏等不暴露 UIA 的应用里，请改用截图 + 鼠标工具；浏览器可尝试启用无障碍模式后重试。",
            }
    except Exception as exc:
        return {"ok": False, "error": f"UIA 查询失败：{type(exc).__name__}: {exc}"}


def _get_entry(ref: str) -> tuple[dict[str, Any] | None, str | None]:
    with _REFS_LOCK:
        entry = _REFS.get(str(ref or ""))
    if entry is None:
        return None, "控件引用无效或已过期，请重新调用 uia_find。"
    if time.monotonic() - entry.get("created", 0) > REF_TTL_SECONDS:
        with _REFS_LOCK:
            _REFS.pop(str(ref), None)
        return None, "控件引用已过期（有效期约 2 分钟），请重新调用 uia_find。"
    return entry, None


def _resolve_entry(auto, entry: dict[str, Any]):
    try:
        win = auto.ControlFromHandle(int(entry.get("window_handle", 0) or 0))
    except Exception:
        win = None
    if win is None:
        return None
    try:
        if callable(getattr(win, "Exists", None)) and not win.Exists(0, 0):
            return None
    except Exception:
        pass
    target_rid = tuple(int(x) for x in entry.get("runtime_id", []))
    cls = getattr(auto, entry.get("control_type", ""), None) or auto.Control
    base: dict[str, str] = {}
    if entry.get("automation_id"):
        base["AutomationId"] = entry["automation_id"]
    if entry.get("class_name"):
        base["ClassName"] = entry["class_name"]
    if entry.get("name"):
        base["Name"] = entry["name"]
    attempts: list[dict[str, str]] = []
    if len(base) >= 2:
        attempts.append(dict(base))
    if base.get("AutomationId"):
        attempts.append({"AutomationId": base["AutomationId"]})
    if base.get("Name"):
        attempts.append({"Name": base["Name"]})
    if base.get("ClassName") and base.get("Name"):
        attempts.append({"Name": base["Name"], "ClassName": base["ClassName"]})
    if base.get("ClassName"):
        attempts.append({"ClassName": base["ClassName"]})
    seen = set()
    for kw in attempts:
        key = tuple(sorted(kw.items()))
        if key in seen:
            continue
        seen.add(key)
        try:
            cand = cls(searchFromControl=win, searchDepth=12, **kw)
            if not cand.Exists(0, 0):
                continue
            if not target_rid or _runtime_of(cand) == target_rid:
                return cand
        except Exception:
            continue
    # Fallback: bounded BFS by RuntimeId, which survives changed labels/paths.
    if target_rid:
        queue: deque[tuple[Any, int]] = deque([(win, 0)])
        visited = 0
        while queue and visited < 2400:
            node, depth = queue.popleft()
            visited += 1
            if _runtime_of(node) == target_rid:
                return node
            if depth >= 12:
                continue
            try:
                for child in node.GetChildren():
                    queue.append((child, depth + 1))
            except Exception:
                continue
    return None


def _run_action(auto, ctrl, action: str, value: str | None) -> tuple[bool, str]:
    try:
        if action == "invoke":
            pattern = ctrl.GetPattern(auto.PatternId.InvokePattern)
            if pattern is not None:
                pattern.Invoke()
                return True, "invoke 已执行"
            # Windows 11 任务栏图标通常只有 legacy pattern；实测 Legacy DoDefaultAction 会
            # 返回成功但不会真正启动应用，所以绝不能假装 invoke 成功。直接让模型用 click。
            return False, "该控件不支持 UIA invoke 模式；如果它是 Windows 11 任务栏图标，请直接用 action=\"click\"（点击 UIA 返回的准确 center），不要依赖 legacy pattern。其他控件可尝试 click 或重新 uia_find 查看 patterns。"
        if action == "toggle":
            pattern = ctrl.GetPattern(auto.PatternId.TogglePattern)
            if pattern is None:
                return False, "该控件不支持 UIA toggle 模式。"
            pattern.Toggle()
            return True, "toggle 已执行"
        if action == "select":
            pattern = ctrl.GetPattern(auto.PatternId.SelectionItemPattern)
            if pattern is None:
                return False, "该控件不支持 UIA select 模式。"
            pattern.Select()
            return True, "select 已执行"
        if action == "expand":
            pattern = ctrl.GetPattern(auto.PatternId.ExpandCollapsePattern)
            if pattern is None:
                return False, "该控件不支持 UIA expand 模式。"
            pattern.Expand()
            return True, "expand 已执行"
        if action == "collapse":
            pattern = ctrl.GetPattern(auto.PatternId.ExpandCollapsePattern)
            if pattern is None:
                return False, "该控件不支持 UIA collapse 模式。"
            pattern.Collapse()
            return True, "collapse 已执行"
        if action == "set_value":
            if value is None:
                return False, "set_value 需要 value 参数。"
            pattern = ctrl.GetPattern(auto.PatternId.ValuePattern)
            if pattern is None:
                range_pattern = ctrl.GetPattern(auto.PatternId.RangeValuePattern)
                if range_pattern is None:
                    return False, "该控件不支持 UIA ValuePattern；可尝试 click 后用 keyboard_type。"
                try:
                    number = float(str(value))
                except (TypeError, ValueError):
                    return False, "该控件只支持数值 RangeValue，value 必须是数字。"
                range_pattern.SetValue(number)
                return True, "range_value 已设置"
            try:
                if bool(getattr(pattern, "IsReadOnly", False)):
                    return False, "该控件是只读的，不能设置值。"
            except Exception:
                pass
            pattern.SetValue(str(value))
            return True, "value 已设置"
        if action == "focus":
            ctrl.SetFocus()
            return True, "focus 已执行"
        if action == "auto":
            for name, pid_name, method in (
                ("invoke", "InvokePattern", "Invoke"),
                ("toggle", "TogglePattern", "Toggle"),
                ("select", "SelectionItemPattern", "Select"),
                ("expand", "ExpandCollapsePattern", "Expand"),
            ):
                pattern = ctrl.GetPattern(getattr(auto.PatternId, pid_name))
                if pattern is not None:
                    getattr(pattern, method)()
                    return True, f"auto 选择了 {name}"
            value_pattern = ctrl.GetPattern(auto.PatternId.ValuePattern)
            if value_pattern is not None:
                return False, "该控件可用 set_value 设置文本（需要 value 参数）；请调用 uia_act(action=\"set_value\", value=...)，或用 click。"
            return False, "该控件没有标准 UIA 可执行模式；如果它是 Windows 11 任务栏图标，请用 action=\"click\"（点击 UIA 返回的准确 center）；其他控件可改用 click 或截图坐标工具。"
        return False, f"不支持的 action：{action}。可用：auto、invoke、toggle、select、expand、collapse、set_value、focus、click。"
    except Exception as exc:
        return False, f"UIA 操作失败：{type(exc).__name__}: {exc}"


def act_on_ref(ref: str, action: str = "auto", value: str | None = None) -> dict[str, Any]:
    """Re-resolve a cached control ref and perform a UIA pattern action."""
    try:
        import uiautomation as auto
    except Exception as exc:
        return {"ok": False, "error": f"未安装 uiautomation 库：{type(exc).__name__}: {exc}"}
    entry, err = _get_entry(ref)
    if err:
        return {"ok": False, "error": err}
    assert entry is not None
    action = (str(action or "auto").strip().lower() or "auto")
    try:
        with auto.UIAutomationInitializerInThread(debug=False):
            ctrl = _resolve_entry(auto, entry)
            if ctrl is None:
                return {"ok": False, "error": "控件已不存在或界面已变化，请重新 uia_find。", "ref": ref}
            if action in {"invoke", "toggle", "select", "expand", "collapse", "set_value"}:
                try:
                    if not bool(getattr(ctrl, "IsEnabled", True)):
                        return {"ok": False, "error": "该控件当前被禁用（disabled），不能操作。", "ref": ref}
                except Exception:
                    pass
            ok, message = _run_action(auto, ctrl, action, value)
            result: dict[str, Any] = {"ok": ok, "action": action, "ref": ref,
                                      "name": entry.get("name", ""), "type": _type_short(entry.get("control_type", "")),
                                      "automation_id": entry.get("automation_id", ""), "message": message}
            state = _states_of(ctrl, auto)
            if state:
                result["state"] = state
            if not ok:
                result["error"] = message
            else:
                result["hint"] = "操作已发送；请重新 uia_find 读取状态或截图核对结果，不要仅凭调用成功断定效果。"
            return result
    except Exception as exc:
        return {"ok": False, "error": f"UIA 操作失败：{type(exc).__name__}: {exc}", "ref": ref}


def ref_center(ref: str) -> dict[str, Any]:
    """Resolve a ref to its current screen-centre point (for falling back to a real click)."""
    try:
        import uiautomation as auto
    except Exception as exc:
        return {"ok": False, "error": f"未安装 uiautomation 库：{type(exc).__name__}: {exc}"}
    entry, err = _get_entry(ref)
    if err:
        return {"ok": False, "error": err}
    assert entry is not None
    try:
        with auto.UIAutomationInitializerInThread(debug=False):
            ctrl = _resolve_entry(auto, entry)
            if ctrl is None:
                return {"ok": False, "error": "控件已不存在或界面已变化，请重新 uia_find。", "ref": ref}
            rect = _rect_of(ctrl)
            if rect is None:
                return {"ok": False, "error": "控件当前不可见（没有有效边界）。", "ref": ref}
            return {
                "ok": True, "ref": ref, "center": [(rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2],
                "rect": list(rect), "name": entry.get("name", ""),
                "type": _type_short(entry.get("control_type", "")),
                "automation_id": entry.get("automation_id", ""),
            }
    except Exception as exc:
        return {"ok": False, "error": f"UIA 定位失败：{type(exc).__name__}: {exc}", "ref": ref}
