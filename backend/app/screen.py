"""Local screen sharing + mouse/keyboard control for SkyDive (Windows).

Security model:
  - Shared state and input permission are off by default and can only be changed by
    the front-end (user's explicit buttons), never by the model's tool calls.
  - Coordinates are integer pixels in the ORIGINAL monitor screenshot (origin top-left),
    independent of how the vision model internally resizes images.
"""
from __future__ import annotations

import base64
import contextlib
import ctypes
import io
import math
import os
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

from PIL import Image

try:  # Make coordinates physical pixels on high-DPI displays.
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

user32 = ctypes.windll.user32


def _window_pid(hwnd) -> int:
    try:
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(wintypes.HWND(int(hwnd)), ctypes.byref(pid))
        return int(pid.value)
    except Exception:
        return 0


def _foreground_is_ours() -> bool:
    """True when the foreground window belongs to this SkyDive process (input bar/main/etc.)."""
    try:
        hwnd = user32.GetForegroundWindow()
        return bool(hwnd) and _window_pid(hwnd) == os.getpid()
    except Exception:
        return False


def _window_title(hwnd) -> str:
    try:
        buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(wintypes.HWND(int(hwnd)), buf, 512)
        return str(buf.value or "").strip()
    except Exception:
        return ""


PROTECTED_OWN_WINDOW_TITLES = frozenset({"SkyDive 文字输入"})


def _is_protected_own_window(title: str, pid: int, own_pid: int | None = None) -> bool:
    """Only the floating text input stays protected; main console/settings are operable."""
    return int(pid) == int(os.getpid() if own_pid is None else own_pid) and str(title).strip() in PROTECTED_OWN_WINDOW_TITLES


def _is_floating_input_hwnd(hwnd) -> bool:
    """True only for SkyDive's floating text input bar (still protected)."""
    try:
        if not hwnd:
            return False
        root = user32.GetAncestor(wintypes.HWND(int(hwnd)), 2)  # GA_ROOT
        if root:
            hwnd = root
        return _is_protected_own_window(_window_title(hwnd), _window_pid(hwnd))
    except Exception:
        return False


def _foreground_is_own_input() -> bool:
    """True when the foreground window is the protected floating text input."""
    try:
        hwnd = user32.GetForegroundWindow()
        return bool(hwnd) and _is_floating_input_hwnd(hwnd)
    except Exception:
        return False


def _own_window_title_at(gx: int, gy: int) -> str:
    """Title of SkyDive's own window under the point ('' if another app/desktop)."""
    try:
        pt = wintypes.POINT(int(gx), int(gy))
        user32.WindowFromPoint.argtypes = (wintypes.POINT,)
        user32.WindowFromPoint.restype = wintypes.HWND
        hwnd = user32.WindowFromPoint(pt)
        if not hwnd:
            return ""
        root = user32.GetAncestor(wintypes.HWND(int(hwnd)), 2)
        if root:
            hwnd = root
        if _window_pid(hwnd) != os.getpid():
            return ""
        return _window_title(hwnd)
    except Exception:
        return ""


def _point_is_own_window(gx: int, gy: int) -> bool:
    """True if the point lands on ANY SkyDive window (used for occlusion detection)."""
    return bool(_own_window_title_at(gx, gy))


def _own_window_target_error(gx: int, gy: int, allow_own_window: bool, action: str) -> str | None:
    """Occlusion guard: don't let an intended external target click SkyDive's window.

    The floating input is always protected. Other SkyDive windows (main console,
    settings, live captions) are only operable when the model explicitly passes
    allow_own_window=true because the user asked to operate SkyDive's own console.
    Otherwise a hit on our own window most likely means SkyDive is covering the
    other program the model actually wanted to reach.
    """
    title = _own_window_title_at(gx, gy)
    if not title:
        return None
    if title in PROTECTED_OWN_WINDOW_TITLES:
        return (f"{action}目标位于 SkyDive 的悬浮文字输入条上，不能操作它。"
                "请等用户输入完或按 Esc 收起输入条后再试。")
    if allow_own_window:
        return None
    return (f"{action}位置被 SkyDive 自己的窗口（{title}）覆盖/挡住了。"
            "这通常意味着 SkyDive 窗口正好遮住了你要操作的其他程序；为避免误点已拒绝。"
            "只有用户明确要求操作 SkyDive 自己的控制台/设置时才传 allow_own_window=true；"
            "否则请让用户最小化或移开 SkyDive 窗口后再试，不要用 allow_own_window 绕过。")


class ScreenError(RuntimeError):
    pass


class _InputAborted(Exception):
    """Raised inside synthetic keyboard loops when the user takes over."""


# --------------------------------------------------------------------------
# Win32 input structures
# --------------------------------------------------------------------------
ULONG_PTR = ctypes.c_void_p


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]


class _INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT
user32.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)
user32.SetCursorPos.restype = wintypes.BOOL
user32.mouse_event.argtypes = (
    wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ULONG_PTR,
)
user32.mouse_event.restype = None
user32.keybd_event.argtypes = (wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ULONG_PTR)
user32.keybd_event.restype = None

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_MOVE_NOCOALESCE = 0x2000

BUTTON_FLAGS = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}

# --------------------------------------------------------------------------
# Physical input guard: during an atomic AI pointer/keyboard action, block only
# events that come from the user's real hardware (not our SendInput events,
# which carry LLMHF_INJECTED / LLKHF_INJECTED).
# --------------------------------------------------------------------------
LLMHF_INJECTED = 0x01
LLKHF_INJECTED = 0x10
WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14


class _MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


# Hotkeys allowed through the physical-keyboard guard while the AI holds a typing lease.
# Populated from the user's configurable shortcuts (set_allowed_hotkeys). Keep the
# historical Ctrl+Alt+Space default so the guard is safe before the UI configures it.
_ALLOWED_HOTKEYS: frozenset[tuple[int, int]] = frozenset({(0x0001 | 0x0002, 0x20)})
_HOTKEY_MODIFIER_VKS = {0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5}


def set_allowed_hotkeys(specs: list[tuple[int, int]]) -> None:
    """Allow the configured global shortcuts through the AI typing guard."""
    global _ALLOWED_HOTKEYS
    clean: set[tuple[int, int]] = set()
    for item in specs or []:
        try:
            mods, vk = int(item[0]) & 0x000F, int(item[1]) & 0xFF
        except Exception:
            continue
        if vk and (mods or 0x70 <= vk <= 0x87):
            clean.add((mods, vk))
    _ALLOWED_HOTKEYS = frozenset(clean)


def _modifiers_down_now() -> int:
    try:
        user32 = ctypes.windll.user32
        def down(vk: int) -> bool:
            return bool(user32.GetAsyncKeyState(vk) & 0x8000)
        mask = 0
        if down(0x11) or down(0xA2) or down(0xA3):
            mask |= 0x0002
        if down(0x12) or down(0xA4) or down(0xA5):
            mask |= 0x0001
        if down(0x10) or down(0xA0) or down(0xA1):
            mask |= 0x0004
        if down(0x5B) or down(0x5C):
            mask |= 0x0008
        return mask
    except Exception:
        return 0


def _hotkey_event_allowed(vk: int, w_param: int) -> bool:
    if vk in _HOTKEY_MODIFIER_VKS:
        return True  # let modifier press/release pass so shortcuts can't get stuck
    is_up = w_param in (0x0101, 0x0105)  # WM_KEYUP / WM_SYSKEYUP
    mask = _modifiers_down_now()
    for mods, hotkey_vk in _ALLOWED_HOTKEYS:
        if hotkey_vk != vk:
            continue
        if is_up or (mask & mods) == mods:
            return True
    return False


class PhysicalInputGuard:
    """Low-level hooks that let AI actions run without the user's mouse/keyboard interleaving."""

    def __init__(self) -> None:
        self._mouse_blocked = threading.Event()
        self._mouse_activity = threading.Event()
        self._kbd_blocked = threading.Event()
        self._ready = threading.Event()
        self.error: str | None = None
        self._thread = threading.Thread(target=self._run, name="skydive-input-guard", daemon=True)
        self._thread.start()
        self._ready.wait(3.0)

    def _run(self) -> None:
        try:
            user32 = ctypes.windll.user32
            hook_proc_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
            user32.SetWindowsHookExW.argtypes = [ctypes.c_int, hook_proc_type, ctypes.c_void_p, wintypes.DWORD]
            user32.SetWindowsHookExW.restype = ctypes.c_void_p
            user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
            user32.CallNextHookEx.restype = ctypes.c_ssize_t
            self._mouse_proc = hook_proc_type(self._mouse_callback)
            self._kbd_proc = hook_proc_type(self._kbd_callback)
            self._mouse_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._mouse_proc, None, 0)
            self._kbd_hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kbd_proc, None, 0)
            if not self._mouse_hook or not self._kbd_hook:
                self.error = "SetWindowsHookExW failed"
            self._ready.set()
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"
            self._ready.set()

    def _mouse_callback(self, n_code, w_param, l_param):
        if n_code >= 0 and self._mouse_blocked.is_set():
            data = ctypes.cast(l_param, ctypes.POINTER(_MSLLHOOKSTRUCT)).contents
            if not (data.flags & LLMHF_INJECTED):
                # Physical activity while an AI drag is leased: abort the drag so the
                # user and AI can never fight over the pointer.
                self._mouse_activity.set()
                return 1  # swallow user's physical mouse event
        return ctypes.windll.user32.CallNextHookEx(None, n_code, w_param, l_param)

    def _kbd_callback(self, n_code, w_param, l_param):
        if n_code >= 0 and self._kbd_blocked.is_set():
            data = ctypes.cast(l_param, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents
            if not (data.flags & LLKHF_INJECTED):
                # While an AI keyboard lease is active, still let the user type into
                # SkyDive's own windows and let the user's configured global shortcuts
                # through so PTT/mic/text/resume always work.
                try:
                    hotkey_down = _hotkey_event_allowed(int(data.vkCode), int(w_param))
                except Exception:
                    hotkey_down = False
                if _foreground_is_ours() or hotkey_down:
                    return ctypes.windll.user32.CallNextHookEx(None, n_code, w_param, l_param)
                return 1
        return ctypes.windll.user32.CallNextHookEx(None, n_code, w_param, l_param)

    @contextlib.contextmanager
    def mouse_lease(self):
        self._mouse_blocked.set()
        try:
            yield
        finally:
            self._mouse_blocked.clear()

    def clear_mouse_activity(self) -> None:
        self._mouse_activity.clear()

    def mouse_activity_seen(self) -> bool:
        return self._mouse_activity.is_set()

    @contextlib.contextmanager
    def keyboard_lease(self):
        self._kbd_blocked.set()
        try:
            yield
        finally:
            self._kbd_blocked.clear()


_input_guard: PhysicalInputGuard | None = None
_guard_lock = threading.Lock()


def get_input_guard() -> PhysicalInputGuard:
    global _input_guard
    with _guard_lock:
        if _input_guard is None:
            _input_guard = PhysicalInputGuard()
        return _input_guard


def _open_mss():
    import mss

    factory = getattr(mss, "MSS", None) or mss.mss
    return factory()


def _raw_monitors() -> list[dict]:
    with _open_mss() as sct:
        return [dict(m) for m in sct.monitors[1:]]


class _Point(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def cursor_position() -> tuple[int, int]:
    p = _Point()
    user32.GetCursorPos(ctypes.byref(p))
    return int(p.x), int(p.y)


@dataclass
class Shot:
    monitor: int
    left: int
    top: int
    width: int
    height: int
    cursor_x: int
    cursor_y: int
    jpeg: bytes
    preview_jpeg: bytes
    captured_at: float
    capture_ms: float
    grab_ms: float

    @property
    def cursor_local_x(self) -> int:
        return self.cursor_x - self.left

    @property
    def cursor_local_y(self) -> int:
        return self.cursor_y - self.top

    @property
    def data_url(self) -> str:
        return "data:image/jpeg;base64," + base64.b64encode(self.jpeg).decode("ascii")

    @property
    def preview_base64(self) -> str:
        return base64.b64encode(self.preview_jpeg).decode("ascii")

    def to_meta(self) -> dict:
        return {
            "monitor": self.monitor,
            "left": self.left,
            "top": self.top,
            "width": self.width,
            "height": self.height,
            "cursor_x": self.cursor_x,
            "cursor_y": self.cursor_y,
            "cursor_local_x": self.cursor_local_x,
            "cursor_local_y": self.cursor_local_y,
            "captured_at": self.captured_at,
            "capture_ms": round(self.capture_ms, 1),
            "grab_ms": round(self.grab_ms, 1),
            "jpeg_bytes": len(self.jpeg),
            "preview_bytes": len(self.preview_jpeg),
        }


# --------------------------------------------------------------------------
# Capture
# --------------------------------------------------------------------------
def list_monitors() -> list[dict]:
    result = []
    for i, m in enumerate(_raw_monitors(), 1):
        result.append(
            {
                "index": i,
                "left": int(m["left"]),
                "top": int(m["top"]),
                "width": int(m["width"]),
                "height": int(m["height"]),
                "is_primary": bool(m.get("is_primary", i == 1)),
                "name": str(m.get("name", "")),
            }
        )
    return result


def capture_screen(monitor: int = 1, jpeg_quality: int = 82) -> Shot:
    started = time.perf_counter()
    with _open_mss() as sct:
        raw_monitors = sct.monitors
        if not isinstance(monitor, int) or monitor < 1 or monitor >= len(raw_monitors):
            raise ScreenError(f"显示器编号 {monitor!r} 不存在；当前共有 {len(raw_monitors) - 1} 台显示器，主屏是 1。")
        mon = raw_monitors[monitor]
        grab_started = time.perf_counter()
        raw = sct.grab(mon)
        grab_ms = (time.perf_counter() - grab_started) * 1000
        image = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    width, height = image.size
    left, top = int(mon["left"]), int(mon["top"])

    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=jpeg_quality, optimize=False)
    jpeg = buf.getvalue()

    preview = image
    if preview.width > 960:
        preview = preview.copy()
        preview.thumbnail((960, 960))
    pbuf = io.BytesIO()
    preview.save(pbuf, format="JPEG", quality=65, optimize=False)
    preview_jpeg = pbuf.getvalue()

    cx, cy = cursor_position()
    return Shot(
        monitor=monitor,
        left=left,
        top=top,
        width=width,
        height=height,
        cursor_x=cx,
        cursor_y=cy,
        jpeg=jpeg,
        preview_jpeg=preview_jpeg,
        captured_at=time.time(),
        capture_ms=(time.perf_counter() - started) * 1000,
        grab_ms=grab_ms,
    )


# --------------------------------------------------------------------------
# Input
# --------------------------------------------------------------------------
def _send_input(inputs: list[_INPUT]) -> None:
    arr = (_INPUT * len(inputs))(*inputs)
    sent = user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT))
    if sent != len(inputs):
        raise ScreenError(f"SendInput 只发送了 {sent}/{len(inputs)} 个事件")


def _send_mouse_move_global(gx: int, gy: int) -> None:
    """Move via a real absolute mouse-input event so apps receive WM_MOUSEMOVE / pointer moves.

    SetCursorPos alone does not reliably produce drag/draw messages in modern apps
    (WinUI Paint, canvas apps) — it only moves the visible pointer. SendInput with
    ABSOLUTE|VIRTUALDESK|MOVE|MOVE_NOCOALESCE generates the missing pointer events.
    The caller's ClipCursor keeps physical input from changing the stroke.
    """
    vx = int(user32.GetSystemMetrics(76))
    vy = int(user32.GetSystemMetrics(77))
    vw = int(user32.GetSystemMetrics(78))
    vh = int(user32.GetSystemMetrics(79))
    if vw <= 1 or vh <= 1:
        raise ScreenError("无法获取虚拟桌面尺寸，不能发送绝对鼠标移动。")
    nx = int(round((int(gx) - vx) * 65535 / (vw - 1)))
    ny = int(round((int(gy) - vy) * 65535 / (vh - 1)))
    nx = max(0, min(65535, nx))
    ny = max(0, min(65535, ny))
    inp = _INPUT()
    inp.type = INPUT_MOUSE
    inp.mi.dx = nx
    inp.mi.dy = ny
    inp.mi.mouseData = 0
    inp.mi.dwFlags = (MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE
                      | MOUSEEVENTF_VIRTUALDESK | MOUSEEVENTF_MOVE_NOCOALESCE)
    inp.mi.time = 0
    inp.mi.dwExtraInfo = 0
    _send_input([inp])


def _unicode_key(unit: int, keyup: bool) -> _INPUT:
    inp = _INPUT()
    inp.type = INPUT_KEYBOARD
    inp.ki.wVk = 0
    inp.ki.wScan = unit
    inp.ki.dwFlags = KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if keyup else 0)
    return inp


def _type_unicode(text: str, should_abort=None) -> None:
    import struct

    for ch in text:
        if should_abort is not None and should_abort():
            raise _InputAborted()
        if ch == "\n":
            _press_keys("enter", should_abort)
            continue
        if ch == "\r":
            continue
        if ch == "\t":
            _press_keys("tab", should_abort)
            continue
        data = ch.encode("utf-16-le", errors="surrogatepass")
        units = struct.unpack("<" + "H" * (len(data) // 2), data)
        for unit in units:
            if should_abort is not None and should_abort():
                raise _InputAborted()
            _send_input([_unicode_key(unit, False), _unicode_key(unit, True)])
        time.sleep(0.001)


VK_NAMES = {
    "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B, "tab": 0x09, "space": 0x20,
    "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D, "ins": 0x2D,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "win": 0x5B, "ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10,
    "capslock": 0x14, "printscreen": 0x2C, "apps": 0x5D,
}
for _i in range(1, 13):
    VK_NAMES[f"f{_i}"] = 0x6F + _i  # f1=0x70 ... f12=0x7B


def _vk_for(name: str) -> int:
    name = name.strip().lower()
    if name in VK_NAMES:
        return VK_NAMES[name]
    if len(name) == 1 and name.isalnum():
        return ord(name.upper())
    raise ScreenError(f"不认识的按键：{name!r}")


def _key_down(vk: int) -> None:
    user32.keybd_event(vk, 0, 0, 0)


def _key_up(vk: int) -> None:
    user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)


def _press_keys(combo: str, should_abort=None) -> None:
    parts = [p for p in combo.replace(" ", "").split("+") if p]
    if not parts or len(parts) > 6:
        raise ScreenError(f"无效的按键组合：{combo!r}（示例：enter、ctrl+l、ctrl+shift+t）")
    vks = [_vk_for(p) for p in parts]
    pressed: list[int] = []
    try:
        for vk in vks:
            if should_abort is not None and should_abort():
                raise _InputAborted()
            _key_down(vk)
            pressed.append(vk)
            time.sleep(0.035 if len(vks) > 1 else 0.02)
    finally:
        for vk in reversed(pressed):
            _key_up(vk)
            time.sleep(0.02)


def _mouse_event(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> None:
    user32.mouse_event(flags, dx & 0xFFFFFFFF if dx < 0 else dx, dy & 0xFFFFFFFF if dy < 0 else dy,
                       data & 0xFFFFFFFF if data < 0 else data, 0)


def _clip_cursor_to_point(gx: int, gy: int, pad: int = 2) -> None:
    """Keep the real pointer pinned to the current AI drag point (even if the hook missed)."""
    rect = wintypes.RECT(int(gx) - pad, int(gy) - pad, int(gx) + pad + 1, int(gy) + pad + 1)
    with contextlib.suppress(Exception):
        user32.ClipCursor(ctypes.byref(rect))


def _get_cursor_clip():
    rect = wintypes.RECT()
    with contextlib.suppress(Exception):
        if user32.GetClipCursor(ctypes.byref(rect)):
            return rect
    return None


def _restore_cursor_clip(saved) -> None:
    with contextlib.suppress(Exception):
        if saved is None:
            user32.ClipCursor(None)
        else:
            user32.ClipCursor(ctypes.byref(saved))


def _cr_point(p0, p1, p2, p3, t: float) -> tuple[float, float]:
    """Uniform Catmull-Rom interpolation at t∈[0,1] between p1 and p2."""
    t2, t3 = t * t, t * t * t
    out = []
    for a, b, c, d in zip(p0, p1, p2, p3):
        out.append(0.5 * ((2 * b) + (-a + c) * t + (2 * a - 5 * b + 4 * c - d) * t2
                           + (-a + 3 * b - 3 * c + d) * t3))
    return out[0], out[1]


def _catmull_rom_points(points: list[tuple[float, float]], closed: bool = False,
                        samples_per_segment: int = 8) -> list[tuple[float, float]]:
    n = len(points)
    if n < 2:
        return list(points)
    samples = max(2, int(samples_per_segment))
    out: list[tuple[float, float]] = []
    if closed:
        for i in range(n):
            p0, p1, p2, p3 = (points[(i - 1) % n], points[i], points[(i + 1) % n], points[(i + 2) % n])
            for s in range(samples):
                out.append(_cr_point(p0, p1, p2, p3, s / samples))
        out.append(points[0])
        return out
    for i in range(n - 1):
        p0 = points[i - 1] if i > 0 else points[i]
        p1, p2 = points[i], points[i + 1]
        p3 = points[i + 2] if i + 2 < n else points[i + 1]
        for s in range(samples):
            out.append(_cr_point(p0, p1, p2, p3, s / samples))
    out.append(points[-1])
    return out


def _ellipse_outline_points(cx: float, cy: float, rx: float, ry: float,
                            start_deg: float, sweep_deg: float,
                            steps: int) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for i in range(steps + 1):
        angle = math.radians(start_deg + sweep_deg * i / steps)
        out.append((cx + rx * math.cos(angle), cy + ry * math.sin(angle)))
    return out


@contextlib.contextmanager
def _silent_foreground_cursor():
    """Temporarily hide the OS pointer (in the foreground window's input thread) during an AI drag.

    The AI cursor overlay remains visible; the user's pointer is restored by the finally
    block. AttachThreadInput is needed because ShowCursor's display counter is per-thread.
    """
    kernel32 = ctypes.windll.kernel32
    cur_tid = kernel32.GetCurrentThreadId()
    fg = user32.GetForegroundWindow()
    fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    attached = False
    hidden = False
    try:
        if fg_tid and fg_tid != cur_tid:
            with contextlib.suppress(Exception):
                attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        with contextlib.suppress(Exception):
            user32.ShowCursor(False)
            hidden = True
        yield
    finally:
        if hidden:
            with contextlib.suppress(Exception):
                user32.ShowCursor(True)
        if attached:
            with contextlib.suppress(Exception):
                user32.AttachThreadInput(cur_tid, fg_tid, False)


def _parse_xy(args: dict) -> tuple[int, int]:
    try:
        x = int(args["x"])
        y = int(args["y"])
    except (KeyError, TypeError, ValueError):
        raise ScreenError("缺少有效的整数坐标 x、y。")
    return x, y


def _validate_button(button: Any) -> str:
    b = str(button or "left").lower()
    if b not in BUTTON_FLAGS:
        raise ScreenError("button 只能是 left、right 或 middle。")
    return b


# --------------------------------------------------------------------------
# Controller (one per voice session)
# --------------------------------------------------------------------------
class ScreenController:
    def __init__(self) -> None:
        self.shared = False
        self.allow_input = False
        self.active_monitor = 1
        self.last_shot: Shot | None = None
        # The AI's own cursor is logical/visual (drawn by the desktop GUI) and independent
        # of the user's physical cursor. Real clicks briefly lease and restore the system
        # pointer, while the low-level guard blocks physical interleaving.
        self.ai_cursor_global: tuple[int, int] | None = None
        self._input_lock = threading.Lock()
        self._action_epoch = 0
        self._action_epoch_lock = threading.Lock()
        self.guard = get_input_guard()
        self._monitors = list_monitors()

    # ---- user-driven state changes --------------------------------------
    def refresh_monitors(self) -> list[dict]:
        self._monitors = list_monitors()
        if self.active_monitor > len(self._monitors):
            self.active_monitor = 1
        return self._monitors

    @property
    def monitors(self) -> list[dict]:
        return self._monitors

    def start_sharing(self) -> Shot:
        shot = capture_screen(self.active_monitor)
        self.shared = True
        self.last_shot = shot
        self.refresh_monitors()
        return shot

    def stop_sharing(self) -> None:
        self.request_action_abort()
        self.shared = False
        self.allow_input = False
        self.ai_cursor_global = None
        self._clear_uia_cache()

    def set_allow_input(self, allowed: bool) -> None:
        self.allow_input = bool(allowed)
        if not self.allow_input:
            self.request_action_abort()
            self._clear_uia_cache()

    def request_action_abort(self) -> None:
        """Thread-safe: interrupt the currently running AI mouse/keyboard action."""
        with self._action_epoch_lock:
            self._action_epoch += 1

    def _current_action_epoch(self) -> int:
        with self._action_epoch_lock:
            return self._action_epoch

    @staticmethod
    def _clear_uia_cache() -> None:
        try:
            from .uia import reset_uia_cache
            reset_uia_cache()
        except Exception:
            pass

    # ---- capture --------------------------------------------------------
    def observe(self, monitor: int | None = None) -> Shot:
        m = int(monitor) if monitor not in (None, "") else self.active_monitor
        shot = capture_screen(m)
        self.active_monitor = shot.monitor
        self.last_shot = shot
        return shot

    def _monitor(self, args: dict) -> dict:
        m = args.get("monitor")
        idx = int(m) if m not in (None, "") else self.active_monitor
        if idx < 1 or idx > len(self._monitors):
            raise ScreenError(f"显示器编号 {idx} 不存在；当前共有 {len(self._monitors)} 台，主屏是 1。")
        return self._monitors[idx - 1]

    def _global_point(self, x: int, y: int, mon: dict) -> tuple[int, int]:
        if x < 0 or y < 0 or x >= mon["width"] or y >= mon["height"]:
            raise ScreenError(
                f"坐标 ({x},{y}) 超出显示器 {mon['index']} 的截图范围：宽 {mon['width']} 高 {mon['height']}，"
                "坐标必须是原图像素，从左上角 (0,0) 开始。"
            )
        return mon["left"] + x, mon["top"] + y

    def _move_global(self, gx: int, gy: int) -> None:
        if not user32.SetCursorPos(int(gx), int(gy)):
            raise ScreenError("SetCursorPos 失败，无法移动鼠标。")
        time.sleep(0.03)

    def _restore_cursor(self, original: tuple[int, int]) -> None:
        try:
            user32.SetCursorPos(int(original[0]), int(original[1]))
        except Exception:
            pass

    def _cursor_info(self, gx: int, gy: int, mon: dict, x: int, y: int) -> dict:
        return {"x": gx, "y": gy, "local_x": x, "local_y": y, "monitor": mon["index"]}

    # ---- model tool dispatcher -----------------------------------------
    def _monitor_for_global(self, gx: int, gy: int) -> dict:
        for mon in self._monitors:
            if (int(mon["left"]) <= gx < int(mon["left"]) + int(mon["width"])
                    and int(mon["top"]) <= gy < int(mon["top"]) + int(mon["height"])):
                return mon
        return self._monitor({"monitor": self.active_monitor})

    def _uia_find(self, args: dict) -> dict:
        from .uia import find_controls
        return find_controls(
            query=str(args.get("query") or ""),
            control_type=str(args.get("control_type") or ""),
            automation_id=str(args.get("automation_id") or ""),
            window=str(args.get("window") or ""),
            max_results=args.get("max_results") or 20,
        )

    def _uia_act(self, args: dict) -> dict:
        from .uia import act_on_ref, ref_center
        action = str(args.get("action") or "auto").strip().lower()
        ref = str(args.get("ref") or "")
        if action == "click":
            info = ref_center(ref)
            if not info.get("ok"):
                return info
            gx, gy = [int(v) for v in info["center"]]
            mon = self._monitor_for_global(gx, gy)
            res = self.execute("mouse_click", {
                "x": gx - int(mon["left"]), "y": gy - int(mon["top"]), "monitor": mon["index"],
            })
            if res.get("ok"):
                res["via"] = "uia_click"
                res["element"] = {
                    "ref": info.get("ref"), "name": info.get("name", ""), "type": info.get("type", ""),
                    "automation_id": info.get("automation_id", ""), "rect": info.get("rect"),
                }
                res["message"] = (
                    f"已通过 UI Automation 精确定位控件“{info.get('name') or info.get('type')}”"
                    f"（{info.get('type')}），并{str(res.get('message', ''))}"
                )
            return res
        return act_on_ref(ref, action, args.get("value"))

    def _mouse_draw(self, args: dict) -> dict:
        """One continuous smooth stroke: circle / ellipse / Catmull-Rom freeform path."""
        mon = self._monitor(args)
        shape = str(args.get("shape") or "circle").strip().lower()
        allow_own_window = bool(args.get("allow_own_window", False))
        if shape not in {"circle", "ellipse", "points"}:
            raise ScreenError("shape 必须是 circle、ellipse 或 points。")
        width, height = int(mon["width"]), int(mon["height"])

        def _int_arg(key: str, default: int | None = None) -> int:
            value = args.get(key)
            if value is None:
                if default is None:
                    raise ScreenError(f"shape={shape} 需要整数参数 {key}。")
                return default
            try:
                return int(value)
            except (TypeError, ValueError):
                raise ScreenError(f"{key} 需要整数。")

        try:
            duration = int(args.get("duration_ms") or 1000)
            steps = int(args.get("steps") or 96)
        except (TypeError, ValueError):
            raise ScreenError("duration_ms 和 steps 需要整数。")
        duration = max(120, min(duration, 5000))
        steps = max(16, min(steps, 160))
        extra: dict[str, Any] = {}

        if shape in {"circle", "ellipse"}:
            cx, cy = _int_arg("center_x"), _int_arg("center_y")
            if shape == "circle":
                rx = ry = _int_arg("radius")
            else:
                rx, ry = _int_arg("radius_x"), _int_arg("radius_y")
            if rx <= 0 or ry <= 0:
                raise ScreenError("radius / radius_x / radius_y 必须是正整数。")
            try:
                start_deg = float(args.get("start_deg", -90.0))
                sweep_deg = float(args.get("sweep_deg", 360.0))
            except (TypeError, ValueError):
                raise ScreenError("start_deg 和 sweep_deg 需要数字。")
            if sweep_deg == 0 or abs(sweep_deg) > 360:
                raise ScreenError("sweep_deg 必须在 -360 到 360 之间且不能为 0；整圆用 360。")
            if cx - rx < 0 or cx + rx > width - 1 or cy - ry < 0 or cy + ry > height - 1:
                raise ScreenError(
                    f"图形超出显示器 {mon['index']} 范围（宽 {width} 高 {height}）；"
                    "请调整 center_x/center_y/radius，使整个圆都在屏幕内。"
                )
            local = _ellipse_outline_points(cx, cy, rx, ry, start_deg, sweep_deg, steps)
            extra = {"center": [cx, cy], "radius": rx if shape == "circle" else [rx, ry]}
        else:
            raw = args.get("points")
            if not isinstance(raw, list) or len(raw) < 2:
                raise ScreenError("shape=points 需要 points=[[x,y], ...]，至少 2 个点。")
            if len(raw) > 120:
                raise ScreenError("points 最多 120 个顶点；更复杂的图形请用 circle/ellipse 或分段。")
            src: list[tuple[float, float]] = []
            for i, point in enumerate(raw):
                if not isinstance(point, (list, tuple)) or len(point) < 2:
                    raise ScreenError(f"points[{i}] 必须是 [x, y]。")
                try:
                    px, py = int(point[0]), int(point[1])
                except (TypeError, ValueError):
                    raise ScreenError(f"points[{i}] 的坐标必须是整数。")
                if px < 0 or py < 0 or px >= width or py >= height:
                    raise ScreenError(f"points[{i}]=({px},{py}) 超出显示器 {mon['index']} 范围（宽 {width} 高 {height}）。")
                src.append((float(px), float(py)))
            closed = bool(args.get("closed", False))
            smooth = bool(args.get("smooth", True))
            if smooth:
                samples = max(2, min(8, 240 // max(1, len(src))))
                local = _catmull_rom_points(src, closed=closed, samples_per_segment=samples)
            else:
                local = list(src)
                if closed:
                    local.append(src[0])
            if len(local) > 420:
                raise ScreenError("平滑后的路径点太多，请减少 points 数量或分成几段绘制。")
            extra = {"closed": closed, "smooth": smooth, "input_points": len(src)}

        local_int: list[tuple[int, int]] = []
        for lx, ly in local:
            ix, iy = int(round(lx)), int(round(ly))
            if ix < 0 or iy < 0 or ix >= width or iy >= height:
                raise ScreenError("绘制路径超出当前显示器范围；请把图形放在屏幕内或减小半径。")
            if local_int and local_int[-1] == (ix, iy):
                continue
            local_int.append((ix, iy))
        if len(local_int) < 2:
            raise ScreenError("绘制路径没有可移动的距离。")
        global_pts = [self._global_point(x, y, mon) for x, y in local_int]
        n_steps = len(global_pts) - 1
        # Keep enough time for the target app to receive each mouse-move message.
        actual_ms = max(duration, n_steps * 4)
        step_delay = actual_ms / 1000.0 / n_steps
        down, up = BUTTON_FLAGS["left"]
        own_error = _own_window_target_error(
            global_pts[0][0], global_pts[0][1], allow_own_window, "绘制起点"
        )
        if own_error:
            raise ScreenError(own_error)
        action_epoch = self._current_action_epoch()
        saved_clip = _get_cursor_clip()
        aborted = False
        abort_reason = ""
        pressed = False
        last_idx = 0
        with self._input_lock, self.guard.mouse_lease(), _silent_foreground_cursor():
            original = cursor_position()
            self.guard.clear_mouse_activity()
            try:
                self._move_global(global_pts[0][0], global_pts[0][1])
                _clip_cursor_to_point(global_pts[0][0], global_pts[0][1])
                self.guard.clear_mouse_activity()
                if self._current_action_epoch() != action_epoch:
                    aborted = True
                    abort_reason = "user_interrupt"
                else:
                    _mouse_event(down)
                    pressed = True
                for idx in range(1, len(global_pts)):
                    if pressed and self.guard.mouse_activity_seen():
                        aborted = True
                        abort_reason = "physical_mouse"
                        break
                    if pressed and self._current_action_epoch() != action_epoch:
                        aborted = True
                        abort_reason = "user_interrupt"
                        break
                    gx, gy = global_pts[idx]
                    _clip_cursor_to_point(gx, gy)
                    # A real absolute mouse-move input event for every sample so WinUI
                    # Paint / whiteboard apps receive pointer moves and ink the stroke.
                    _send_mouse_move_global(gx, gy)
                    last_idx = idx
                    time.sleep(step_delay)
                if not aborted:
                    last_idx = len(global_pts) - 1
                time.sleep(0.05)
            finally:
                if pressed:
                    _mouse_event(up)
                _restore_cursor_clip(saved_clip)
                self._restore_cursor(original)
        self.active_monitor = mon["index"]
        last_gx, last_gy = global_pts[last_idx]
        last_lx, last_ly = local_int[last_idx]
        self.ai_cursor_global = (last_gx, last_gy)
        if aborted:
            why = ("用户正在 SkyDive 中输入或打断了 AI 操作，已立即中断绘制、抬起鼠标并恢复真实光标和原位置。"
                   if abort_reason == "user_interrupt" else
                   "检测到用户在 AI 绘制期间动了真实鼠标，已立即中断绘制、抬起鼠标、恢复真实光标和原位置。")
            return {
                "ok": False, "aborted": True, "shape": shape,
                "error": why + "请询问用户是否继续，不要假装画完。",
                "drawn_points": last_idx, "samples": len(global_pts), "monitor": mon["index"],
                "ai_cursor": self._cursor_info(last_gx, last_gy, mon, last_lx, last_ly),
            }
        label = {"circle": "正圆", "ellipse": "椭圆", "points": "平滑曲线"}[shape]
        return {
            "ok": True, "shape": shape, "samples": len(global_pts),
            "duration_ms": int(round(step_delay * n_steps * 1000)),
            "monitor": mon["index"], "start": [local_int[0][0], local_int[0][1]],
            "end": [last_lx, last_ly],
            "ai_cursor": self._cursor_info(last_gx, last_gy, mon, last_lx, last_ly),
            "message": f"已用一次连续笔画绘制{label}（{len(global_pts)} 个采样点，约 {int(round(step_delay * n_steps * 1000))} ms）。请用新截图核对结果；如果画图软件没有选中画笔，请先选画笔再重试。",
            **extra,
        }

    def execute(self, name: str, args: dict) -> dict:
        try:
            if name == "get_screen":
                if not self.shared:
                    return {"ok": False, "error": "屏幕共享未开启。请让用户在界面右侧点击“共享屏幕”后再试。"}
                shot = self.observe(args.get("monitor"))
                return {
                    "ok": True, "monitor": shot.monitor, "width": shot.width, "height": shot.height,
                    "message": "已截取最新屏幕，最新截图会作为下一条消息附带给你。",
                }
            if not self.shared:
                return {"ok": False, "error": "屏幕共享未开启。请让用户在界面右侧点击“共享屏幕”后再试。"}
            if name == "uia_find":
                # Read-only accessibility lookup; allowed with screen sharing only.
                return self._uia_find(args)
            if not self.allow_input:
                return {
                    "ok": False,
                    "error": "用户还没有允许鼠标/键盘控制。请让用户在界面右侧勾选“允许 AI 操作鼠标/键盘”后再试。",
                }
            if name == "uia_act":
                return self._uia_act(args)
            if name == "mouse_draw":
                return self._mouse_draw(args)
            if name == "mouse_move":
                mon = self._monitor(args)
                x, y = _parse_xy(args)
                gx, gy = self._global_point(x, y, mon)
                self.active_monitor = mon["index"]
                self.ai_cursor_global = (gx, gy)
                return {"ok": True, "x": x, "y": y, "monitor": mon["index"],
                        "ai_cursor": self._cursor_info(gx, gy, mon, x, y),
                        "message": f"AI 专用光标已移动到 ({x},{y})（没有移动用户的真实鼠标）。"}
            if name == "mouse_click":
                mon = self._monitor(args)
                x, y = _parse_xy(args)
                button = _validate_button(args.get("button"))
                clicks = max(1, min(int(args.get("clicks") or 1), 3))
                allow_own_window = bool(args.get("allow_own_window", False))
                gx, gy = self._global_point(x, y, mon)
                own_error = _own_window_target_error(gx, gy, allow_own_window, "点击")
                if own_error:
                    return {"ok": False, "error": own_error}
                down, up = BUTTON_FLAGS[button]
                with self._input_lock, self.guard.mouse_lease():
                    original = cursor_position()
                    try:
                        self._move_global(gx, gy)
                        for i in range(clicks):
                            _mouse_event(down)
                            time.sleep(0.02)
                            _mouse_event(up)
                            if i + 1 < clicks:
                                time.sleep(0.08)
                        time.sleep(0.06)
                    finally:
                        self._restore_cursor(original)
                self.active_monitor = mon["index"]
                self.ai_cursor_global = (gx, gy)
                return {
                    "ok": True, "x": x, "y": y, "button": button, "clicks": clicks, "monitor": mon["index"],
                    "ai_cursor": self._cursor_info(gx, gy, mon, x, y),
                    "message": f"已在 ({x},{y}) 执行 {button} 点击 ×{clicks}。",
                }
            if name == "mouse_drag":
                mon = self._monitor(args)
                try:
                    fx, fy = int(args["from_x"]), int(args["from_y"])
                    tx, ty = int(args["to_x"]), int(args["to_y"])
                except (KeyError, TypeError, ValueError):
                    raise ScreenError("mouse_drag 需要整数 from_x、from_y、to_x、to_y。")
                button = _validate_button(args.get("button"))
                duration = int(args.get("duration_ms") or 400)
                duration = max(120, min(duration, 3000))
                allow_own_window = bool(args.get("allow_own_window", False))
                gfx, gfy = self._global_point(fx, fy, mon)
                gtx, gty = self._global_point(tx, ty, mon)
                down, up = BUTTON_FLAGS[button]
                own_error = _own_window_target_error(gfx, gfy, allow_own_window, "拖动起点")
                if own_error:
                    raise ScreenError(own_error)
                action_epoch = self._current_action_epoch()
                steps = max(8, min(45, duration // 15))
                aborted = False
                abort_reason = ""
                last_gx, last_gy = gfx, gfy
                saved_clip = _get_cursor_clip()
                # During an AI drag the real pointer is pinned to the stroke and made
                # invisible; the orange AI cursor overlay shows the motion instead.
                # This prevents the user's cursor from visibly travelling with the AI.
                with self._input_lock, self.guard.mouse_lease(), _silent_foreground_cursor():
                    original = cursor_position()
                    self.guard.clear_mouse_activity()
                    pressed = False
                    try:
                        self._move_global(gfx, gfy)
                        _clip_cursor_to_point(gfx, gfy)
                        self.guard.clear_mouse_activity()
                        if self._current_action_epoch() != action_epoch:
                            aborted = True
                            abort_reason = "user_interrupt"
                        else:
                            _mouse_event(down)
                            pressed = True
                        try:
                            for i in range(1, steps + 1):
                                # If the physical mouse is used at all while the drag
                                # lease is held, hand control back to the user at once.
                                if pressed and self.guard.mouse_activity_seen():
                                    aborted = True
                                    abort_reason = "physical_mouse"
                                    break
                                if pressed and self._current_action_epoch() != action_epoch:
                                    aborted = True
                                    abort_reason = "user_interrupt"
                                    break
                                t = i / steps
                                ngx = round(gfx + (gtx - gfx) * t)
                                ngy = round(gfy + (gty - gfy) * t)
                                _clip_cursor_to_point(ngx, ngy)
                                # Real input event (not just SetCursorPos) so apps see drag moves.
                                _send_mouse_move_global(ngx, ngy)
                                last_gx, last_gy = ngx, ngy
                                time.sleep(0.03)
                                time.sleep((duration / 1000) / steps)
                            if not aborted:
                                last_gx, last_gy = gtx, gty
                        finally:
                            if pressed:
                                _mouse_event(up)
                        time.sleep(0.05)
                    finally:
                        _restore_cursor_clip(saved_clip)
                        self._restore_cursor(original)
                self.active_monitor = mon["index"]
                self.ai_cursor_global = (last_gx, last_gy)
                if aborted:
                    why = ("用户正在 SkyDive 中输入或打断了 AI 操作，已立即中断拖动、抬起鼠标并恢复真实光标和原位置。"
                           if abort_reason == "user_interrupt" else
                           "检测到用户在 AI 拖动期间动了真实鼠标，已立即中断 AI 拖动、恢复真实鼠标位置并把控制权交还给用户。")
                    return {
                        "ok": False, "aborted": True,
                        "error": why + "请询问用户是否还要继续，不要假装拖动成功。",
                        "from": [fx, fy], "to": [tx, ty], "monitor": mon["index"],
                        "ai_cursor": self._cursor_info(
                            last_gx, last_gy, mon,
                            round(last_gx - mon["left"]), round(last_gy - mon["top"]),
                        ),
                    }
                return {
                    "ok": True, "from": [fx, fy], "to": [tx, ty], "monitor": mon["index"],
                    "ai_cursor": self._cursor_info(gtx, gty, mon, tx, ty),
                    "message": f"已从 ({fx},{fy}) 拖动到 ({tx},{ty})。",
                }
            if name == "mouse_scroll":
                mon = self._monitor(args)
                x, y = _parse_xy(args)
                direction = str(args.get("direction") or "down").lower()
                if direction not in {"up", "down"}:
                    raise ScreenError("direction 只能是 up 或 down。")
                amount = max(1, min(int(args.get("amount") or 3), 20))
                allow_own_window = bool(args.get("allow_own_window", False))
                gx, gy = self._global_point(x, y, mon)
                own_error = _own_window_target_error(gx, gy, allow_own_window, "滚动")
                if own_error:
                    return {"ok": False, "error": own_error}
                with self._input_lock, self.guard.mouse_lease():
                    original = cursor_position()
                    try:
                        self._move_global(gx, gy)
                        for _ in range(amount):
                            _mouse_event(MOUSEEVENTF_WHEEL, 0, 0, 120 if direction == "up" else -120)
                            time.sleep(0.04)
                    finally:
                        self._restore_cursor(original)
                self.active_monitor = mon["index"]
                self.ai_cursor_global = (gx, gy)
                return {"ok": True, "x": x, "y": y, "direction": direction, "amount": amount,
                        "ai_cursor": self._cursor_info(gx, gy, mon, x, y),
                        "message": f"已在 ({x},{y}) 向 {direction} 滚动 {amount} 格。"}
            if name == "keyboard_type":
                text = str(args.get("text") or "")
                if not text:
                    raise ScreenError("text 不能为空。")
                if len(text) > 4000:
                    raise ScreenError("单次输入文本过长（最多 4000 字符）。")
                if _foreground_is_own_input():
                    return {"ok": False, "error": "当前前台是 SkyDive 的悬浮文字输入条，不能向输入条自动输入。请让用户先完成输入，或点击其它窗口后再试。"}
                action_epoch = self._current_action_epoch()

                def should_abort() -> bool:
                    return self._current_action_epoch() != action_epoch or _foreground_is_own_input()

                try:
                    with self._input_lock, self.guard.keyboard_lease():
                        _type_unicode(text, should_abort)
                        if args.get("press_enter"):
                            time.sleep(0.05)
                            if should_abort():
                                raise _InputAborted()
                            _press_keys("enter", should_abort)
                except _InputAborted:
                    return {"ok": False, "aborted": True,
                            "error": "用户正在 SkyDive 输入框中输入或打断了操作，已立即停止自动键入、抬起按键并交还控制权。请先看最新屏幕再决定下一步，不要继续往输入框里打字。"}
                return {"ok": True, "typed_chars": len(text), "press_enter": bool(args.get("press_enter")),
                        "message": "文字已输入到当前焦点控件。"}
            if name == "keyboard_press":
                combo = str(args.get("keys") or "")
                if _foreground_is_own_input():
                    return {"ok": False, "error": "当前前台是 SkyDive 的悬浮文字输入条，不能向输入条发送按键。请让用户先完成输入，或点击目标窗口使其成为前台后再试。"}
                action_epoch = self._current_action_epoch()

                def should_abort() -> bool:
                    return self._current_action_epoch() != action_epoch or _foreground_is_own_input()

                try:
                    with self._input_lock, self.guard.keyboard_lease():
                        _press_keys(combo, should_abort)
                except _InputAborted:
                    return {"ok": False, "aborted": True, "keys": combo,
                            "error": "用户正在 SkyDive 输入框中输入或打断了操作，已停止自动按键并抬起所有键，交还控制权。"}
                return {"ok": True, "keys": combo, "message": f"已按键：{combo}。"}
            return {"ok": False, "error": f"未知屏幕工具：{name}"}
        except ScreenError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


# --------------------------------------------------------------------------
# Tool definitions exposed to the model
# --------------------------------------------------------------------------
_MONITOR_PROP = {"type": "integer", "minimum": 1, "maximum": 4, "description": "显示器编号，1 是主屏；省略则沿用当前查看的显示器。"}

SCREEN_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_screen",
            "description": "重新截取并查看当前屏幕。仅当屏幕共享已开启时可用。用户让你看屏幕、你刚执行过操作或等待后需要确认界面时调用；最新截图会作为下一条消息附带给你。",
            "parameters": {"type": "object", "properties": {"monitor": _MONITOR_PROP}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mouse_move",
            "description": "把 AI 专用光标移动到屏幕坐标 (x, y)，不会移动用户的真实鼠标，也不会产生悬停效果。坐标是当前显示器原始截图的像素：左上角 (0,0)，x 向右，y 向下。用户让你“把鼠标移过去/指一下”时可用；要实际点击请用 mouse_click。",
            "parameters": {
                "type": "object",
                "properties": {"x": {"type": "integer"}, "y": {"type": "integer"}, "monitor": _MONITOR_PROP},
                "required": ["x", "y"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mouse_click",
            "description": "移动鼠标到截图像素坐标 (x, y) 并点击。坐标基于当前显示器原始截图（左上角 0,0）。click left/right/middle；clicks=2 双击。仅在用户明确要求点击屏幕时使用。操作后你会收到最新截图。默认如果落点被 SkyDive 自己的窗口（主窗口/控制台/字幕等）挡住会拒绝并提示遮挡，绝不误点自己的窗口；只有用户明确要求操作 SkyDive 自己的控制台时才传 allow_own_window=true。悬浮文字输入条任何时候都不能点。",
            "parameters": {
                "type": "object",
                "properties": {
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                    "button": {"type": "string", "enum": ["left", "right", "middle"]},
                    "clicks": {"type": "integer", "minimum": 1, "maximum": 3},
                    "allow_own_window": {"type": "boolean", "description": "默认 false：落点在自己窗口上视为遮挡并拒绝。只有用户明确要求操作 SkyDive 主窗口/控制台时才传 true；不能用来绕过遮挡。"},
                    "monitor": _MONITOR_PROP,
                },
                "required": ["x", "y"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mouse_drag",
            "description": "按住鼠标从截图像素坐标 (from_x, from_y) 拖动到 (to_x, to_y)。用于拖动窗口、滑块或选择文本。仅在用户明确要求拖动时使用。拖动期间 AI 独占并隐藏真实系统光标（只显示橙色 AI 光标）；如果用户同时动了真实鼠标，拖动会立即中止并返回 error/aborted=true，此时诚实询问用户是否继续，不要假装成功。默认如果起点被 SkyDive 自己的窗口挡住会拒绝；只有用户明确要求操作 SkyDive 控制台时才传 allow_own_window=true。",
            "parameters": {
                "type": "object",
                "properties": {
                    "from_x": {"type": "integer"}, "from_y": {"type": "integer"},
                    "to_x": {"type": "integer"}, "to_y": {"type": "integer"},
                    "button": {"type": "string", "enum": ["left", "right", "middle"]},
                    "duration_ms": {"type": "integer", "minimum": 120, "maximum": 3000},
                    "allow_own_window": {"type": "boolean", "description": "默认 false：起点在 SkyDive 自己窗口上视为遮挡并拒绝。只有用户明确要求操作 SkyDive 自己窗口时才传 true。"},
                    "monitor": _MONITOR_PROP,
                },
                "required": ["from_x", "from_y", "to_x", "to_y"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mouse_scroll",
            "description": "把鼠标移到 (x, y) 后上下滚动屏幕。direction 是 up 或 down，amount 是滚动格数（1-20）。默认如果目标被 SkyDive 自己的窗口挡住会拒绝；只有用户明确要求操作 SkyDive 控制台时才传 allow_own_window=true。",
            "parameters": {
                "type": "object",
                "properties": {
                    "x": {"type": "integer"}, "y": {"type": "integer"},
                    "direction": {"type": "string", "enum": ["up", "down"]},
                    "amount": {"type": "integer", "minimum": 1, "maximum": 20},
                    "allow_own_window": {"type": "boolean", "description": "默认 false：落点在自己窗口上视为遮挡并拒绝；仅用户明确要求操作 SkyDive 控制台时传 true。"},
                    "monitor": _MONITOR_PROP,
                },
                "required": ["x", "y"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "keyboard_type",
            "description": "向当前获得焦点的输入框输入文字（支持中文、英文、数字和换行）。输入前请先用 mouse_click 点击输入框。press_enter=true 可在输入后立即按回车。",
            "parameters": {
                "type": "object",
                "properties": {"text": {"type": "string"}, "press_enter": {"type": "boolean"}},
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "keyboard_press",
            "description": "按下一个键或组合键，例如 enter、esc、tab、ctrl+l、ctrl+shift+t、alt+tab、win。用于快捷键、确认、切换焦点。",
            "parameters": {
                "type": "object",
                "properties": {"keys": {"type": "string", "description": "例如 enter、ctrl+l、ctrl+shift+t"}},
                "required": ["keys"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mouse_draw",
            "description": "一次连续笔画平滑绘制圆弧/椭圆/样条曲线。画正圆、椭圆、花瓣、波浪线等曲线时用本工具，不要用多段 mouse_drag 折线去拼圆（会看到棱角/接缝）。shape=circle 传 center_x, center_y, radius；shape=ellipse 传 center_x, center_y, radius_x, radius_y；shape=points 传 points=[[x,y],...]（可选 smooth=true/false、closed）。中心/半径/点都是当前显示器原始截图的像素坐标；画整圆默认从正上方开始顺时针 360°。只在用户明确要求绘制时使用，需要屏幕共享+允许 AI 操作鼠标。绘制期间真实光标临时隐藏锁定，物理鼠标一动会立即中止并返回 aborted=true。画完必须看新截图核对：如果画图软件当前没选中画笔，请先选画笔（或用户手动选形状工具）。默认如果起点被 SkyDive 自己的窗口挡住会拒绝；只有用户明确要求在自己的控制台绘制时才传 allow_own_window=true。",
            "parameters": {
                "type": "object",
                "properties": {
                    "shape": {"type": "string", "enum": ["circle", "ellipse", "points"], "description": "circle 正圆 / ellipse 椭圆 / points 自由平滑曲线"},
                    "center_x": {"type": "integer", "description": "圆形/椭圆中心 x（截图像素）"},
                    "center_y": {"type": "integer", "description": "圆形/椭圆中心 y（截图像素）"},
                    "radius": {"type": "integer", "minimum": 2, "description": "shape=circle 时的半径（像素）"},
                    "radius_x": {"type": "integer", "minimum": 2, "description": "shape=ellipse 时水平半径"},
                    "radius_y": {"type": "integer", "minimum": 2, "description": "shape=ellipse 时垂直半径"},
                    "points": {"type": "array", "minItems": 2, "maxItems": 120, "items": {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "integer"}}, "description": "shape=points 时的顶点/控制点列表 [[x,y],...]，坐标是截图像素"},
                    "smooth": {"type": "boolean", "description": "points 模式是否用 Catmull-Rom 平滑，默认 true"},
                    "closed": {"type": "boolean", "description": "points 模式是否闭合路径，默认 false"},
                    "start_deg": {"type": "number", "description": "圆/椭圆起始角度，默认 -90（屏幕正上方）"},
                    "sweep_deg": {"type": "number", "description": "圆/椭圆扫过角度，默认 360（整圆）；负值逆时针；可画弧"},
                    "steps": {"type": "integer", "minimum": 16, "maximum": 160, "description": "圆/椭圆的采样段数，默认 96；越大越平滑"},
                    "duration_ms": {"type": "integer", "minimum": 120, "maximum": 5000, "description": "总移动时间，默认 1000；太短可能被应用丢点"},
                    "allow_own_window": {"type": "boolean", "description": "默认 false：起点在 SkyDive 自己窗口上视为遮挡并拒绝；仅用户明确要求在自己的控制台绘制时传 true。"},
                    "monitor": _MONITOR_PROP,
                },
                "required": ["shape"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "wait",
            "description": "等待界面响应或页面加载（0.2-10 秒），之后系统会自动附带最新屏幕截图。",
            "parameters": {
                "type": "object",
                "properties": {"seconds": {"type": "number", "minimum": 0.2, "maximum": 10.0}},
                "required": ["seconds"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "uia_find",
            "description": "用 Windows UI Automation（UIA）系统无障碍控件树精准查找控件，不是 OCR、无需猜坐标。需要屏幕共享已开启。返回带 ref 的匹配列表（名称、类型、AutomationId、中心坐标、可用 patterns）；随后用 uia_act(ref, action) 操作。定位按钮、输入框、复选框、菜单/列表项、标签页等标准控件时优先用本工具，为空或目标在画布/游戏等不暴露 UIA 的应用里时再用截图+鼠标工具。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "控件名称/文本或 AutomationId/类名的一部分，忽略大小写；省略则列出交互控件（最多 max_results 个）"},
                    "control_type": {"type": "string", "description": "控件类型，例如 Button、Edit、CheckBox、ComboBox、ListItem、MenuItem、TabItem"},
                    "automation_id": {"type": "string", "description": "精确的 AutomationId（如已知）"},
                    "window": {"type": "string", "description": "窗口标题/类名/句柄的一部分；不填则搜索除 SkyDive 外的可见窗口"},
                    "max_results": {"type": "integer", "minimum": 1, "maximum": 40},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "uia_act",
            "description": "对 uia_find 返回的 ref 执行精确控件操作。优先用 UIA 自带的 invoke（按钮，最快、不移动真实鼠标）、set_value（输入框）、toggle/select/expand/collapse（复选/单选/下拉/菜单）；这些不可用时才用 click（居中点击，走现有鼠标安全租约）。需要用户允许 AI 操作鼠标/键盘。ref 约 2 分钟过期，界面变化后重新 uia_find。",
            "parameters": {
                "type": "object",
                "properties": {
                    "ref": {"type": "string", "description": "uia_find 返回的控件引用，如 uia-3"},
                    "action": {"type": "string", "enum": ["auto", "invoke", "toggle", "select", "expand", "collapse", "set_value", "focus", "click"]},
                    "value": {"type": "string", "description": "action=set_value 时要写入的文本或数值"},
                },
                "required": ["ref"],
            },
        },
    },
]

SCREEN_TOOL_NAMES = {t["function"]["name"] for t in SCREEN_TOOLS}
INPUT_TOOL_NAMES = {"mouse_move", "mouse_click", "mouse_drag", "mouse_draw", "mouse_scroll", "keyboard_type", "keyboard_press"}
