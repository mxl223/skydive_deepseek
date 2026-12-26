"""SkyDive DeepSeek · 浮光 Qt 桌面界面 (PySide6).

The existing stable backend (desktop/backend.py) is reused unchanged: this module only
replaces the presentation layer with a real Qt6 window, anti-aliased rounded glass
panels, translucent glow, custom pill buttons and a compact settings dialog.
"""
from __future__ import annotations

import base64
import getpass
import logging
import os
import queue
import re
import sys
import threading
import time
from pathlib import Path

# Keep Qt in physical pixels so the AI cursor coordinates match ScreenController
# (per-monitor DPI aware, screenshots use raw pixels). Must be set before importing Qt.
os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "0")
os.environ.setdefault("QT_SCALE_FACTOR", "1")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt, QTimer, QUrl, Signal  # noqa: E402
from PySide6.QtGui import (QAction, QColor, QDesktopServices, QFont, QFontMetrics, QIcon,  # noqa: E402
                           QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QPolygonF,
                           QRadialGradient, QGuiApplication)
from PySide6.QtNetwork import QLocalServer, QLocalSocket  # noqa: E402
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFileDialog, QFrame, QHBoxLayout,  # noqa: E402
                               QFormLayout, QLabel, QLineEdit, QMenu, QMessageBox, QPushButton, QScrollArea,
                               QSizePolicy, QSystemTrayIcon, QVBoxLayout, QWidget)

from desktop.hotkeys import (ACTIONS, DEFAULT_HOTKEYS, normalize_hotkey, parse_hotkey,  # noqa: E402
                             sanitize_hotkeys)
from desktop.preferences import (CAPTION_POSITION_CHOICES, DesktopPreferences,  # noqa: E402
                                  sanitize_caption_position)
from app import diagnostics as diag  # noqa: E402

BG = "#070813"
ACCENT = "#a88bff"
ACCENT_HI = "#b8d0ff"
ACCENT_RGB = (162, 133, 255)
ACCENT_BLUE_RGB = (96, 190, 255)
TEXT = "#f4f3ff"
MUTED = "#b8b8dd"
DIM = "#8583ab"
AMBER = "#ffd27a"
DANGER = "#ff9fb2"
FONT = "Microsoft YaHei UI"


class GlobalHotkey(QObject):
    """User-configurable global shortcuts, with press/release polling for hold-to-talk."""

    triggered = Signal(str)               # ptt_down / ptt_up / toggle_mic / text_input / resume_ai
    registration_changed = Signal(object)
    HOTKEY_BASE = 0x5340

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._bindings: dict[str, str] = {}
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._running = False
        self._registrations: dict[str, bool] = {}
        self.registered = False

    def configure(self, bindings: dict[str, str]) -> None:
        clean = sanitize_hotkeys(bindings)
        if clean == self._bindings and self._thread is not None and self._thread.is_alive():
            return
        self.stop()
        self._bindings = clean
        self.start()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._running = True
        self._thread = threading.Thread(target=self._run, name="skydive-hotkeys", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        thread = self._thread
        if thread is None or not thread.is_alive():
            self._thread = None
            self.registered = False
            return
        tid = int(self._thread_id or 0)
        if tid:
            try:
                import ctypes
                ctypes.windll.user32.PostThreadMessageW(tid, 0x0012, 0, 0)  # WM_QUIT
            except Exception:
                pass
        thread.join(timeout=0.7)
        self._thread = None
        self.registered = False

    @staticmethod
    def _vk_down(user32, vk: int) -> bool:
        try:
            return bool(user32.GetAsyncKeyState(int(vk)) & 0x8000)
        except Exception:
            return False

    @classmethod
    def _mods_down(cls, user32, mods: int) -> bool:
        if mods & 0x0002 and not (cls._vk_down(user32, 0x11) or cls._vk_down(user32, 0xA2) or cls._vk_down(user32, 0xA3)):
            return False
        if mods & 0x0001 and not (cls._vk_down(user32, 0x12) or cls._vk_down(user32, 0xA4) or cls._vk_down(user32, 0xA5)):
            return False
        if mods & 0x0004 and not (cls._vk_down(user32, 0x10) or cls._vk_down(user32, 0xA0) or cls._vk_down(user32, 0xA1)):
            return False
        if mods & 0x0008 and not (cls._vk_down(user32, 0x5B) or cls._vk_down(user32, 0x5C)):
            return False
        return True

    def _run(self) -> None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        try:
            user32.RegisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
            user32.RegisterHotKey.restype = wintypes.BOOL
            user32.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
            user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
            user32.GetAsyncKeyState.restype = ctypes.c_short
            user32.PeekMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                            wintypes.UINT, wintypes.UINT, wintypes.UINT)
            user32.PeekMessageW.restype = wintypes.BOOL
            self._thread_id = int(kernel32.GetCurrentThreadId())
            id_to_action: dict[int, str] = {}
            ptt_keys: tuple[int, int] | None = None
            regs: dict[str, bool] = {}
            for i, action in enumerate(ACTIONS):
                parsed = parse_hotkey(self._bindings.get(action, ""))
                if parsed is None:
                    continue
                mods, vk = parsed
                hid = self.HOTKEY_BASE + i
                ok = bool(user32.RegisterHotKey(None, hid, mods | 0x4000, vk))
                regs[action] = ok
                if ok:
                    id_to_action[hid] = action
                if action == "ptt":
                    ptt_keys = (mods, vk)
            self._registrations = dict(regs)
            self.registered = any(regs.values())
            self.registration_changed.emit({
                "registered": self.registered, "details": dict(regs),
                "bindings": dict(self._bindings),
            })
            msg = wintypes.MSG()
            ptt_held = False
            while self._running:
                while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):  # PM_REMOVE
                    if int(msg.message) == 0x0312:  # WM_HOTKEY
                        action = id_to_action.get(int(msg.wParam))
                        if action and action != "ptt":
                            self.triggered.emit(action)
                if ptt_keys is not None:
                    mods, vk = ptt_keys
                    down = self._vk_down(user32, vk) and self._mods_down(user32, mods)
                    if down and not ptt_held:
                        ptt_held = True
                        self.triggered.emit("ptt_down")
                    elif not down and ptt_held:
                        ptt_held = False
                        self.triggered.emit("ptt_up")
                time.sleep(0.015)
        except Exception:
            pass
        finally:
            try:
                for i, action in enumerate(ACTIONS):
                    if self._registrations.get(action):
                        user32.UnregisterHotKey(None, self.HOTKEY_BASE + i)
            except Exception:
                pass
            self.registered = False
            self._running = False
            self._thread_id = 0


def setup_logging() -> None:
    logdir = ROOT / "logs"
    logdir.mkdir(exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.FileHandler(logdir / "desktop.log", encoding="utf-8")],
    )


# --------------------------------------------------------------------------- painting
def _rounded_path(rect: QRectF, radius: float) -> QPainterPath:
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    return path


def _paint_stage(widget: QWidget) -> None:
    """Deep indigo rounded stage with violet → cyan-blue aurora light and star dust."""
    w, h = widget.width(), widget.height()
    p = QPainter(widget)
    p.setRenderHint(QPainter.Antialiasing, True)
    rect = QRectF(widget.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
    radius = 30.0
    path = _rounded_path(rect, radius)
    p.save()
    p.setClipPath(path)
    base = QLinearGradient(0, 0, w * 0.55, h)
    base.setColorAt(0.0, QColor("#11122a"))
    base.setColorAt(0.45, QColor("#090a18"))
    base.setColorAt(1.0, QColor("#05060e"))
    p.fillRect(widget.rect(), base)
    # big violet glow bottom-right + cyan-blue blooms: iris + glacier palette
    glow = QRadialGradient(QPointF(w * 0.80, h * 1.04), max(w, h) * 0.84)
    for pos, alpha in ((0.0, 110), (0.32, 48), (0.62, 14), (1.0, 0)):
        c = QColor(*ACCENT_RGB)
        c.setAlpha(alpha)
        glow.setColorAt(pos, c)
    p.fillRect(widget.rect(), glow)
    # cool cyan-blue bloom at the top-right; with the violet underglow = 紫蓝
    glow2 = QRadialGradient(QPointF(w * 0.94, h * 0.01), w * 0.46)
    for pos, alpha in ((0.0, 62), (0.42, 24), (1.0, 0)):
        c = QColor(*ACCENT_BLUE_RGB)
        c.setAlpha(alpha)
        glow2.setColorAt(pos, c)
    p.fillRect(widget.rect(), glow2)
    # soft blue bloom bottom-left, so the stage is blue→violet instead of pink
    glow3 = QRadialGradient(QPointF(w * 0.02, h * 0.94), w * 0.42)
    for pos, alpha in ((0.0, 34), (0.5, 12), (1.0, 0)):
        c = QColor(*ACCENT_BLUE_RGB)
        c.setAlpha(alpha)
        glow3.setColorAt(pos, c)
    p.fillRect(widget.rect(), glow3)
    # sparse star dust
    import random

    rng = random.Random(32)
    for _ in range(58):
        sx, sy = rng.random() * w, rng.random() * h
        sr = rng.choice((0.6, 0.8, 1.0, 1.3))
        a = rng.choice((22, 32, 46, 64, 90))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(210, 224, 255, a))
        p.drawEllipse(QPointF(sx, sy), sr, sr)
    p.restore()
    # luminous rim
    pen = QPen(QColor(194, 210, 255, 44), 1.2)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    p.drawPath(path)
    p.end()


def _paint_glass(widget: QWidget, radius: float = 24.0, glow_alpha: int = 76) -> None:
    w, h = widget.width(), widget.height()
    p = QPainter(widget)
    p.setRenderHint(QPainter.Antialiasing, True)
    rect = QRectF(widget.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
    path = _rounded_path(rect, radius)
    p.save()
    p.setClipPath(path)
    fill = QLinearGradient(0, 0, w * 0.25, h)
    fill.setColorAt(0.0, QColor(37, 36, 73, 236))
    fill.setColorAt(0.42, QColor(24, 23, 51, 236))
    fill.setColorAt(1.0, QColor(13, 13, 32, 238))
    p.fillRect(widget.rect(), fill)
    # violet/blue light seeping through the glass
    glow = QRadialGradient(QPointF(w * 0.79, h * 1.05), max(w, h) * 0.72)
    for pos, alpha in ((0.0, glow_alpha), (0.36, glow_alpha // 2), (0.75, 8), (1.0, 0)):
        c = QColor(*ACCENT_RGB)
        c.setAlpha(alpha)
        glow.setColorAt(pos, c)
    p.fillRect(widget.rect(), glow)
    # a cool cyan sheen top-right inside the glass (iris violet + glacier blue)
    glow_cool = QRadialGradient(QPointF(w * 0.95, h * 0.02), max(w, h) * 0.52)
    for pos, alpha in ((0.0, 30), (0.5, 10), (1.0, 0)):
        c = QColor(*ACCENT_BLUE_RGB)
        c.setAlpha(alpha)
        glow_cool.setColorAt(pos, c)
    p.fillRect(widget.rect(), glow_cool)
    # faint top sheen
    sheen = QLinearGradient(0, 0, w * 0.45, h * 0.22)
    sheen.setColorAt(0.0, QColor(220, 232, 255, 30))
    sheen.setColorAt(1.0, QColor(220, 232, 255, 0))
    p.fillRect(QRectF(0, 0, w, h * 0.36), sheen)
    p.restore()
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor(190, 209, 255, 48), 1.0))
    p.drawPath(path)
    p.end()


class StageFrame(QWidget):
    """The rounded whole-window surface. Children panels are translucent glass over it."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground, True)

    def paintEvent(self, _event) -> None:
        _paint_stage(self)


class GlassPanel(QFrame):
    """A thick, rounded glass card with a soft violet/blue underglow."""

    def __init__(self, parent=None, *, radius: float = 24.0, glow_alpha: int = 76) -> None:
        super().__init__(parent)
        self._radius = radius
        self._glow_alpha = glow_alpha
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_StyledBackground, False)

    def paintEvent(self, _event) -> None:
        _paint_glass(self, self._radius, self._glow_alpha)


class OrbMark(QWidget):
    """Tiny 28px violet-glass orb used as the app mark (not the old large floating ball)."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedSize(30, 30)
        self.setAttribute(Qt.WA_TranslucentBackground, True)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(3.0, 3.0, 24.0, 24.0)
        glow = QRadialGradient(r.center(), 16.0)
        for pos, a in ((0.0, 125), (0.55, 44), (1.0, 0)):
            c = QColor(*ACCENT_RGB)
            c.setAlpha(a)
            glow.setColorAt(pos, c)
        p.setPen(Qt.NoPen)
        p.setBrush(glow)
        p.drawEllipse(r.adjusted(-5, -5, 5, 5))
        g = QRadialGradient(QPointF(r.left() + 8, r.top() + 7), 24.0)
        g.setColorAt(0.0, QColor("#e5edff"))
        g.setColorAt(0.25, QColor("#a3bfff"))
        g.setColorAt(0.65, QColor("#6e64d8"))
        g.setColorAt(1.0, QColor("#292757"))
        p.setBrush(g)
        p.setPen(QPen(QColor(216, 230, 255, 140), 1.0))
        p.drawEllipse(r)
        p.setBrush(QColor(255, 255, 255, 150))
        p.setPen(Qt.NoPen)
        p.drawEllipse(QRectF(9.5, 8.0, 5.0, 3.0))
        p.end()


# --------------------------------------------------------------------------- controls
QSS = """
QWidget { color: #f4f3ff; }
QLabel { background: transparent; }
QPushButton { outline: none; }
QPushButton[kind="glass"] {
    color: #f0f4ff;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 rgba(72,70,130,238), stop:0.55 rgba(44,43,91,238), stop:1 rgba(24,23,53,240));
    border: 1px solid rgba(194, 208, 255, 62);
    border-radius: 21px;
    padding: 8px 22px;
    font-size: 14px;
    font-weight: 500;
}
QPushButton[kind="glass"]:hover {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 rgba(93,92,163,242), stop:0.55 rgba(60,58,120,240), stop:1 rgba(35,33,72,242));
    border: 1px solid rgba(170, 194, 255, 150);
}
QPushButton[kind="glass"]:pressed {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 rgba(32,30,66,240), stop:1 rgba(22,20,48,240));
}
QPushButton[kind="accent"] {
    color: #f8f9ff;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #b8a2ff, stop:0.48 #8f93ff, stop:1 #5f8ff0);
    border: 1px solid rgba(214, 228, 255, 145);
    border-radius: 21px;
    padding: 8px 24px;
    font-size: 14px;
    font-weight: 700;
}
QPushButton[kind="accent"]:hover {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #c6b9ff, stop:0.48 #9ba7ff, stop:1 #5a9bf5);
    border: 1px solid rgba(232, 240, 255, 195);
}
QPushButton[kind="accent"]:pressed {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #a99bff, stop:1 #4a7fdd);
}
QPushButton[kind="danger"] {
    color: #d9e3ff;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 rgba(68,55,125,238), stop:1 rgba(35,30,75,238));
    border: 1px solid rgba(176, 193, 255, 112);
    border-radius: 18px;
    padding: 5px 16px;
    font-size: 13px;
    font-weight: 600;
}
QPushButton[kind="danger"]:hover {
    background: rgba(83,71,152,242);
    border: 1px solid rgba(190, 208, 255, 175);
}
QPushButton[kind="ghost"] {
    color: #d9dffa;
    background: rgba(255, 255, 255, 9);
    border: 1px solid rgba(194, 210, 255, 32);
    border-radius: 17px;
    padding: 4px 12px;
    font-size: 12px;
}
QPushButton[kind="ghost"]:hover {
    background: rgba(125, 149, 255, 55);
    border: 1px solid rgba(166, 190, 255, 130);
}
QPushButton[kind="ghost"]:pressed { background: rgba(125, 149, 255, 90); }
QPushButton[round="true"] { padding: 0px; border-radius: 16px; }
QPushButton[small="true"] { border-radius: 18px; padding: 5px 15px; font-size: 13px; }
QPushButton:disabled { color: #777aa2; background: rgba(255,255,255,7); border: 1px solid rgba(194,210,255,20); }
QComboBox {
    color: #f4f3ff;
    background: rgba(18, 18, 42, 232);
    border: 1px solid rgba(182, 200, 255, 52);
    border-radius: 11px;
    padding: 7px 12px;
    min-height: 20px;
    font-size: 13px;
}
QComboBox:hover { border: 1px solid rgba(155, 180, 255, 155); }
QComboBox::drop-down { border: none; width: 26px; }
QComboBox::down-arrow { width: 0; height: 0; border-left: 4px solid transparent; border-right: 4px solid transparent; border-top: 5px solid #a8b7ff; }
QComboBox QAbstractItemView {
    color: #f4f3ff;
    background: #14152c;
    selection-background-color: #35366e;
    border: 1px solid #343766;
    outline: 0;
    padding: 4px;
}
QCheckBox { color: #cbd0f2; font-size: 13px; spacing: 8px; }
QCheckBox::indicator {
    width: 18px; height: 18px; border-radius: 6px;
    border: 1px solid rgba(182, 198, 255, 108);
    background: rgba(22, 21, 48, 232);
}
QCheckBox::indicator:hover { border: 1px solid #a8c2ff; }
QCheckBox::indicator:checked {
    background: qradialgradient(cx:0.5, cy:0.5, radius:0.5, fx:0.5, fy:0.5, stop:0 #e0ebff, stop:0.42 #9ab5ff, stop:1 #5f8ff0);
    border: 1px solid #dbe7ff;
}
QLineEdit {
    color: #f4f3ff;
    background: rgba(18, 18, 43, 235);
    border: 1px solid rgba(182, 200, 255, 52);
    border-radius: 17px;
    padding: 9px 14px;
    font-size: 14px;
    selection-background-color: #3b3d7e;
}
QLineEdit:focus { border: 1px solid #86c8ff; }
QScrollArea { background: transparent; border: none; }
QScrollBar:vertical { background: transparent; width: 8px; margin: 4px 0; }
QScrollBar::handle:vertical { background: rgba(147, 164, 255, 115); min-height: 28px; border-radius: 4px; }
QScrollBar::handle:vertical:hover { background: rgba(165, 186, 255, 190); }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QToolTip { color: #f4f3ff; background: #171830; border: 1px solid #3e4582; padding: 6px 8px; }
"""

QSS += ("\nQComboBox::down-arrow { image: url(" + (ROOT / "assets" / "chevron_down.png").as_posix()
        + "); width: 12px; height: 8px; }\n")


class GlowButton(QPushButton):
    def __init__(self, text: str, parent=None, *, kind: str = "glass", small: bool = False,
                 round_btn: bool = False) -> None:
        super().__init__(text, parent)
        self._kind = kind
        self._small = small
        self.setProperty("kind", kind)
        self.setProperty("small", "true" if small else "false")
        if round_btn:
            self.setProperty("round", "true")
            self.setFixedSize(32, 32)
        else:
            self.setFixedHeight(36 if small else 42)
            if small:
                self.setMinimumWidth(64)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)

    def set_kind(self, kind: str) -> None:
        if kind == self._kind:
            return
        self._kind = kind
        self.setProperty("kind", kind)
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def refresh_style(self) -> None:
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()


def _icon_button(text: str, tooltip: str, handler, parent=None) -> GlowButton:
    btn = GlowButton(text, parent, kind="ghost", round_btn=True)
    btn.setToolTip(tooltip)
    f = QFont("Segoe UI Symbol")
    f.setPixelSize(16)
    btn.setFont(f)
    btn.clicked.connect(handler)
    return btn


class LevelMeter(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedHeight(9)
        self._level = 0.0
        self._active = False

    def set_level(self, level: float, active: bool = False) -> None:
        self._level = max(0.0, min(1.0, float(level)))
        self._active = bool(active)
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 20))
        p.drawRoundedRect(rect, 4.5, 4.5)
        w = max(0.0, min(1.0, self._level)) * (self.width() - 1.0)
        if w > 0.5:
            g = QLinearGradient(0, 0, w, 0)
            g.setColorAt(0.0, QColor(96, 190, 255))
            g.setColorAt(0.6, QColor(155, 150, 255) if not self._active else QColor(210, 225, 255))
            g.setColorAt(1.0, QColor(224, 229, 255))
            p.setBrush(g)
            p.drawRoundedRect(QRectF(0.5, 0.5, max(3.0, w), self.height() - 1.0), 4.0, 4.0)
        p.end()


class ScreenPreview(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(182)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._pixmap: QPixmap | None = None
        self._marker = None  # (x, y, full_w, full_h)

    def set_pixmap(self, pixmap: QPixmap | None) -> None:
        self._pixmap = pixmap
        self.update()

    def set_marker(self, x=None, y=None, full_w=0, full_h=0) -> None:
        self._marker = None if x is None or not full_w or not full_h else (float(x), float(y), float(full_w), float(full_h))
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = 14.0
        path = _rounded_path(rect, radius)
        p.save()
        p.setClipPath(path)
        p.fillRect(self.rect(), QColor(12, 13, 29, 238))
        if self._pixmap is not None and not self._pixmap.isNull():
            scaled = self._pixmap.scaled(self.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
            px = (self.width() - scaled.width()) / 2.0
            py = (self.height() - scaled.height()) / 2.0
            p.drawPixmap(int(px), int(py), scaled)
            if self._marker is not None:
                mx, my, fw, fh = self._marker
                cx = px + scaled.width() * mx / fw
                cy = py + scaled.height() * my / fh
                c = QColor(152, 214, 255, 235)
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(c, 2.4))
                p.drawEllipse(QPointF(cx, cy), 7.0, 7.0)
        else:
            f = QFont(FONT)
            f.setPixelSize(12)
            p.setFont(f)
            p.setPen(QColor(DIM))
            p.drawText(self.rect(), Qt.AlignCenter, "尚未共享屏幕")
        p.restore()
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(170, 188, 255, 46), 1.0))
        p.drawPath(path)
        p.end()


class ChatView(QScrollArea):
    """Rounded chat bubbles; keeps the same event semantics as the Tk stable UI."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.viewport().setStyleSheet("background: transparent;")
        self._container = QWidget()
        self._container.setAttribute(Qt.WA_TranslucentBackground, True)
        self._container.setStyleSheet("background: transparent;")
        self._layout = QVBoxLayout(self._container)
        self._layout.setContentsMargins(4, 4, 10, 6)
        self._layout.setSpacing(10)
        self.setWidget(self._container)
        self._current_bubble = None
        self._current_text = ""
        self._messages = []
        self._bubbles = []
        self._measure_font = QFont(FONT)
        self._measure_font.setPixelSize(14)
        self.clear_chat()

    # --- internals
    def _insert(self, widget: QWidget) -> None:
        # stretch is always kept as the last item, keeping content pinned to the top
        self._layout.insertWidget(max(0, self._layout.count() - 1), widget)

    def _scroll_bottom(self) -> None:
        QTimer.singleShot(0, lambda: self.verticalScrollBar().setValue(self.verticalScrollBar().maximum()))

    def _clear_widgets(self) -> None:
        while self._layout.count():
            item = self._layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._current_bubble = None
        self._current_text = ""
        self._bubbles = []

    def clear_chat(self) -> None:
        self._clear_widgets()
        self._messages = []
        welcome = QWidget()
        welcome.setAttribute(Qt.WA_TranslucentBackground, True)
        lay = QVBoxLayout(welcome)
        lay.setContentsMargins(16, 30, 16, 16)
        lay.setSpacing(9)
        title = QLabel("开口就行，我在听。")
        title.setAlignment(Qt.AlignCenter)
        title.setStyleSheet("color:#f3f3ff; font-size:23px; font-weight:700; letter-spacing:1px;")
        sub = QLabel("浮光语音助手  ·  直接说话，随时打断")
        sub.setAlignment(Qt.AlignCenter)
        sub.setStyleSheet("color:#b6c3ff; font-size:12px; letter-spacing:1px;")
        hint = QLabel("点“开始对话”后直接说话；键盘、风扇等杂音会被 Silero VAD 过滤。\n"
                      "麦克风、屏幕共享、允许 AI 操作鼠标等低频功能都收在右下角的设置里。\n"
                      "点右下角 ⌨ 可弹出置顶的悬浮文字输入条，主窗口被遮挡也能继续打字。")
        hint.setAlignment(Qt.AlignCenter)
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#8e91b9; font-size:12px; line-height:1.5;")
        lay.addWidget(title)
        lay.addWidget(sub)
        lay.addSpacing(4)
        lay.addWidget(hint)
        self._insert(welcome)
        self._layout.addStretch(1)
        self._scroll_bottom()

    def _bubble_label(self, role: str, text: str = "") -> QLabel:
        lab = QLabel(text)
        lab.setWordWrap(True)
        lab.setTextFormat(Qt.PlainText)
        lab.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lab.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        if role == "assistant":
            lab.setMaximumWidth(590)
            lab.setStyleSheet(
                "background: qlineargradient(x1:0,y1:0,x2:0.4,y2:1, stop:0 rgba(37,35,72,235), stop:1 rgba(20,19,43,235));"
                " color:#eff0ff; border:1px solid rgba(190,207,255,40); border-radius:18px;"
                " border-bottom-left-radius:6px; padding:11px 15px; font-size:14px;"
            )
        else:
            lab.setMaximumWidth(500)
            lab.setStyleSheet(
                "background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 rgba(152,133,255,228), stop:1 rgba(78,143,237,228));"
                " color:#f8f9ff; border:1px solid rgba(210,226,255,100); border-radius:18px;"
                " border-bottom-right-radius:6px; padding:10px 15px; font-size:14px; font-weight:500;"
            )
        self._fit_bubble(lab, role, text)
        return lab

    def _fit_bubble(self, lab: QLabel, role: str, text: str) -> None:
        """Give the wrapped QLabel a natural bubble width (short text stays compact, long text uses the card)."""
        fm = QFontMetrics(self._measure_font)
        max_w = 590 if role == "assistant" else 500
        min_w = 188 if role == "assistant" else 96
        natural = fm.horizontalAdvance((text or " ").replace("\n", " "))
        lab.setFixedWidth(int(min(max_w, max(min_w, natural + 34))))

    def _add_row(self, role: str, text: str) -> QLabel:
        row = QWidget()
        row.setAttribute(Qt.WA_TranslucentBackground, True)
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lab = self._bubble_label(role, text)
        if role == "user":
            lay.addStretch(1)
            lay.addWidget(lab, 0, Qt.AlignRight | Qt.AlignTop)
        else:
            lay.addWidget(lab, 0, Qt.AlignLeft | Qt.AlignTop)
            lay.addStretch(1)
        self._insert(row)
        self._bubbles.append(lab)
        return lab

    # --- public API (similar to the Tk transcript helper)
    def add_user(self, text: str) -> None:
        self._add_row("user", text)
        self._messages.append(("user", text))
        self._scroll_bottom()

    def start_assistant(self, turn_id=None) -> QLabel:
        lab = self._add_row("assistant", "")
        self._current_bubble = lab
        self._current_text = ""
        self._scroll_bottom()
        return lab

    def add_delta(self, text: str) -> None:
        if self._current_bubble is None:
            self.start_assistant()
        self._current_text += text
        self._fit_bubble(self._current_bubble, "assistant", self._current_text)
        self._current_bubble.setText(self._current_text)
        if self._messages and self._messages[-1][0] == "assistant_stream":
            self._messages[-1] = ("assistant_stream", self._current_text)
        else:
            self._messages.append(("assistant_stream", self._current_text))
        self._scroll_bottom()

    def finish_assistant(self) -> None:
        if self._messages and self._messages[-1][0] == "assistant_stream":
            self._messages[-1] = ("assistant", self._messages[-1][1])
        self._current_bubble = None
        self._current_text = ""

    def add_system(self, text: str, kind: str = "system") -> None:
        lab = QLabel(text)
        lab.setWordWrap(True)
        lab.setAlignment(Qt.AlignCenter)
        lab.setMaximumWidth(720)
        if kind == "error":
            lab.setStyleSheet("color:#ffb3bf; background: rgba(90,25,48,150); border:1px solid rgba(255,150,180,90); border-radius:12px; padding:7px 12px; font-size:12px;")
        elif kind == "action":
            lab.setStyleSheet("color:#b6d3ff; font-size:12px; padding:2px 8px;")
        else:
            lab.setStyleSheet("color:#8e91b9; font-size:12px; padding:2px 8px;")
        wrapper = QWidget()
        wrapper.setAttribute(Qt.WA_TranslucentBackground, True)
        lay = QHBoxLayout(wrapper)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addStretch(1)
        lay.addWidget(lab)
        lay.addStretch(1)
        self._insert(wrapper)
        self._messages.append(("system", text))
        self._scroll_bottom()

    def mark_interrupted(self) -> None:
        self.add_system("（已被你打断）")
        self.finish_assistant()

    def text(self) -> str:
        return "\n".join(t for _, t in self._messages)


# --------------------------------------------------------------------------- AI cursor overlay
class AiCursorOverlay(QWidget):
    """Per-pixel translucent, click-through topmost overlay drawing the same small AI pointer."""

    def __init__(self) -> None:
        flags = (Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                 | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        super().__init__(None, flags)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        screen = QGuiApplication.primaryScreen()
        geo = screen.virtualGeometry()
        self._origin = (geo.x(), geo.y())
        self.setGeometry(geo)
        self._x = 0
        self._y = 0
        self._has_pos = False
        self._pulse = 0.0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self.hide()

    def _tick(self) -> None:
        if self._pulse > 0.03:
            self._pulse = max(0.0, self._pulse - 0.075)
            self.update()
        else:
            self._pulse = 0.0
            self._timer.stop()
            self.update()

    def show_overlay(self) -> None:
        if not self.isVisible():
            self.show()
        self.raise_()

    def hide_overlay(self) -> None:
        self._has_pos = False
        self._pulse = 0.0
        self._timer.stop()
        self.hide()

    def reset_position(self) -> None:
        self._has_pos = False
        self.update()

    def move_to(self, gx: int, gy: int, pulse: bool = False) -> None:
        self._x = int(gx) - self._origin[0]
        self._y = int(gy) - self._origin[1]
        self._has_pos = True
        if pulse:
            self._pulse = 1.0
            self._timer.start(33)
        self.update()

    def paintEvent(self, _event) -> None:
        if not self._has_pos:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        x, y = self._x, self._y
        if self._pulse > 0.0:
            c = QColor(255, 196, 112, int(210 * self._pulse))
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(c, 2.2))
            p.drawEllipse(QPointF(x, y), 14.0, 14.0)
        pts = [QPointF(x, y), QPointF(x, y + 24), QPointF(x + 6.5, y + 18.5),
               QPointF(x + 11, y + 28), QPointF(x + 15, y + 26),
               QPointF(x + 10.5, y + 16.5), QPointF(x + 19, y + 16.5)]
        path = QPainterPath()
        path.moveTo(pts[0])
        for pt in pts[1:]:
            path.lineTo(pt)
        path.closeSubpath()
        g = QLinearGradient(x, y, x + 8, y + 28)
        g.setColorAt(0.0, QColor("#ffe5a4"))
        g.setColorAt(0.55, QColor("#ffd27a"))
        g.setColorAt(1.0, QColor("#ffb25c"))
        p.setBrush(g)
        p.setPen(QPen(QColor("#11233a"), 1.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(path)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 140), 1.1, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawLine(QPointF(x + 2.8, y + 5.0), QPointF(x + 2.8, y + 18.0))
        # small "AI" pill
        p.setBrush(QColor("#ffd27a"))
        p.setPen(QPen(QColor("#11233a"), 1.1))
        p.drawRoundedRect(QRectF(x + 21, y + 9, 32, 20), 4.0, 4.0)
        f = QFont(FONT)
        f.setPixelSize(11)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor("#241600"))
        p.drawText(QRectF(x + 21, y + 9, 32, 20), Qt.AlignCenter, "AI")
        p.end()


# --------------------------------------------------------------------------- settings
class FloatingInputWindow(QWidget):
    """Always-on-top mini text-entry window that survives the main window being covered/minimized."""

    visibilityChanged = Signal(bool)

    def __init__(self, app: "SkyDiveWindow") -> None:
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.app = app
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setWindowTitle("SkyDive 文字输入")
        self.setWindowIcon(QIcon(str(ROOT / "assets" / "skydive.ico")))
        self.setFixedSize(560, 128)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        self.stage = StageFrame()
        outer.addWidget(self.stage)
        lay = QVBoxLayout(self.stage)
        lay.setContentsMargins(14, 8, 14, 10)
        lay.setSpacing(5)

        self._top = QWidget()
        self._top.setAttribute(Qt.WA_TranslucentBackground, True)
        top = QHBoxLayout(self._top)
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(7)
        top.addWidget(OrbMark())
        title = QLabel("文字输入")
        title.setStyleSheet("color:#eef0ff; font-size:13px; font-weight:700;")
        top.addWidget(title)
        self.hint_label = QLabel("Ctrl+Alt+Space 呼出/暂停 · Enter 发送 · Esc 收起")
        self.hint_label.setStyleSheet("color:#8c90bb; font-size:11px;")
        top.addWidget(self.hint_label)
        top.addStretch(1)
        self.close_btn = _icon_button("✕", "收起文字输入", self.hide)
        top.addWidget(self.close_btn)
        lay.addWidget(self._top)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("输入文字，Enter 发送…")
        self.edit.setMinimumHeight(38)
        self.edit.returnPressed.connect(self.send)
        self.edit.installEventFilter(self)
        self.edit.textEdited.connect(self._on_user_edited)
        row.addWidget(self.edit, 1)
        self.send_btn = GlowButton("发送", kind="accent", small=True)
        self.send_btn.setFixedWidth(84)
        self.send_btn.setFocusPolicy(Qt.NoFocus)
        self.send_btn.clicked.connect(self.send)
        row.addWidget(self.send_btn)
        lay.addLayout(row)
        self.stage.installEventFilter(self)
        self._top.installEventFilter(self)
        self._sending = False
        self.hide()

    def eventFilter(self, obj, event) -> bool:
        if obj is self.edit and event.type() == QEvent.Type.FocusIn:
            self.app.pause_ai_for_user_input(force=True)
            return False
        if obj is self.edit and event.type() == QEvent.Type.FocusOut and not self._sending:
            self.app.resume_ai_for_user_input()
            return False
        if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.LeftButton:
            if obj is self.stage or obj is self._top:
                wh = self.windowHandle()
                if wh is not None:
                    wh.startSystemMove()
                return True
        if obj is self.edit and event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key_Escape:
            self.hide()
            return True
        return super().eventFilter(obj, event)

    def _on_user_edited(self, _text: str) -> None:
        # Typing pauses the AI temporarily; hiding without sending resumes the same task.
        self.app.pause_ai_for_user_input(force=True)

    def send(self) -> None:
        text = self.edit.text().strip()
        if not text:
            return
        self._sending = True
        self.edit.clear()
        try:
            self.app.submit_text(text)
        finally:
            self._sending = False
        # User-requested: a submitted text command closes the floating box. The typed
        # command replaces any paused task; if the user instead hides without sending,
        # hideEvent/FocusOut resumes the original task.
        self.hide()

    def set_hotkey_hint(self, accelerator: str) -> None:
        key = (accelerator or "Ctrl+Alt+Space").strip() or "未设置"
        self.hint_label.setText(f"{key} 呼出/暂停 · Enter 发送 · Esc 收起")

    def _place(self) -> None:
        geo = QGuiApplication.primaryScreen().availableGeometry()
        self.move(geo.x() + (geo.width() - self.width()) // 2, geo.bottom() - self.height() - 22)

    def show_floating(self) -> None:
        self.app.pause_ai_for_user_input(force=True)
        self._place()
        self.show()
        self.raise_()
        self.activateWindow()
        try:
            import ctypes
            hwnd = int(self.winId())
            user32 = ctypes.windll.user32
            user32.ShowWindow(hwnd, 5)  # SW_SHOW
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        except Exception:
            pass
        self.edit.setFocus(Qt.OtherFocusReason)

    def toggle(self) -> None:
        if self.isVisible():
            self.hide()
        else:
            self.show_floating()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.visibilityChanged.emit(True)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        if not self._sending:
            self.app.resume_ai_for_user_input()
        self.visibilityChanged.emit(False)


class ApiSettingsWindow(QWidget):
    """In-app DeepSeek API configuration (saved locally to ignored data/api_config.json)."""

    test_finished = Signal(bool, str)

    def __init__(self, app: "SkyDiveWindow") -> None:
        super().__init__(None, Qt.FramelessWindowHint | Qt.Window)
        self.app = app
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setWindowTitle("SkyDive API 设置")
        self.setWindowIcon(QIcon(str(ROOT / "assets" / "skydive.ico")))
        self.setFixedSize(620, 470)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 14)
        self.stage = StageFrame()
        outer.addWidget(self.stage)
        root = QVBoxLayout(self.stage)
        root.setContentsMargins(22, 16, 22, 18)
        root.setSpacing(10)

        head = QHBoxLayout()
        title = QLabel("✦ API 设置")
        title.setStyleSheet("color:#f4f3ff; font-size:19px; font-weight:700;")
        head.addWidget(title)
        head.addSpacing(8)
        subtitle = QLabel("DeepSeek")
        subtitle.setStyleSheet("color:#b6c3ff; font-size:11px; padding:3px 9px; background: rgba(142,133,255,28); border:1px solid rgba(170,195,255,52); border-radius:10px;")
        head.addWidget(subtitle)
        head.addStretch(1)
        head.addWidget(_icon_button("✕", "关闭 API 设置", self.hide))
        root.addLayout(head)

        intro = QLabel("首次使用请填写自己的 DeepSeek API Key。保存后下一轮对话立即生效，无需重启。密钥只写入本机 data/api_config.json（已被 .gitignore 忽略，不会提交到 GitHub）。")
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#aeb4dd; font-size:12px; line-height:1.5;")
        root.addWidget(intro)

        form = QFormLayout()
        form.setContentsMargins(0, 4, 0, 0)
        form.setSpacing(10)
        form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.Password)
        self.key_edit.setPlaceholderText("sk-...")
        self.key_edit.setClearButtonEnabled(False)
        key_row = QHBoxLayout()
        key_row.setSpacing(8)
        key_row.addWidget(self.key_edit, 1)
        self.show_key_chk = QCheckBox("显示")
        self.show_key_chk.toggled.connect(self._toggle_key_visibility)
        key_row.addWidget(self.show_key_chk)
        key_wrap = QWidget()
        key_wrap.setAttribute(Qt.WA_TranslucentBackground, True)
        key_wrap.setLayout(key_row)
        key_lbl = QLabel("API Key")
        key_lbl.setStyleSheet("color:#cbd0f2; font-size:13px;")
        form.addRow(key_lbl, key_wrap)

        self.base_edit = QLineEdit()
        self.base_edit.setPlaceholderText("https://api.deepseek.com")
        base_lbl = QLabel("Base URL")
        base_lbl.setStyleSheet("color:#cbd0f2; font-size:13px;")
        form.addRow(base_lbl, self.base_edit)

        self.model_edit = QLineEdit()
        self.model_edit.setPlaceholderText("deepseek-flash")
        model_lbl = QLabel("模型")
        model_lbl.setStyleSheet("color:#cbd0f2; font-size:13px;")
        form.addRow(model_lbl, self.model_edit)
        root.addLayout(form)

        hint = QLabel("默认模型 deepseek-flash（支持实时视觉/计算机操作）。若你的账号模型名不同，请按 DeepSeek 平台文档填写（例如 deepseek-chat）。Base URL 通常保持 https://api.deepseek.com。")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#8e91b9; font-size:11px; line-height:1.5;")
        root.addWidget(hint)
        root.addStretch(1)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color:#9aa0cb; font-size:11px;")
        root.addWidget(self.status_label)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.test_btn = GlowButton("测试连接", kind="glass", small=True)
        self.test_btn.clicked.connect(self.test_connection)
        self.save_btn = GlowButton("保存并应用", kind="accent", small=True)
        self.save_btn.clicked.connect(self.save)
        actions.addWidget(self.test_btn)
        actions.addWidget(self.save_btn)
        actions.addStretch(1)
        note = QLabel("保存成功后自动关闭 · 支持环境变量 .env 作为后备")
        note.setStyleSheet("color:#7f83ad; font-size:11px;")
        actions.addWidget(note)
        root.addLayout(actions)

        self.stage.installEventFilter(self)
        self.test_finished.connect(self._on_test_finished)
        self.load_values()

    def eventFilter(self, obj, event) -> bool:
        if obj is self.stage and event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.LeftButton:
            if event.position().y() <= 62:
                wh = self.windowHandle()
                if wh is not None:
                    wh.startSystemMove()
                return True
        return super().eventFilter(obj, event)

    def load_values(self) -> None:
        from app.config import get_api_config
        cfg = get_api_config()
        self.key_edit.setText(cfg.get("api_key", ""))
        self.base_edit.setText(cfg.get("base_url", ""))
        self.model_edit.setText(cfg.get("model", ""))
        self.show_key_chk.setChecked(False)
        self.status_label.setStyleSheet("color:#9aa0cb; font-size:11px;")
        self.status_label.setText("密钥输入框可能显示来自 .env 的现有配置；保存后会写入本机 data/api_config.json 并覆盖旧保存值。")

    def _toggle_key_visibility(self, checked: bool) -> None:
        self.key_edit.setEchoMode(QLineEdit.Normal if checked else QLineEdit.Password)

    def _fields(self) -> tuple[str, str, str]:
        from app.config import DEFAULT_DEEPSEEK_MODEL
        key = self.key_edit.text().strip()
        base = self.base_edit.text().strip().rstrip("/")
        model = self.model_edit.text().strip() or DEFAULT_DEEPSEEK_MODEL
        if not key:
            raise ValueError("请填写 DeepSeek API Key。")
        if any(ch.isspace() for ch in key):
            raise ValueError("DeepSeek API Key 不能包含空白字符。")
        if len(key) < 8:
            raise ValueError("DeepSeek API Key 看起来过短。")
        if not (base.startswith("https://") or base.startswith("http://")):
            raise ValueError("Base URL 必须以 https:// 或 http:// 开头。")
        return key, base, model

    def _set_status(self, text: str, error: bool = False) -> None:
        self.status_label.setText(text)
        self.status_label.setStyleSheet(
            f"color:{'#ffb3bf' if error else '#b7c5ff'}; font-size:11px;"
        )

    def save(self) -> None:
        from app.config import save_api_config
        try:
            key, base, model = self._fields()
            cfg = save_api_config(key, base, model)
        except Exception as exc:
            self._set_status("保存失败：" + str(exc), error=True)
            return
        self.app.info["model"] = cfg["model"]
        self.app._update_metrics_text()
        self._set_status("已保存并立即生效：模型 " + cfg["model"] + "。密钥保存在本机 data/api_config.json，不会进入 Git。")
        self.app.show_toast("API 设置已保存并生效，下一轮对话即可使用。", 2400)
        # User-requested: clicking save/apply means setup is done; close this window.
        self.hide()

    def test_connection(self) -> None:
        try:
            key, base, _ = self._fields()
        except Exception as exc:
            self._set_status(str(exc), error=True)
            return
        self._set_status("正在测试连接…")
        self.test_btn.setEnabled(False)
        self.save_btn.setEnabled(False)
        url = base.rstrip("/") + "/models"

        def work() -> None:
            try:
                import httpx
                r = httpx.get(url, headers={"Authorization": f"Bearer {key}"},
                              timeout=httpx.Timeout(12.0, connect=8.0), follow_redirects=True)
                if r.status_code == 200:
                    self.test_finished.emit(True, "连接成功（HTTP 200）：API Key 和 Base URL 可用。")
                else:
                    detail = r.text[:180].replace("\n", " ")
                    self.test_finished.emit(False, f"连接失败：HTTP {r.status_code} {detail}")
            except Exception as exc:
                self.test_finished.emit(False, f"连接失败：{type(exc).__name__}: {str(exc)[:180]}")

        threading.Thread(target=work, name="skydive-api-test", daemon=True).start()

    def _on_test_finished(self, ok: bool, message: str) -> None:
        self.test_btn.setEnabled(True)
        self.save_btn.setEnabled(True)
        self._set_status(message, error=not ok)


class SkillsWindow(QWidget):
    """Install / enable / remove local SKILL.md skill packages."""

    def __init__(self, app: "SkyDiveWindow") -> None:
        super().__init__(None, Qt.FramelessWindowHint | Qt.Window)
        self.app = app
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setWindowTitle("SkyDive 技能管理")
        self.setWindowIcon(QIcon(str(ROOT / "assets" / "skydive.ico")))
        self.setFixedSize(780, 610)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 14)
        self.stage = StageFrame()
        outer.addWidget(self.stage)
        root = QVBoxLayout(self.stage)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(9)

        head = QHBoxLayout()
        title = QLabel("✦ 技能 Skills")
        title.setStyleSheet("color:#f3f4ff; font-size:19px; font-weight:700;")
        subtitle = QLabel("安装后下一轮立即生效 · 本地 SKILL.md 技能包")
        subtitle.setStyleSheet("color:#9ea3d0; font-size:11px;")
        head.addWidget(title)
        head.addSpacing(8)
        head.addWidget(subtitle)
        head.addStretch(1)
        head.addWidget(_icon_button("✕", "关闭技能管理", self.hide))
        root.addLayout(head)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.install_zip_btn = GlowButton("安装 ZIP…", kind="accent", small=True)
        self.install_zip_btn.clicked.connect(self.install_zip)
        self.install_folder_btn = GlowButton("安装文件夹…", kind="glass", small=True)
        self.install_folder_btn.clicked.connect(self.install_folder)
        self.refresh_btn = GlowButton("刷新", kind="ghost", small=True)
        self.refresh_btn.clicked.connect(self.refresh)
        actions.addWidget(self.install_zip_btn)
        actions.addWidget(self.install_folder_btn)
        actions.addWidget(self.refresh_btn)
        actions.addStretch(1)
        self.count_label = QLabel("已安装 0 个 · 0 个启用")
        self.count_label.setStyleSheet("color:#b8bce4; font-size:12px;")
        actions.addWidget(self.count_label)
        root.addLayout(actions)

        hint = QLabel("技能是一个带 SKILL.md 的文件夹或 ZIP（可附带参考文件）。安装后 AI 遇到匹配任务会先读取技能说明再执行；技能只是参考资料，不会自动运行其中程序，也不能绕过你的权限与确认。")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#8e91b9; font-size:11px; line-height:1.45;")
        root.addWidget(hint)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.scroll.viewport().setStyleSheet("background: transparent;")
        self._container = QWidget()
        self._container.setAttribute(Qt.WA_TranslucentBackground, True)
        self._container.setStyleSheet("background: transparent;")
        self._layout = QVBoxLayout(self._container)
        self._layout.setContentsMargins(0, 2, 8, 2)
        self._layout.setSpacing(8)
        self._layout.setAlignment(Qt.AlignTop)
        self.scroll.setWidget(self._container)
        root.addWidget(self.scroll, 1)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color:#a9b3e8; font-size:11px; padding: 0 2px;")
        root.addWidget(self.status_label)
        self.stage.installEventFilter(self)
        self.refresh()

    def eventFilter(self, obj, event) -> bool:
        if obj is self.stage and event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.LeftButton:
            if event.position().y() <= 62:
                wh = self.windowHandle()
                if wh is not None:
                    wh.startSystemMove()
                return True
        return super().eventFilter(obj, event)

    def _set_status(self, text: str, error: bool = False) -> None:
        self.status_label.setText(text)
        self.status_label.setStyleSheet(
            "color:#ffb3bf; font-size:11px; padding: 0 2px;" if error else "color:#b7c5ff; font-size:11px; padding: 0 2px;"
        )

    def refresh(self) -> None:
        from app.skills import list_skills

        while self._layout.count():
            item = self._layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.deleteLater()
        all_skills = list_skills(include_disabled=True)
        enabled = sum(1 for s in all_skills if s.get("enabled", True))
        self.count_label.setText(f"已安装 {len(all_skills)} 个 · {enabled} 个启用")
        if not all_skills:
            empty = QLabel("还没有安装技能\n点上方“安装 ZIP…”或“安装文件夹…”\n选择一个包含 SKILL.md 的技能包")
            empty.setAlignment(Qt.AlignCenter)
            empty.setStyleSheet("color:#8e91b9; font-size:13px; line-height:1.7; padding: 80px 20px;")
            self._layout.addWidget(empty)
            return
        for skill in all_skills:
            self._add_card(skill)

    def _add_card(self, skill: dict) -> None:
        card = GlassPanel(radius=18, glow_alpha=32)
        lay = QHBoxLayout(card)
        lay.setContentsMargins(14, 10, 12, 10)
        lay.setSpacing(10)
        left = QVBoxLayout()
        left.setSpacing(3)
        name = QLabel(str(skill.get("name") or skill["id"]))
        name.setStyleSheet("color:#f2f3ff; font-size:14px; font-weight:700;")
        desc = QLabel(str(skill.get("description") or "无描述"))
        desc.setWordWrap(True)
        desc.setStyleSheet("color:#b4b9e2; font-size:12px;")
        files = skill.get("files") or []
        meta = f"id: {skill['id']}" + (f" · {len(files)} 个参考文件" if files else "")
        meta_lbl = QLabel(meta)
        meta_lbl.setStyleSheet("color:#7f83ad; font-size:11px;")
        left.addWidget(name)
        left.addWidget(desc)
        left.addWidget(meta_lbl)
        lay.addLayout(left, 1)

        side = QHBoxLayout()
        side.setSpacing(7)
        chk = QCheckBox("启用")
        chk.setChecked(bool(skill.get("enabled", True)))
        chk.toggled.connect(lambda checked, sid=skill["id"]: self._toggle(sid, checked))
        side.addWidget(chk)
        view_btn = GlowButton("查看", kind="ghost", small=True)
        view_btn.setFixedWidth(58)
        view_btn.clicked.connect(lambda _=False, sid=skill["id"]: self._view(sid))
        side.addWidget(view_btn)
        remove_btn = GlowButton("卸载", kind="danger", small=True)
        remove_btn.setFixedWidth(62)
        remove_btn.clicked.connect(lambda _=False, sid=skill["id"], nm=skill["name"]: self._remove(sid, nm))
        side.addWidget(remove_btn)
        lay.addLayout(side)
        self._layout.addWidget(card)

    def _update_count(self) -> None:
        from app.skills import list_skills

        all_skills = list_skills(include_disabled=True)
        enabled = sum(1 for s in all_skills if s.get("enabled", True))
        self.count_label.setText(f"已安装 {len(all_skills)} 个 · {enabled} 个启用")

    def _confirm_overwrite(self, exc: Exception) -> bool:
        reply = QMessageBox.question(
            self, "覆盖已安装技能", f"{exc}\n\n是否用新包覆盖已安装的版本？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        return reply == QMessageBox.Yes

    def install_zip(self) -> None:
        from app.skills import SkillError, SkillExistsError, install_from_zip

        path, _ = QFileDialog.getOpenFileName(self, "选择技能 ZIP 包", str(Path.home()), "技能压缩包 (*.zip)")
        if not path:
            return
        overwrite = False
        try:
            try:
                result = install_from_zip(path, overwrite=False)
            except SkillExistsError as exc:
                if not self._confirm_overwrite(exc):
                    return
                overwrite = True
                result = install_from_zip(path, overwrite=True)
        except SkillError as exc:
            self._set_status(f"安装失败：{exc}", error=True)
            QMessageBox.warning(self, "安装失败", str(exc))
            return
        except Exception as exc:
            self._set_status(f"安装失败：{type(exc).__name__}: {exc}", error=True)
            QMessageBox.warning(self, "安装失败", f"{type(exc).__name__}: {exc}")
            return
        self.refresh()
        self._set_status(("已覆盖安装：" if overwrite else "已安装：") + result["name"] + "（下一轮对话生效）")

    def install_folder(self) -> None:
        from app.skills import SkillError, SkillExistsError, install_from_folder

        folder = QFileDialog.getExistingDirectory(self, "选择包含 SKILL.md 的技能文件夹", str(Path.home()))
        if not folder:
            return
        overwrite = False
        try:
            try:
                result = install_from_folder(folder, overwrite=False)
            except SkillExistsError as exc:
                if not self._confirm_overwrite(exc):
                    return
                overwrite = True
                result = install_from_folder(folder, overwrite=True)
        except SkillError as exc:
            self._set_status(f"安装失败：{exc}", error=True)
            QMessageBox.warning(self, "安装失败", str(exc))
            return
        except Exception as exc:
            self._set_status(f"安装失败：{type(exc).__name__}: {exc}", error=True)
            QMessageBox.warning(self, "安装失败", f"{type(exc).__name__}: {exc}")
            return
        self.refresh()
        self._set_status(("已覆盖安装：" if overwrite else "已安装：") + result["name"] + "（下一轮对话生效）")

    def _toggle(self, skill_id: str, checked: bool) -> None:
        from app.skills import set_skill_enabled

        set_skill_enabled(skill_id, checked)
        self._update_count()
        self._set_status(("已启用：" if checked else "已停用：") + skill_id + "（下一轮对话生效）")

    def _view(self, skill_id: str) -> None:
        from app.skills import list_skills

        for skill in list_skills(include_disabled=True):
            if skill["id"] == skill_id:
                path = Path(skill["path"]) / "SKILL.md"
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
                self._set_status("已用系统程序打开 SKILL.md 预览")
                return

    def _remove(self, skill_id: str, name: str) -> None:
        from app.skills import remove_skill

        reply = QMessageBox.question(
            self, "卸载技能", f"确定卸载“{name}”吗？\n技能文件夹 {skill_id} 将从 data/skills 删除。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        ok = remove_skill(skill_id)
        self.refresh()
        self._set_status(("已卸载：" + name) if ok else "卸载失败：未找到技能目录", error=not ok)


class FloatingTranscriptWindow(QWidget):
    """Polished one-line live caption: one latest message only, auto-hides after speech."""

    visibilityChanged = Signal(bool)
    USER_PILL = ("background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 rgba(17,62,104,238),"
                 " stop:1 rgba(32,88,130,228)); border:1px solid rgba(102,207,255,105); border-radius:15px;")
    AI_PILL = ("background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 rgba(55,38,104,240),"
               " stop:1 rgba(96,64,153,230)); border:1px solid rgba(202,179,255,110); border-radius:15px;")
    MUTED_PILL = ("background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 rgba(55,59,82,220),"
                  " stop:1 rgba(73,78,103,200)); border:1px solid rgba(147,156,192,70); border-radius:15px;")
    BADGE_STYLES = {
        "user": "background: rgba(126,215,255,235); color:#062437; border-radius:9px; font-weight:700;",
        "ai": "background: rgba(205,186,255,235); color:#1c1239; border-radius:9px; font-weight:700;",
        "muted": "background: rgba(152,158,184,200); color:#1c2130; border-radius:9px; font-weight:700;",
    }
    TEXT_COLORS = {"user": "#d9f5ff", "ai": "#f5edff", "muted": "#c3c8df"}
    MIN_WIDTH = 300
    MAX_WIDTH = 760
    HEIGHT = 56
    CHROME_WIDTH = 108
    EDGE_PAD = 22

    def __init__(self, app: "SkyDiveWindow") -> None:
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.app = app
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setWindowFlag(Qt.WindowDoesNotAcceptFocus, True)
        self.setWindowTitle("SkyDive 实时字幕")
        self.setWindowIcon(QIcon(str(ROOT / "assets" / "skydive.ico")))
        self.setFixedHeight(self.HEIGHT)
        self.setFixedWidth(self.MIN_WIDTH)
        self._message = ""
        self._role = "user"  # user / ai / muted
        self._assistant_turn_id = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(5, 5, 5, 5)
        self.stage = StageFrame()
        outer.addWidget(self.stage)
        self.pill = QFrame()
        self.pill.setObjectName("captionPill")
        pill_layout = QVBoxLayout(self.stage)
        pill_layout.setContentsMargins(3, 3, 3, 3)
        pill_layout.addWidget(self.pill)
        row = QHBoxLayout(self.pill)
        row.setContentsMargins(12, 3, 16, 3)
        row.setSpacing(10)
        self.badge = QLabel("你")
        self.badge.setAlignment(Qt.AlignCenter)
        self.badge.setFixedSize(32, 24)
        badge_font = QFont(FONT)
        badge_font.setPixelSize(11)
        badge_font.setWeight(QFont.DemiBold)
        self.badge.setFont(badge_font)
        row.addWidget(self.badge)
        self.message_label = QLabel("")
        self.message_label.setWordWrap(False)
        self.message_label.setTextFormat(Qt.PlainText)
        self.message_label.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        self.message_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        msg_font = QFont(FONT)
        msg_font.setPixelSize(13)
        msg_font.setWeight(QFont.Medium)
        self.message_label.setFont(msg_font)
        row.addWidget(self.message_label, 1)
        # small decorative accent at the far right (pure paint, keeps the single-line look)
        self.accent = QLabel("●")
        self.accent.setAlignment(Qt.AlignCenter)
        self.accent.setFixedWidth(12)
        accent_font = QFont(FONT)
        accent_font.setPixelSize(9)
        self.accent.setFont(accent_font)
        row.addWidget(self.accent)
        self._text_width = self.width() - self.CHROME_WIDTH
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._maybe_hide)
        self._render()
        self.hide()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            wh = self.windowHandle()
            if wh is not None:
                wh.startSystemMove()
                event.accept()
                return
        super().mousePressEvent(event)

    def _render(self) -> None:
        role = self._role if self._role in ("user", "ai", "muted") else "user"
        text = self._message.strip()
        if role == "ai":
            self.pill.setStyleSheet(self.AI_PILL)
            self.badge.setText("AI")
            self.badge.setStyleSheet(self.BADGE_STYLES["ai"])
            self.accent.setStyleSheet("color:#c3adff; background:transparent; border:none;")
        elif role == "muted":
            self.pill.setStyleSheet(self.MUTED_PILL)
            self.badge.setText("忽略")
            self.badge.setStyleSheet(self.BADGE_STYLES["muted"])
            self.accent.setStyleSheet("color:#8f95b3; background:transparent; border:none;")
        else:
            self.pill.setStyleSheet(self.USER_PILL)
            self.badge.setText("你")
            self.badge.setStyleSheet(self.BADGE_STYLES["user"])
            self.accent.setStyleSheet("color:#8fdcff; background:transparent; border:none;")
        self.message_label.setStyleSheet(
            f"color:{self.TEXT_COLORS[role]}; background:transparent; border:none; padding:0px;"
        )
        fm = QFontMetrics(self.message_label.font())
        self._fit_width_to_text(text, fm)
        shown = fm.elidedText(text, Qt.ElideRight, max(20, int(self._text_width)))
        self.message_label.setText(shown)
        self.setToolTip(text)
        self._reposition()

    def _fit_width_to_text(self, text: str, fm: QFontMetrics) -> None:
        """Shrink/grow the bar to the current message (short messages = shorter bar)."""
        geo = QGuiApplication.primaryScreen().availableGeometry()
        max_width = max(self.MIN_WIDTH, min(self.MAX_WIDTH, geo.width() - 2 * self.EDGE_PAD))
        natural = fm.horizontalAdvance(text)
        width = max(self.MIN_WIDTH, min(max_width, natural + self.CHROME_WIDTH + 8))
        if width != self.width():
            self.setFixedWidth(width)
        self._text_width = self.width() - self.CHROME_WIDTH

    def _reposition(self) -> None:
        """Place per user setting; stack above the floating input when both would overlap."""
        geo = QGuiApplication.primaryScreen().availableGeometry()
        w, h = self.width(), self.height()
        mode = getattr(self.app, "caption_position", "bottom_center")
        if mode == "top_center":
            x = geo.x() + (geo.width() - w) // 2
            y = geo.y() + 56
        elif mode == "top_right":
            x = geo.right() - w - self.EDGE_PAD
            y = geo.y() + 78
        elif mode == "bottom_right":
            x = geo.right() - w - self.EDGE_PAD
            y = geo.bottom() - h - self.EDGE_PAD
        else:  # bottom_center (default)
            x = geo.x() + (geo.width() - w) // 2
            y = geo.bottom() - h - self.EDGE_PAD
        x = max(geo.x() + 12, min(x, geo.right() - w - 12))
        # The text input floats at bottom-center. When both are visible and would
        # overlap, place the caption directly above the input box with a small gap.
        input_window = getattr(self.app, "input_window", None)
        if input_window is not None and input_window.isVisible():
            ix, iy, iw, ih = input_window.x(), input_window.y(), input_window.width(), input_window.height()
            gap = 8
            if (x < ix + iw + gap and x + w + gap > ix
                    and y < iy + ih + gap and y + h + gap > iy):
                y = iy - h - gap
                if y < geo.y() + 8:
                    y = min(geo.bottom() - h - 8, iy + ih + gap)
        self.move(int(x), int(y))

    def reposition(self) -> None:
        self._reposition()

    def schedule_hide(self, delay_ms: int = 700) -> None:
        """Hide after the reply finishes, unless new speech/AI activity arrives."""
        self._hide_timer.start(max(100, int(delay_ms)))

    def _maybe_hide(self) -> None:
        if not self.isVisible():
            return
        if (getattr(self.app, "speech_active", False)
                or getattr(self.app, "ui_state", "idle") in ("capturing", "thinking", "speaking")):
            self._hide_timer.start(500)
            return
        self.hide()

    def clear_transcript(self) -> None:
        self._message = ""
        self._role = "user"
        self._assistant_turn_id = None
        self._render()

    def on_event(self, ev: dict) -> None:
        """Only the newest message is shown; every new utterance or reply replaces it."""
        t = ev.get("type")
        try:
            if t == "speech_started":
                self._role = "user"
                self._message = "正在听…"
                self._assistant_turn_id = None
            elif t == "asr_partial":
                text = str(ev.get("text") or "").strip()
                self._role = "user"
                self._message = text or "正在识别…"
            elif t == "asr_final":
                text = str(ev.get("text") or "").strip()
                self._role = "user" if text else "muted"
                self._message = text or "（没有听清）"
            elif t == "utterance_ignored":
                heard = str(ev.get("text") or "").strip()
                self._role = "muted"
                if ev.get("reason") == "not_addressed":
                    self._message = "已忽略背景语音：" + (heard or "（听不清）")
                else:
                    self._message = "未命中唤醒词，已忽略：" + (heard or "（没有听清）")
                self._assistant_turn_id = None
            elif t == "user_text":
                self._role = "user"
                self._message = str(ev.get("text") or "").strip()
                self._assistant_turn_id = None
            elif t == "assistant_delta":
                tid = ev.get("turn_id")
                if tid in getattr(self.app, "dead_turns", set()):
                    return
                delta = str(ev.get("text") or "")
                if self._role != "ai" or tid != self._assistant_turn_id:
                    self._role = "ai"
                    self._message = ""
                    self._assistant_turn_id = tid
                self._message += delta
            elif t == "turn_cancelled":
                if self._role == "ai" and self._message:
                    self._message += "（已打断）"
                self._assistant_turn_id = None
            elif t == "reset_done":
                self.clear_transcript()
            else:
                return
            self._render()
        except Exception:
            pass  # live captions must never break the main UI/event pipeline

    def show_window(self) -> None:
        self._hide_timer.stop()
        self._reposition()
        self.show()
        self.raise_()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.visibilityChanged.emit(True)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.visibilityChanged.emit(False)


class HotkeyEdit(QLineEdit):
    """Read-only shortcut field that records the next non-modifier key combination."""

    captured = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setReadOnly(True)
        self.setAlignment(Qt.AlignCenter)
        self.setPlaceholderText("点击后按下快捷键…")
        self.setMinimumHeight(32)
        self.setStyleSheet(
            "QLineEdit { color:#f1eeff; background: rgba(255,255,255,14); border:1px solid rgba(165,180,255,62);"
            " border-radius:10px; padding:4px 8px; font-size:12px; selection-background-color:#7d66ef; }"
            "QLineEdit:focus { border:1px solid #b19bff; background: rgba(155,130,255,24); }"
        )

    def keyPressEvent(self, event) -> None:
        from PySide6.QtCore import Qt as _Qt
        key = int(event.key())
        mods = event.modifiers()
        if key in {_Qt.Key_Control, _Qt.Key_Alt, _Qt.Key_Shift, _Qt.Key_Meta, _Qt.Key_AltGr, _Qt.Key_unknown}:
            return
        if key == _Qt.Key_Escape:
            self.clearFocus()
            return
        mod_mask = _Qt.ControlModifier | _Qt.AltModifier | _Qt.ShiftModifier | _Qt.MetaModifier
        if key in {_Qt.Key_Backspace, _Qt.Key_Delete} and not (mods & mod_mask):
            self.setText("")
            self.captured.emit("")
            self.clearFocus()
            return
        parts: list[str] = []
        if mods & _Qt.ControlModifier:
            parts.append("Ctrl")
        if mods & _Qt.AltModifier:
            parts.append("Alt")
        if mods & _Qt.ShiftModifier:
            parts.append("Shift")
        if mods & _Qt.MetaModifier:
            parts.append("Win")
        name: str | None = None
        for i in range(1, 25):
            if key == int(getattr(_Qt, f"Key_F{i}")):
                name = f"F{i}"
                break
        if name is None and int(_Qt.Key_A) <= key <= int(_Qt.Key_Z):
            name = chr(key)
        if name is None and int(_Qt.Key_0) <= key <= int(_Qt.Key_9):
            name = chr(key)
        if name is None:
            simple = {
                _Qt.Key_Space: "Space", _Qt.Key_Tab: "Tab", _Qt.Key_Return: "Enter",
                _Qt.Key_Enter: "Enter", _Qt.Key_Backspace: "Backspace", _Qt.Key_Delete: "Delete",
                _Qt.Key_Insert: "Insert", _Qt.Key_Home: "Home", _Qt.Key_End: "End",
                _Qt.Key_PageUp: "PageUp", _Qt.Key_PageDown: "PageDown",
                _Qt.Key_Up: "Up", _Qt.Key_Down: "Down", _Qt.Key_Left: "Left", _Qt.Key_Right: "Right",
                _Qt.Key_Pause: "Pause", _Qt.Key_Print: "PrintScreen",
            }
            name = simple.get(key)
        if name is None:
            text = (event.text() or "").strip()
            if len(text) == 1 and text in ",./;'[]\\-=`":
                name = text
        if name is None:
            return
        combo = normalize_hotkey("+".join(parts + [name]))
        if combo is None:
            # A bare letter/digit is not a valid global shortcut.
            self.setToolTip("快捷键至少需要一个 Ctrl/Alt/Shift/Win 修饰键，或使用 F1–F24。")
            return
        self.setText(combo)
        self.captured.emit(combo)
        self.clearFocus()


class ShortcutsWindow(QWidget):
    """User-editable global shortcuts for push-to-talk, mic toggle, text input and resume."""

    def __init__(self, app: "SkyDiveWindow") -> None:
        super().__init__(None, Qt.FramelessWindowHint | Qt.Window)
        self.app = app
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setWindowTitle("SkyDive 快捷键设置")
        self.setWindowIcon(QIcon(str(ROOT / "assets" / "skydive.ico")))
        self.setFixedSize(620, 480)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 14)
        self.stage = StageFrame()
        outer.addWidget(self.stage)
        root = QVBoxLayout(self.stage)
        root.setContentsMargins(22, 16, 22, 18)
        root.setSpacing(10)

        head = QHBoxLayout()
        title = QLabel("⌨ 快捷键设置")
        title.setStyleSheet("color:#f0edff; font-size:20px; font-weight:700;")
        head.addWidget(title)
        head.addStretch(1)
        head.addWidget(_icon_button("✕", "关闭快捷键设置", self.hide))
        root.addLayout(head)

        intro = QLabel("点击右侧输入框，直接按下新的组合键（需带 Ctrl / Alt / Shift / Win，或使用 F1–F24）。"
                       "按 Backspace 可清空为“未设置”。所有快捷键立即保存到本机设置。")
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#8f93bc; font-size:11px;")
        root.addWidget(intro)

        self.edits: dict[str, HotkeyEdit] = {}
        descs = {
            "ptt": "按住说话：按住快捷键期间才开始录音，松开结束。",
            "toggle_mic": "打开/关闭麦克风：按一下切换持续监听（“开始对话 / 暂停聆听”）。",
            "text_input": "文字输入：按一下弹出悬浮输入框，Enter 发送后自动收起。",
            "resume_ai": "恢复 AI：输入框未发送就隐藏时自动恢复；也可以按这个快捷键手动恢复。",
        }
        for action, label in ACTIONS.items():
            row = QHBoxLayout()
            row.setSpacing(10)
            textcol = QVBoxLayout()
            textcol.setSpacing(1)
            lab = QLabel(label)
            lab.setStyleSheet("color:#e5e2ff; font-size:13px; font-weight:600;")
            textcol.addWidget(lab)
            desc = QLabel(descs.get(action, ""))
            desc.setWordWrap(True)
            desc.setStyleSheet("color:#8286b0; font-size:10px;")
            textcol.addWidget(desc)
            row.addLayout(textcol, 1)
            edit = HotkeyEdit()
            edit.setFixedWidth(190)
            self.edits[action] = edit
            row.addWidget(edit)
            root.addLayout(row)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setStyleSheet("color:#8f93bc; font-size:11px;")
        root.addWidget(self.status)
        root.addStretch(1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        reset_btn = GlowButton("恢复默认", kind="ghost", small=True)
        reset_btn.clicked.connect(self._restore_defaults)
        buttons.addWidget(reset_btn)
        cancel_btn = GlowButton("关闭", kind="ghost", small=True)
        cancel_btn.clicked.connect(self.hide)
        buttons.addWidget(cancel_btn)
        save_btn = GlowButton("保存并应用", kind="accent", small=True)
        save_btn.clicked.connect(self.save)
        buttons.addWidget(save_btn)
        root.addLayout(buttons)

    def load_values(self) -> None:
        hs = sanitize_hotkeys(self.app.hotkeys)
        for action, edit in self.edits.items():
            edit.setText(hs.get(action, ""))
            edit.setPlaceholderText("未设置（点击后按快捷键）" if not hs.get(action) else "点击后按下快捷键…")
        self.status.setText("")

    def _restore_defaults(self) -> None:
        for action, edit in self.edits.items():
            edit.setText(DEFAULT_HOTKEYS.get(action, ""))
        self.status.setText("已填入默认快捷键；点击“保存并应用”后生效。")
        self.status.setStyleSheet("color:#8f93bc; font-size:11px;")

    def save(self) -> None:
        values: dict[str, str] = {}
        for action, edit in self.edits.items():
            value = edit.text().strip()
            if value:
                normalized = normalize_hotkey(value)
                if normalized is None:
                    self.status.setText(f"“{ACTIONS[action]}”的快捷键无效：需要 Ctrl/Alt/Shift/Win 加一个键，或 F1–F24。")
                    self.status.setStyleSheet("color:#ff9fb2; font-size:11px;")
                    return
                value = normalized
            values[action] = value
        used: dict[str, str] = {}
        for action, value in values.items():
            if not value:
                continue
            if value in used:
                self.status.setText(f"快捷键 {value} 重复了（{ACTIONS[used[value]]} 与 {ACTIONS[action]}），请换一个。")
                self.status.setStyleSheet("color:#ff9fb2; font-size:11px;")
                return
            used[value] = action
        self.app.update_hotkeys(values)
        self.hide()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.load_values()
        self.app.set_hotkey_capture(True)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.app.set_hotkey_capture(False)


class DiagnosticsWindow(QWidget):
    """Local diagnostic log controls: open folder / copy recent / export ZIP."""

    def __init__(self, app: "SkyDiveWindow") -> None:
        super().__init__(None, Qt.FramelessWindowHint | Qt.Window)
        self.app = app
        self._updating = False
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setWindowTitle("SkyDive 诊断日志")
        self.setWindowIcon(QIcon(str(ROOT / "assets" / "skydive.ico")))
        self.setFixedSize(640, 470)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 14)
        self.stage = StageFrame()
        outer.addWidget(self.stage)
        root = QVBoxLayout(self.stage)
        root.setContentsMargins(22, 16, 22, 18)
        root.setSpacing(10)

        head = QHBoxLayout()
        title = QLabel("诊断日志")
        title.setStyleSheet("color:#f0edff; font-size:20px; font-weight:700;")
        head.addWidget(title)
        head.addStretch(1)
        head.addWidget(_icon_button("✕", "关闭诊断日志", self.hide))
        root.addLayout(head)

        intro = QLabel("日志只保存在本机，不会自动上传。它帮助定位“语音打断没反应、AI 说不能操作自己窗口”等问题。"
                       "不记录 API Key、音频样本、截图或剪贴板内容。")
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#9a9fc8; font-size:12px;")
        root.addWidget(intro)

        self.path_label = QLabel("")
        self.path_label.setWordWrap(True)
        self.path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.path_label.setStyleSheet("color:#b6c3ff; font-size:11px; background:rgba(120,140,255,22); "
                                      "border:1px solid rgba(160,180,255,40); border-radius:10px; padding:8px;")
        root.addWidget(self.path_label)

        self.transcript_chk = QCheckBox("在本机诊断日志中记录识别文字/命令（用于排查命令与闲话判断）")
        self.transcript_chk.setToolTip("关闭后诊断日志不写转写文本和提取出的命令；语音仍正常工作。")
        self.transcript_chk.toggled.connect(self._on_transcript_toggle)
        root.addWidget(self.transcript_chk)

        hint = QLabel("会记录：麦克风/AI 是否正在说话、VAD/回声探针是否启动、本地 ASR 结果（若上方开启）、DeepSeek 命令判断、"
                      "工具调用与结果、自身窗口保护/窗口命令。日志按大小轮转（约 2MB×5）。")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#8689b2; font-size:11px;")
        root.addWidget(hint)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setStyleSheet("color:#9ad8b0; font-size:11px;")
        root.addWidget(self.status)
        root.addStretch(1)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        open_btn = GlowButton("打开日志文件夹", kind="ghost", small=True)
        open_btn.clicked.connect(self.open_folder)
        buttons.addWidget(open_btn)
        copy_btn = GlowButton("复制最近日志", kind="ghost", small=True)
        copy_btn.clicked.connect(self.copy_recent)
        buttons.addWidget(copy_btn)
        export_btn = GlowButton("导出诊断包…", kind="accent", small=True)
        export_btn.clicked.connect(self.export_zip)
        buttons.addWidget(export_btn)
        buttons.addStretch(1)
        close_btn = GlowButton("关闭", kind="ghost", small=True)
        close_btn.clicked.connect(self.hide)
        buttons.addWidget(close_btn)
        root.addLayout(buttons)

    def sync_from_app(self) -> None:
        self._updating = True
        try:
            self.transcript_chk.setChecked(bool(self.app.diagnostic_transcripts))
        finally:
            self._updating = False
        self.path_label.setText("日志位置：%s" % diag.LOG_DIR)
        self.status.setText("")

    def _on_transcript_toggle(self, checked: bool) -> None:
        if not self._updating:
            self.app.set_diagnostic_transcripts(bool(checked))
            self.status.setText("已保存：识别文字记录 = %s" % ("开启" if checked else "关闭"))

    def _ensure_logs(self) -> None:
        try:
            diag.log_dir()
        except Exception:
            pass

    def open_folder(self) -> None:
        self._ensure_logs()
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(diag.LOG_DIR)))
        self.status.setText("已打开日志文件夹：%s" % diag.LOG_DIR)

    def copy_recent(self) -> None:
        text = diag.recent_text(200)
        if not text:
            self.status.setText("还没有诊断日志。先复现一次问题再复制。")
            return
        QGuiApplication.clipboard().setText(text)
        self.status.setText("已复制最近 %d 行诊断日志到剪贴板（请自行粘贴发送）。" % len(text.splitlines()))

    def export_zip(self) -> None:
        self._ensure_logs()
        stamp = time.strftime("%Y%m%d-%H%M%S")
        default = str(Path.home() / ("SkyDive-diagnostics-%s.zip" % stamp))
        path, _ = QFileDialog.getSaveFileName(self, "导出 SkyDive 诊断包", default, "ZIP 文件 (*.zip)")
        if not path:
            return
        try:
            out = diag.export_bundle(path, prefs=dict(self.app.prefs.data))
            self.status.setText("诊断包已导出：%s" % out)
        except Exception as exc:
            self.status.setText("导出失败：%s: %s" % (type(exc).__name__, exc))


class SettingsWindow(QWidget):
    def __init__(self, app: "SkyDiveWindow") -> None:
        super().__init__(None, Qt.FramelessWindowHint | Qt.Window)
        self.app = app
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setWindowTitle("SkyDive 设置")
        self.setWindowIcon(QIcon(str(ROOT / "assets" / "skydive.ico")))
        self.setFixedSize(780, 560)
        self._drag = None
        self._updating = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 14)
        self.stage = StageFrame()
        outer.addWidget(self.stage)
        root = QVBoxLayout(self.stage)
        root.setContentsMargins(16, 13, 16, 14)
        root.setSpacing(11)

        # header
        head = QHBoxLayout()
        title = QLabel("✦ 设置")
        title.setStyleSheet("color:#f4f3ff; font-size:19px; font-weight:700;")
        subtitle = QLabel("浮光 · 紫蓝")
        subtitle.setStyleSheet("color:#b6c3ff; font-size:11px; padding:3px 9px; background: rgba(142,133,255,28); border:1px solid rgba(170,195,255,52); border-radius:10px;")
        head.addWidget(title)
        head.addSpacing(8)
        head.addWidget(subtitle)
        head.addStretch(1)
        self.api_btn = GlowButton("API 设置", kind="ghost", small=True)
        self.api_btn.clicked.connect(self.app.open_api_settings)
        head.addWidget(self.api_btn)
        self.skills_btn = GlowButton("技能管理", kind="ghost", small=True)
        self.skills_btn.clicked.connect(self.app.open_skills)
        head.addWidget(self.skills_btn)
        self.shortcuts_btn = GlowButton("快捷键", kind="ghost", small=True)
        self.shortcuts_btn.clicked.connect(self.app.open_shortcuts)
        head.addWidget(self.shortcuts_btn)
        self.diag_btn = GlowButton("诊断", kind="ghost", small=True)
        self.diag_btn.clicked.connect(self.app.open_diagnostics)
        head.addWidget(self.diag_btn)
        close_btn = _icon_button("✕", "关闭设置", self.app.close_settings)
        head.addWidget(close_btn)
        root.addLayout(head)

        body = QHBoxLayout()
        body.setSpacing(11)
        root.addLayout(body, 1)

        # ---------------- left: voice
        left = GlassPanel(radius=24, glow_alpha=58)
        left.setFixedWidth(342)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(16, 14, 16, 14)
        ll.setSpacing(8)
        left_title = QLabel("语音输入")
        left_title.setStyleSheet("color:#ad95ff; font-size:14px; font-weight:700;")
        ll.addWidget(left_title)

        mic_row = QHBoxLayout()
        mic_row.setSpacing(8)
        mic_label = QLabel("麦克风")
        mic_label.setStyleSheet("color:#a5aad6; font-size:12px;")
        mic_row.addWidget(mic_label)
        self.device_combo = QComboBox()
        self.device_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.device_combo.currentIndexChanged.connect(self._on_device_changed)
        mic_row.addWidget(self.device_combo, 1)
        ll.addLayout(mic_row)
        self.level_label = QLabel("电平 —")
        self.level_label.setStyleSheet("color:#8185ae; font-size:11px;")
        ll.addWidget(self.level_label)
        self.level_meter = LevelMeter()
        ll.addWidget(self.level_meter)
        self.wake_chk = QCheckBox("唤醒词门控：说“小飞 / SkyDive”才响应")
        self.wake_chk.toggled.connect(self._on_wake)
        ll.addWidget(self.wake_chk)
        self.barge_chk = QCheckBox("播放回答时允许语音打断（建议戴耳机）")
        self.barge_chk.toggled.connect(self._on_barge)
        ll.addWidget(self.barge_chk)
        cap_row = QHBoxLayout()
        cap_row.setSpacing(8)
        cap_label = QLabel("字幕位置")
        cap_label.setStyleSheet("color:#a5aad6; font-size:12px;")
        cap_row.addWidget(cap_label)
        self.caption_pos_combo = QComboBox()
        self.caption_pos_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        for value, label in CAPTION_POSITION_CHOICES:
            self.caption_pos_combo.addItem(label, value)
        self.caption_pos_combo.currentIndexChanged.connect(self._on_caption_position)
        cap_row.addWidget(self.caption_pos_combo, 1)
        ll.addLayout(cap_row)
        hint = QLabel("旁音过滤：Silero VAD + DeepSeek 语音命令判别会忽略纯闲聊/音乐/噪声，混入的旁人说话只提取你的命令；"
                      "唤醒词门控只处理含“小飞/SkyDive”的语音。使用悬浮输入框时 AI 临时暂停，未发送隐藏自动继续，"
                      "发送文字则新命令替换原任务。快捷键可在“快捷键”里自定义。")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#8689b2; font-size:11px; line-height:1.45;")
        ll.addWidget(hint)
        ll.addStretch(1)
        body.addWidget(left)

        # ---------------- right: screen + AI pointer
        right = GlassPanel(radius=24, glow_alpha=66)
        rl = QVBoxLayout(right)
        rl.setContentsMargins(16, 14, 16, 14)
        rl.setSpacing(7)
        right_title = QLabel("屏幕共享与 AI 鼠标")
        right_title.setStyleSheet("color:#ad95ff; font-size:14px; font-weight:700;")
        rl.addWidget(right_title)

        srow = QHBoxLayout()
        srow.setSpacing(10)
        self.share_btn = GlowButton("共享屏幕", kind="glass", small=True)
        self.share_btn.clicked.connect(self.app.on_share_click)
        srow.addWidget(self.share_btn)
        self.screen_status = QLabel("未开启")
        self.screen_status.setStyleSheet("color:#b6c3ff; font-size:12px;")
        srow.addWidget(self.screen_status)
        srow.addStretch(1)
        rl.addLayout(srow)
        self.allow_chk = QCheckBox("允许 AI 操作鼠标 / 键盘")
        self.allow_chk.toggled.connect(self._on_allow)
        rl.addWidget(self.allow_chk)
        self.preview = ScreenPreview()
        self.preview.setFixedHeight(196)
        rl.addWidget(self.preview, 1)
        self.screen_meta_label = QLabel("截图仅在共享期间采集并发送给 DeepSeek。")
        self.screen_meta_label.setWordWrap(True)
        self.screen_meta_label.setStyleSheet("color:#8689b2; font-size:11px;")
        rl.addWidget(self.screen_meta_label)
        hint2 = QLabel("AI 有独立的橙色光标；点击/输入时会短暂独占真实鼠标/键盘，完成后恢复你鼠标原来的位置。")
        hint2.setWordWrap(True)
        hint2.setStyleSheet("color:#8689b2; font-size:11px;")
        rl.addWidget(hint2)
        body.addWidget(right, 1)

        # ---------------- footer: runtime info + done
        foot = QHBoxLayout()
        foot.setSpacing(10)
        info_panel = GlassPanel(radius=18, glow_alpha=38)
        info_layout = QHBoxLayout(info_panel)
        info_layout.setContentsMargins(14, 8, 12, 8)
        self.metrics_label = QLabel("正在启动后端…")
        self.metrics_label.setWordWrap(True)
        self.metrics_label.setStyleSheet("color:#8c90bb; font-size:11px;")
        info_layout.addWidget(self.metrics_label)
        foot.addWidget(info_panel, 1)
        done_btn = GlowButton("完成", kind="accent", small=True)
        done_btn.setFixedWidth(86)
        done_btn.clicked.connect(self.app.close_settings)
        foot.addWidget(done_btn)
        root.addLayout(foot)

        # window dragging on the top header / blank stage
        self.stage.installEventFilter(self)

    # ----- sync from application state
    def sync_from_app(self) -> None:
        app = self.app
        self._updating = True
        try:
            self._sync_devices()
            self.wake_chk.setChecked(bool(app.wake_required))
            self.barge_chk.setChecked(bool(app.barge_in_voice))
            pos_idx = self.caption_pos_combo.findData(getattr(app, "caption_position", "bottom_center"))
            if pos_idx >= 0:
                self.caption_pos_combo.setCurrentIndex(pos_idx)
            self.allow_chk.setChecked(bool(app.screen.get("allow_input")))
            self._sync_screen()
            self._sync_metrics()
            if app._screen_pixmap is not None:
                self.preview.set_pixmap(app._screen_pixmap)
            else:
                self.preview.set_pixmap(None)
            self.preview.set_marker(*(app._screen_marker or (None, None, 0, 0)))
        finally:
            self._updating = False

    def _sync_devices(self) -> None:
        app = self.app
        self.device_combo.blockSignals(True)
        try:
            self.device_combo.clear()
            for d in app.mic_devices:
                self.device_combo.addItem(d["name"], int(d["index"]))
            idx = self.device_combo.findData(app.mic_device_index)
            if idx >= 0:
                self.device_combo.setCurrentIndex(idx)
        finally:
            self.device_combo.blockSignals(False)

    def update_devices(self) -> None:
        self._sync_devices()

    def _sync_screen(self) -> None:
        app = self.app
        s = app.screen
        enabled = bool(s.get("enabled"))
        available = bool(s.get("available"))
        self._updating = True
        try:
            self.allow_chk.setChecked(bool(s.get("allow_input")))
            self.allow_chk.setEnabled(bool(enabled and available))
        finally:
            self._updating = False
        self.share_btn.setText("停止共享" if enabled else "共享屏幕")
        self.share_btn.set_kind("accent" if enabled else "glass")
        self.share_btn.setEnabled(bool(available))
        self.screen_status.setText("共享中" if enabled else ("未开启" if available else "不可用"))
        self.screen_status.setStyleSheet("color:#a3d3ff; font-size:12px;" if enabled else "color:#a9b0dc; font-size:12px;")
        if app._screen_pixmap is not None and enabled:
            self.preview.set_pixmap(app._screen_pixmap)
        else:
            self.preview.set_pixmap(None)
        self.screen_meta_label.setText(app._screen_meta_text or "截图仅在共享期间采集并发送给 DeepSeek。")

    def _sync_metrics(self) -> None:
        self.metrics_label.setText(self.app.metrics_text)

    # ----- signals
    def _on_device_changed(self, index: int) -> None:
        if self._updating or index < 0:
            return
        idx = self.device_combo.itemData(index)
        if idx is not None:
            self.app.remember_mic_device(int(idx), self.device_combo.itemText(index))
            self.app.backend.post({"type": "set_mic_device", "index": int(idx)})

    def _on_wake(self, checked: bool) -> None:
        if not self._updating:
            self.app.on_wake_changed(bool(checked))

    def _on_barge(self, checked: bool) -> None:
        if not self._updating:
            self.app.on_barge_changed(bool(checked))

    def _on_caption_position(self, _index: int) -> None:
        if not self._updating:
            self.app.set_caption_position(str(self.caption_pos_combo.currentData() or "bottom_center"))

    def _on_allow(self, checked: bool) -> None:
        if not self._updating:
            self.app.on_allow_changed(bool(checked))

    # ----- dragging the frameless dialog by its top area
    def eventFilter(self, obj, event) -> bool:
        if obj is self.stage and event.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            if event.button() == Qt.LeftButton:
                wh = self.windowHandle()
                if wh is not None:
                    wh.startSystemMove()
                return True
        return super().eventFilter(obj, event)


# --------------------------------------------------------------------------- main window
class SkyDiveWindow(QWidget):
    def __init__(self) -> None:
        super().__init__(None, Qt.FramelessWindowHint | Qt.Window)
        self.log = logging.getLogger("skydive.desktop")
        self.prefs = DesktopPreferences()
        self.diagnostic_transcripts = bool(self.prefs.get("diagnostic_transcripts", True))
        try:
            diag.set_transcripts_enabled(self.diagnostic_transcripts)
        except Exception:
            pass
        self.hotkeys: dict[str, str] = sanitize_hotkeys(self.prefs.get("hotkeys"))
        self.caption_position = sanitize_caption_position(self.prefs.get("caption_position"))
        self._hotkey_capture = False
        self._prefs_restore_started = False
        self._restore_mic_pending = False
        self._restore_share_waiting = False
        self._restore_allow_pending = False
        self._restore_share_disabled_events = 0
        # Import backend only after QApplication exists (Qt owns DPI awareness).
        from desktop.backend import DesktopBackend
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setWindowTitle("SkyDive DeepSeek")
        self.setWindowIcon(QIcon(str(ROOT / "assets" / "skydive.ico")))
        self.setFixedSize(920, 660)

        self.ready = False
        self.info: dict = {}
        self.ui_state = "idle"
        self.mic_on = False
        self.mic_silent = False
        self.speech_active = False
        self.wake_required = False
        self.barge_in_voice = False
        self.dead_turns: set[int] = set()
        self.active_turn_id: int | None = None
        self.current_assistant_turn: int | None = None
        self.screen = {
            "available": False, "enabled": False, "allow_input": False,
            "monitors": [], "active_monitor": 1, "width": 0, "height": 0,
            "left": 0, "top": 0, "cursor_x": 0, "cursor_y": 0,
        }
        self.metrics: dict = {"first_audio_ms": None, "asr_final_ms": None, "audio_ms": None, "refine_ms": 0}
        self.metrics_text = "正在启动后端…"
        self.mic_devices: list[dict] = []
        self.mic_device_index: int | None = None
        self._rms = 0.0
        self._threshold = 0.003
        self._screen_pixmap: QPixmap | None = None
        self._screen_meta_text = ""
        self._screen_marker = None
        self._last_device_update = 0

        self._build_ui()
        self.input_window = FloatingInputWindow(self)
        self.input_edit = self.input_window.edit
        self.input_window.visibilityChanged.connect(self._sync_input_button)
        self._sync_input_button(False)
        self._transcript_user_closed = False
        self.transcript_window = FloatingTranscriptWindow(self)
        self.transcript_window.visibilityChanged.connect(self._sync_transcript_button)
        self._sync_transcript_button(False)
        self.overlay = AiCursorOverlay()
        self.backend = DesktopBackend()
        self.backend.start()
        self.settings_window: SettingsWindow | None = None
        self.skills_window: SkillsWindow | None = None
        self.api_window: ApiSettingsWindow | None = None
        self.shortcuts_window: ShortcutsWindow | None = None
        self.diagnostics_window: DiagnosticsWindow | None = None
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._hide_toast)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll_backend)
        self._timer.start(30)
        self._closing = False
        self._force_quit = False
        self._tray = None
        self._tray_menu = None
        self._tray_notice_shown = False
        self._setup_tray()
        self._last_typing_preempt = 0.0
        self._input_pause_sent = False
        self._hotkey = GlobalHotkey(self)
        self._hotkey.triggered.connect(self.on_hotkey_action)
        self._hotkey.registration_changed.connect(self._on_hotkey_registration)
        self._apply_hotkeys()
        self._place_center()
        self._set_state("idle")
        self._show_loading_pill()
        try:
            diag.log_event("app", "started", version=diag.APP_VERSION,
                           preferences=dict(self.prefs.data))
        except Exception:
            pass

    # ------------------------------------------------------------------ building
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        self.stage = StageFrame()
        outer.addWidget(self.stage)
        root = QVBoxLayout(self.stage)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # ---- header glass bar (draggable)
        self.header = GlassPanel(radius=24, glow_alpha=56)
        self.header.setFixedHeight(62)
        h = QHBoxLayout(self.header)
        h.setContentsMargins(16, 6, 10, 6)
        h.setSpacing(8)
        h.addWidget(OrbMark())
        title = QLabel('<span style="font-size:21px; font-weight:700; color:#f4f3ff;">SkyDive</span>'
                       '<span style="font-size:21px; font-weight:600; color:#a88bff;"> DeepSeek</span>')
        title.setTextFormat(Qt.RichText)
        h.addWidget(title)
        subtitle = QLabel("浮光 · 语音助手")
        subtitle.setStyleSheet("color:#9aa0cb; font-size:11px; padding-top:6px;")
        h.addWidget(subtitle)
        h.addStretch(1)
        self.state_pill = QLabel("● 加载模型中…")
        self.state_pill.setAlignment(Qt.AlignCenter)
        self.state_pill.setStyleSheet(self._pill_style("#ad95ff"))
        h.addWidget(self.state_pill)
        self.min_btn = _icon_button("—", "最小化", self.showMinimized)
        self.close_btn = _icon_button("✕", "关闭到后台（托盘运行）", self.close)
        h.addWidget(self.min_btn)
        h.addWidget(self.close_btn)
        root.addWidget(self.header)

        # ---- chat glass panel
        self.chat_panel = GlassPanel(radius=26, glow_alpha=64)
        cp = QVBoxLayout(self.chat_panel)
        cp.setContentsMargins(6, 6, 4, 4)
        self.chat_view = ChatView()
        cp.addWidget(self.chat_view)
        root.addWidget(self.chat_panel, 1)

        # ---- one slim caption line
        self.caption_label = QLabel("点“开始对话”后直接说话；键盘、风扇等杂音会被 Silero VAD 过滤。")
        self.caption_label.setStyleSheet("color:#8e91b9; font-size:12px; padding: 1px 8px;")
        self.caption_label.setWordWrap(False)
        root.addWidget(self.caption_label)

        # ---- bottom glass bar: only essential controls
        self.bottom_bar = GlassPanel(radius=26, glow_alpha=74)
        self.bottom_bar.setFixedHeight(66)
        b = QHBoxLayout(self.bottom_bar)
        b.setContentsMargins(12, 8, 10, 8)
        b.setSpacing(8)
        self.mic_btn = GlowButton("开始对话", kind="accent")
        self.mic_btn.setMinimumWidth(134)
        self.mic_btn.clicked.connect(self.on_mic_click)
        b.addWidget(self.mic_btn)
        self.ptt_btn = GlowButton("按住说话", kind="glass")
        self.ptt_btn.setMinimumWidth(112)
        self.ptt_btn.pressed.connect(self.on_ptt_down)
        self.ptt_btn.released.connect(self.on_ptt_up)
        b.addWidget(self.ptt_btn)
        self.interrupt_btn = GlowButton("■ 打断", kind="danger", small=True)
        self.interrupt_btn.clicked.connect(self.on_interrupt)
        self.interrupt_btn.setVisible(False)
        b.addWidget(self.interrupt_btn)
        b.addStretch(1)
        self.input_btn = _icon_button("⌨", "打字输入", self.on_toggle_input)
        self.transcript_btn = _icon_button("CC", "实时字幕悬浮窗（识别文字 + AI 回复）", self.on_toggle_transcript)
        # Labeled, slightly larger than the round icons so it is easy to find.
        self.settings_btn = GlowButton("⚙ 设置", kind="glass", small=True)
        self.settings_btn.setToolTip("设置（麦克风 / 屏幕共享 / 权限 / 字幕位置）")
        self.settings_btn.setFixedWidth(92)
        self.settings_btn.clicked.connect(self.open_settings)
        b.addWidget(self.input_btn)
        b.addWidget(self.transcript_btn)
        b.addWidget(self.settings_btn)
        root.addWidget(self.bottom_bar)

        # ---- toast overlay
        self.toast_label = QLabel("", self.stage)
        self.toast_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.toast_label.setAlignment(Qt.AlignCenter)
        self.toast_label.setStyleSheet(
            "color:#f0f4ff; font-size:12px; background: rgba(31,30,70,245);"
            " border:1px solid rgba(165,190,255,130); border-radius:15px; padding:8px 16px;"
        )
        self.toast_label.hide()
        self.stage.installEventFilter(self)

    def eventFilter(self, obj, event) -> bool:
        if obj is self.stage and event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.LeftButton:
            # drag window from the header strip or a blank point near the top
            if event.position().y() <= 86:
                wh = self.windowHandle()
                if wh is not None:
                    wh.startSystemMove()
                return True
        return super().eventFilter(obj, event)

    def _place_center(self) -> None:
        screen = QGuiApplication.primaryScreen()
        geo = screen.availableGeometry()
        self.move(geo.x() + (geo.width() - self.width()) // 2,
                  geo.y() + (geo.height() - self.height()) // 2)

    @staticmethod
    def _pill_style(color: str) -> str:
        return (f"color:{color}; background: rgba(255,255,255,12); border:1px solid rgba(190,208,255,40);"
                " border-radius:14px; padding:5px 12px; font-size:12px; font-weight:500;")

    def _show_loading_pill(self) -> None:
        self.state_pill.setText("● 加载模型中…")
        self.state_pill.setStyleSheet(self._pill_style("#b6c3ff"))

    # ------------------------------------------------------------------ actions
    def submit_text(self, text: str) -> None:
        text = (text or "").strip()
        if not text:
            return
        # A submitted textual command replaces the paused turn; the subsequent hide
        # must not emit a resume for the old task.
        self._input_pause_sent = False
        self.backend.post({"type": "user_text", "text": text})

    def pause_ai_for_user_input(self, force: bool = False) -> None:
        """Temporarily pause the running AI turn while the floating text box is in use."""
        already = getattr(self, "_input_pause_sent", False)
        self._input_pause_sent = True
        if not already or force:
            self.backend.post({"type": "pause_ai"})
        busy = self.ui_state in ("thinking", "speaking") or self.active_turn_id is not None
        if not busy:
            return
        now = time.monotonic()
        if now - getattr(self, "_last_typing_preempt", 0.0) < 1.0:
            return
        self._last_typing_preempt = now
        self.show_toast("AI 已临时暂停，输入结束后继续原任务", 1800)

    def resume_ai_for_user_input(self) -> None:
        """Resume the paused turn (called when the text box hides/blurs without send)."""
        if not getattr(self, "_input_pause_sent", False):
            return
        self._input_pause_sent = False
        self.backend.post({"type": "resume_ai"})
        if self.ui_state in ("thinking", "speaking") or self.active_turn_id is not None:
            self.show_toast("AI 已恢复执行", 1300)

    # Backward-compatible alias used by older smoke scripts.
    def preempt_ai_for_user_input(self, force: bool = False) -> None:
        self.pause_ai_for_user_input(force)

    def on_global_hotkey(self) -> None:
        self.input_window.show_floating()

    def on_send(self) -> None:
        text = self.input_edit.text().strip()
        if not text:
            return
        self.input_edit.clear()
        self.submit_text(text)

    def on_toggle_input(self) -> None:
        self.input_window.toggle()

    def _sync_input_button(self, visible: bool) -> None:
        try:
            self.input_btn.set_kind("accent" if visible else "ghost")
        except Exception:
            pass
        # When the text input opens/closes at bottom-center, move the caption above it
        # (or restore its configured position) so the two never overlap.
        try:
            if hasattr(self, "transcript_window"):
                QTimer.singleShot(0, self.transcript_window.reposition)
        except Exception:
            pass

    def _sync_transcript_button(self, visible: bool) -> None:
        try:
            self.transcript_btn.set_kind("accent" if visible else "ghost")
        except Exception:
            pass

    def show_transcript(self, force: bool = False) -> None:
        """Show the live-caption window (unless the user explicitly closed it)."""
        if force:
            self._transcript_user_closed = False
        if getattr(self, "_transcript_user_closed", False) or getattr(self, "_closing", False):
            return
        try:
            self.transcript_window.show_window()
        except Exception:
            pass

    def on_toggle_transcript(self) -> None:
        if self.transcript_window.isVisible():
            self.hide_transcript_by_user()
        else:
            self.show_transcript(force=True)

    def hide_transcript_by_user(self) -> None:
        self._transcript_user_closed = True
        self.transcript_window.hide()

    def set_caption_position(self, value: str) -> None:
        self.caption_position = sanitize_caption_position(value)
        self.prefs.update(caption_position=self.caption_position)
        try:
            self.transcript_window.reposition()
        except Exception:
            pass

    def on_mic_click(self) -> None:
        if not self.ready:
            self.show_toast("后端还在加载模型，请稍等…")
            return
        if self.mic_on:
            self.mic_on = False
            self.prefs.update(mic_on=False)
            self.speech_active = False
            self.mic_btn.setText("开始对话")
            self._set_state("idle")
            self._set_caption("已暂停聆听。点“开始对话”继续。", "#8e91b9")
            self.backend.post({"type": "mic_off"})
            self._sync_settings_level(0.0)
        else:
            self.prefs.update(mic_on=True)
            self._transcript_user_closed = False
            self.show_transcript()
            self.backend.post({"type": "mic_on"})

    def on_ptt_down(self) -> None:
        if not self.ready:
            return
        self._transcript_user_closed = False
        self.show_transcript()
        self.ptt_btn.set_kind("accent")
        self.backend.post({"type": "ptt_down"})

    def on_ptt_up(self) -> None:
        self.ptt_btn.set_kind("glass")
        self.backend.post({"type": "ptt_up"})

    def on_interrupt(self) -> None:
        self.backend.post({"type": "interrupt"})

    def on_share_click(self) -> None:
        if not self.ready:
            self.show_toast("后端还在加载模型，请稍等…")
            return
        enabling = not self.screen["enabled"]
        self._restore_share_waiting = False
        self._restore_allow_pending = False
        # A manual share toggle is a fresh user decision: don't silently restore
        # allow_input from a previous session; the user must re-check it if desired.
        self.prefs.update(screen_shared=enabling, allow_input=False)
        self.backend.post({"type": "screen_share_start" if enabling else "screen_share_stop"})

    def on_allow_changed(self, value: bool) -> None:
        self.prefs.update(allow_input=bool(value))
        self.backend.post({"type": "allow_input", "value": bool(value)})

    def on_wake_changed(self, value: bool) -> None:
        self.wake_required = bool(value)
        self.prefs.update(wake_required=bool(value))
        self.backend.post({"type": "set_wake_required", "value": bool(value)})
        diag.log_event("settings", "wake_required", value=bool(value))

    def on_barge_changed(self, value: bool) -> None:
        self.barge_in_voice = bool(value)
        self.prefs.update(barge_in_voice=bool(value))
        self.backend.post({"type": "set_barge_in_voice", "value": bool(value)})
        diag.log_event("settings", "barge_in_voice", value=bool(value))

    def remember_mic_device(self, index: int, name: str) -> None:
        self.prefs.update(mic_device_name=str(name)[:240], mic_device_index=int(index))

    def _restore_preferences_on_ready(self) -> None:
        """Apply saved startup settings once the backend is ready (all POSTs are queued)."""
        if self._prefs_restore_started:
            return
        self._prefs_restore_started = True
        p = self.prefs.data
        labels: list[str] = []
        if p.get("wake_required"):
            self.backend.post({"type": "set_wake_required", "value": True})
            labels.append("唤醒词门控")
        if p.get("barge_in_voice"):
            self.backend.post({"type": "set_barge_in_voice", "value": True})
            labels.append("播放中语音打断")
        self._restore_mic_pending = True
        if p.get("mic_on"):
            labels.append("开始对话")
        if p.get("mic_device_name"):
            labels.append("麦克风设备")
        if p.get("screen_shared"):
            self.backend.post({"type": "screen_share_start"})
            labels.append("屏幕共享")
            if p.get("allow_input"):
                self._restore_share_waiting = True
                self._restore_allow_pending = True
                self._restore_share_disabled_events = 0
                labels.append("允许 AI 操作")
        if labels:
            self.show_toast("已恢复上次设置：" + "、".join(labels), 3600)

    def _apply_saved_mic_settings(self) -> None:
        """Wait for the real device list, then restore device (by name first) and mic_on."""
        p = self.prefs.data
        wanted: int | None = None
        name = str(p.get("mic_device_name") or "")
        if name:
            for dev in self.mic_devices:
                if str(dev.get("name")) == name:
                    wanted = int(dev["index"])
                    break
        if wanted is None and p.get("mic_device_index") is not None:
            valid = {int(d["index"]) for d in self.mic_devices}
            if int(p["mic_device_index"]) in valid:
                wanted = int(p["mic_device_index"])
        if wanted is not None and wanted != self.mic_device_index:
            self.backend.post({"type": "set_mic_device", "index": wanted})
            self.prefs.update(mic_device_index=wanted)
        if bool(p.get("mic_on")):
            self.backend.post({"type": "mic_on"})

    def open_settings(self) -> None:
        if self.settings_window is None:
            self.settings_window = SettingsWindow(self)
        self.settings_window.sync_from_app()
        sw = self.settings_window
        # center over main window
        g = self.geometry()
        sw.move(g.x() + (g.width() - sw.width()) // 2, g.y() + (g.height() - sw.height()) // 2)
        sw.show()
        sw.raise_()
        sw.activateWindow()

    def close_settings(self) -> None:
        if self.settings_window is not None:
            self.settings_window.hide()

    # ------------------------------------------------------------------ hotkeys
    def _apply_hotkeys(self) -> None:
        if getattr(self, "_closing", False):
            return
        self.hotkeys = sanitize_hotkeys(self.hotkeys)
        if getattr(self, "_hotkey_capture", False):
            return
        try:
            self._hotkey.configure(self.hotkeys)
        except Exception:
            self.log.exception("configure hotkeys failed")
        try:
            from app.screen import set_allowed_hotkeys
            specs = [p for p in (parse_hotkey(v) for v in self.hotkeys.values()) if p]
            set_allowed_hotkeys(specs)
        except Exception:
            self.log.exception("register allowed hotkeys for input guard failed")
        try:
            self.input_window.set_hotkey_hint(self.hotkeys.get("text_input", ""))
        except Exception:
            pass

    def set_hotkey_capture(self, active: bool) -> None:
        """Suspend global hotkeys while the shortcut-recording dialog is open."""
        self._hotkey_capture = bool(active)
        if active:
            try:
                self._hotkey.stop()
            except Exception:
                pass
        else:
            self._apply_hotkeys()

    def update_hotkeys(self, values: dict[str, str]) -> None:
        self.hotkeys = sanitize_hotkeys(values)
        self.prefs.update(hotkeys=self.hotkeys)
        self._apply_hotkeys()
        self.show_toast("快捷键已保存并生效", 2200)

    def _on_hotkey_registration(self, info) -> None:
        if not isinstance(info, dict):
            return
        details = info.get("details") or {}
        failed = [ACTIONS[a] for a, ok in details.items() if not ok]
        if failed:
            self.show_toast("快捷键注册失败（可能被其它程序占用）：" + "、".join(failed)
                            + "；请到 设置 → 快捷键 更换。", 6000)

    def on_hotkey_action(self, action: str) -> None:
        if action == "ptt_down":
            self.on_ptt_down()
        elif action == "ptt_up":
            self.on_ptt_up()
        elif action == "toggle_mic":
            self.on_mic_click()
        elif action == "text_input":
            self.on_global_hotkey()
        elif action == "resume_ai":
            self.on_resume_ai_hotkey()

    def on_resume_ai_hotkey(self) -> None:
        if self.input_window.isVisible():
            self.input_window.hide()  # hideEvent resumes a paused task
        else:
            self.resume_ai_for_user_input()

    def open_shortcuts(self) -> None:
        if self.shortcuts_window is None:
            self.shortcuts_window = ShortcutsWindow(self)
        sw = self.shortcuts_window
        g = self.geometry()
        sw.move(g.x() + (g.width() - sw.width()) // 2, g.y() + (g.height() - sw.height()) // 2)
        sw.show()
        sw.raise_()
        sw.activateWindow()
        sw.load_values()

    def close_shortcuts(self) -> None:
        if self.shortcuts_window is not None:
            self.shortcuts_window.hide()

    def open_api_settings(self) -> None:
        if self.api_window is None:
            self.api_window = ApiSettingsWindow(self)
        self.api_window.load_values()
        w = self.api_window
        g = self.geometry()
        w.move(g.x() + (g.width() - w.width()) // 2, g.y() + (g.height() - w.height()) // 2)
        w.show()
        w.raise_()
        w.activateWindow()

    def close_api_settings(self) -> None:
        if self.api_window is not None:
            self.api_window.hide()

    def open_skills(self) -> None:
        if self.skills_window is None:
            self.skills_window = SkillsWindow(self)
        self.skills_window.refresh()
        sw = self.skills_window
        g = self.geometry()
        sw.move(g.x() + (g.width() - sw.width()) // 2, g.y() + (g.height() - sw.height()) // 2)
        sw.show()
        sw.raise_()
        sw.activateWindow()

    def close_skills(self) -> None:
        if self.skills_window is not None:
            self.skills_window.hide()

    def open_diagnostics(self) -> None:
        if self.diagnostics_window is None:
            self.diagnostics_window = DiagnosticsWindow(self)
        w = self.diagnostics_window
        w.sync_from_app()
        g = self.geometry()
        w.move(g.x() + (g.width() - w.width()) // 2, g.y() + (g.height() - w.height()) // 2)
        w.show()
        w.raise_()
        w.activateWindow()

    def close_diagnostics(self) -> None:
        if self.diagnostics_window is not None:
            self.diagnostics_window.hide()

    def set_diagnostic_transcripts(self, value: bool) -> None:
        self.diagnostic_transcripts = bool(value)
        self.prefs.update(diagnostic_transcripts=bool(value))
        diag.set_transcripts_enabled(bool(value))
        diag.log_event("settings", "diagnostic_transcripts", value=bool(value))

    def _sync_settings_level(self, level: float, active: bool = False) -> None:
        sw = self.settings_window
        if sw is not None:
            sw.level_meter.set_level(level, active)

    # ------------------------------------------------------------------ captions/toasts/state
    def _set_caption(self, text: str, color: str = MUTED) -> None:
        self.caption_label.setText(text)
        self.caption_label.setStyleSheet(f"color:{color}; font-size:12px; padding: 1px 8px;")

    def show_toast(self, text: str, ms: int = 3200) -> None:
        if not text:
            return
        self.toast_label.setText(text)
        self.toast_label.adjustSize()
        x = max(12, (self.stage.width() - self.toast_label.width()) // 2)
        y = max(12, self.stage.height() - self.toast_label.height() - 88)
        self.toast_label.move(x, y)
        self.toast_label.show()
        self.toast_label.raise_()
        self._toast_timer.start(max(800, int(ms)))

    def _hide_toast(self) -> None:
        self.toast_label.hide()

    STATE_TEXT = {
        "idle": ("● 空闲", "#c9cff0"),
        "listening": ("● 正在聆听", "#a3d3ff"),
        "capturing": ("● 正在听你说…", "#ad95ff"),
        "thinking": ("● 正在思考…", "#c1b6ff"),
        "speaking": ("● 正在说话", "#a3d3ff"),
    }

    def _set_state(self, kind: str) -> None:
        self.ui_state = kind
        text, color = self.STATE_TEXT.get(kind, self.STATE_TEXT["idle"])
        self.state_pill.setText(text)
        self.state_pill.setStyleSheet(self._pill_style(color))
        self.mic_btn.setText("暂停聆听" if self.mic_on else "开始对话")
        self.interrupt_btn.setVisible(kind in {"thinking", "speaking"})

    def _update_metrics_text(self) -> None:
        if not self.ready:
            self.metrics_text = "正在启动后端…"
        else:
            parts = [
                "模型 " + self.info.get("model", "deepseek-flash"),
                "ASR " + ("本地流式+离线校正" if self.info.get("asr_loaded") else "未加载"),
                "TTS " + ("本地 VITS" if self.info.get("tts_loaded") else "未加载"),
                "VAD " + ("Silero" if self.info.get("vad_loaded") else "能量门限"),
                "唤醒词门控 " + ("开启" if self.info.get("wake_required", self.wake_required) else "关闭"),
            ]
            m = self.metrics
            if m.get("first_audio_ms") is not None:
                parts.append("语音结束→首音 " + str(int(round(m["first_audio_ms"]))) + " ms")
            if m.get("audio_ms") is not None:
                parts.append("语音时长 " + f"{m['audio_ms'] / 1000:.1f} s")
            if m.get("refine_ms"):
                parts.append("DeepSeek校正 " + str(m["refine_ms"]) + " ms")
            self.metrics_text = "  ·  ".join(parts)
        if self.settings_window is not None:
            self.settings_window.metrics_label.setText(self.metrics_text)

    # ------------------------------------------------------------------ backend events
    def _poll_backend(self) -> None:
        if self._closing:
            return
        try:
            for _ in range(200):
                ev = self.backend.ui_queue.get_nowait()
                self._handle_event(ev)
        except queue.Empty:
            pass
        except Exception:
            self.log.exception("UI event handling failed")

    def _sync_settings(self) -> None:
        sw = self.settings_window
        if sw is None:
            return
        sw._updating = True
        try:
            sw.wake_chk.setChecked(bool(self.wake_required))
            sw.barge_chk.setChecked(bool(self.barge_in_voice))
        finally:
            sw._updating = False

    def _handle_event(self, ev: dict) -> None:
        t = ev.get("type")
        sw = self.settings_window
        if t == "error":
            try:
                diag.log_event("error", "event", scope=ev.get("scope"),
                               message=str(ev.get("message") or "")[:400])
            except Exception:
                pass
        try:
            self.transcript_window.on_event(ev)
        except Exception:
            pass
        if t == "loading":
            self._show_loading_pill()
        elif t == "window_command":
            action = str(ev.get("action") or "")
            diag.log_event("window", "command", action=action)
            if action == "minimize":
                self.showMinimized()
            elif action == "hide_to_tray":
                self.hide_to_background()
            elif action == "restore":
                self.show_from_background()
        elif t == "ready":
            self.ready = True
            self.info = ev
            try:
                diag.log_event("app", "ready", model=ev.get("model"),
                               asr_loaded=ev.get("asr_loaded"), tts_loaded=ev.get("tts_loaded"),
                               vad_loaded=ev.get("vad_loaded"), mic_on=bool(ev.get("mic_on")),
                               wake_required=bool(ev.get("wake_required")),
                               barge_in_voice=bool(ev.get("barge_in_voice")),
                               screen=ev.get("screen"))
            except Exception:
                pass
            self.wake_required = bool(ev.get("wake_required", False))
            self.barge_in_voice = bool(ev.get("barge_in_voice", False))
            self._sync_settings()
            self._update_metrics_text()
            self._set_state("idle")
            if ev.get("audio_error"):
                self.show_toast("音频输出不可用：" + str(ev.get("audio_error")), 5000)
            if not ev.get("vad_loaded"):
                self.show_toast("Silero VAD 未加载，已退回能量检测，旁音过滤效果会降低。", 5000)
            self._restore_preferences_on_ready()
            try:
                from app.config import get_api_config
                if not get_api_config().get("api_key"):
                    self.show_toast("尚未配置 DeepSeek API Key：请打开 设置 → API 设置 填写并保存。", 6500)
            except Exception:
                pass
        elif t == "mic_devices":
            self.mic_devices = ev.get("devices") or []
            sel = ev.get("selected")
            self.mic_device_index = int(sel) if sel is not None else None
            if sw is not None:
                sw.update_devices()
            if self._restore_mic_pending:
                self._restore_mic_pending = False
                self._apply_saved_mic_settings()
        elif t == "mic_state":
            self.mic_on = bool(ev.get("on"))
            self.mic_btn.setText("暂停聆听" if self.mic_on else "开始对话")
            if self.mic_on:
                self._set_state("capturing" if self.speech_active else "listening")
                self._set_caption("我在听，请说…", "#8e91b9")
                self._transcript_user_closed = False
                self.show_transcript()
            else:
                self.speech_active = False
                self._set_state("idle")
                self._set_caption("已暂停聆听。点“开始对话”继续。", "#8e91b9")
                self._sync_settings_level(0.0)
                if sw is not None:
                    sw.level_label.setText("电平 —")
                self.transcript_window.schedule_hide(1200)
        elif t == "speech_started":
            self.speech_active = True
            self.mic_silent = False
            self._set_caption("正在听…", ACCENT)
            self._set_state("capturing")
            self.show_transcript()
        elif t == "asr_partial":
            self._set_caption(ev.get("text") or "正在听…", ACCENT)
            self.show_transcript()
        elif t == "asr_final":
            self._set_caption(ev.get("text") or "（没有听清）", TEXT)
            self.speech_active = False
            self.show_transcript()
        elif t == "utterance_ignored":
            self.speech_active = False
            self._set_state("listening" if self.mic_on else "idle")
            self.show_transcript()
            heard = ev.get("text") or ""
            if ev.get("reason") == "not_addressed":
                self._set_caption("已忽略背景闲聊/音乐或噪声" + (f"（听成：“{heard}”）" if heard else "")
                                  + "。有需要请直接说命令，或按住说话。", "#8e91b9")
            else:
                self._set_caption("未命中唤醒词，已忽略" + (f"（听成：“{heard}”）" if heard else "")
                                  + "。说“小飞/SkyDive”、按住说话，或在设置里关闭唤醒词门控。", "#8e91b9")
            self.transcript_window.schedule_hide(2200)
        elif t == "user_text":
            self.chat_view.add_user(ev.get("text", ""))
            self.current_assistant_turn = None
            self._set_state("thinking")
            self._set_caption("正在理解你的意思…", "#8e91b9")
            self.show_transcript()
        elif t == "assistant_delta":
            tid = ev.get("turn_id")
            if tid in self.dead_turns:
                return
            self.active_turn_id = tid
            if self.current_assistant_turn != tid:
                self.chat_view.start_assistant(tid)
                self.current_assistant_turn = tid
            self.chat_view.add_delta(ev.get("text", ""))
            self.show_transcript()
            if self.ui_state != "speaking":
                self._set_state("thinking")
        elif t == "audio_meta":
            if not self.speech_active and ev.get("turn_id") not in self.dead_turns:
                self._set_state("speaking")
        elif t == "playing_state":
            if ev.get("playing"):
                if not ev.get("speech_active") and self.ui_state != "capturing":
                    self._set_state("speaking")
            elif self.ui_state == "speaking":
                self._set_state("listening" if self.mic_on else "idle")
            if not ev.get("playing"):
                # Hide shortly after the AI answer has finished playing. The caption
                # reschedules itself if the app is still listening/thinking/speaking.
                self.transcript_window.schedule_hide(700)
        elif t == "turn_cancelled":
            tid = ev.get("turn_id")
            if tid is not None:
                self.dead_turns.add(tid)
            if self.current_assistant_turn == tid:
                self.chat_view.mark_interrupted()
                self.current_assistant_turn = None
            self.active_turn_id = None
            if not self.speech_active:
                self._set_state("listening" if self.mic_on else "idle")
            self.transcript_window.schedule_hide(1200)
        elif t == "tool_call":
            names = {"start_demo_task": "正在启动后台演示任务…",
                     "cancel_background_task": "正在取消后台任务…",
                     "list_background_tasks": "正在查看后台任务真实进度…"}
            if ev.get("name") in names:
                self.chat_view.add_system(names[ev["name"]])
        elif t == "screen_action":
            self._handle_screen_action(ev)
        elif t == "screen_state":
            self._handle_screen_state(ev)
        elif t == "screen_preview":
            self._apply_preview(ev)
        elif t == "task_update":
            pass
        elif t == "metrics":
            self.metrics = ev.get("metrics") or {}
            self._update_metrics_text()
        elif t == "meter":
            self._rms = float(ev.get("rms") or 0.0)
            self._threshold = float(ev.get("threshold") or 0.003)
            self.speech_active = bool(ev.get("speech_active"))
            ratio = min(1.0, self._rms / max(self._threshold * 4.0, 0.008))
            if sw is not None:
                sw.level_meter.set_level(ratio, self.speech_active)
                sw.level_label.setText(
                    f"电平 {self._rms:.4f} · 阈值 {self._threshold:.4f}" + (" · 收音中" if self.speech_active else "")
                )
        elif t == "mic_silent":
            self.mic_silent = bool(ev.get("silent"))
            if self.mic_silent and self.mic_on and not self.speech_active:
                self._set_caption("没有检测到声音：请在设置里换一个输入设备，或按住“按住说话”", TEXT)
        elif t == "settings_state":
            self.wake_required = bool(ev.get("wake_required"))
            self.barge_in_voice = bool(ev.get("barge_in_voice"))
            self.info["wake_required"] = self.wake_required
            self.info["barge_in_voice"] = self.barge_in_voice
            self._sync_settings()
            self._update_metrics_text()
        elif t == "toast":
            self.show_toast(ev.get("text", ""))
        elif t == "error":
            self.chat_view.add_system("出错了：" + (ev.get("message") or "未知错误"), "error")
            self.show_toast("出错了：" + (ev.get("message") or "未知错误"), 4200)
        elif t == "reset_done":
            self.dead_turns.clear()
            self.active_turn_id = None
            self.current_assistant_turn = None
            self.chat_view.clear_chat()
            self._set_state("listening" if self.mic_on else "idle")
            self.show_toast("已开始新会话")
        elif t == "interrupted":
            if self.ui_state == "speaking":
                self._set_state("listening" if self.mic_on else "idle")
        elif t == "fatal":
            self.chat_view.add_system(ev.get("message", "后端异常退出"), "error")
            self.show_toast(ev.get("message", "后端异常退出"), 6000)

    def _handle_screen_state(self, ev: dict) -> None:
        s = self.screen
        prev_enabled = bool(s.get("enabled"))
        prev_allow = bool(s.get("allow_input"))
        s["available"] = bool(ev.get("available"))
        s["enabled"] = bool(ev.get("enabled"))
        s["allow_input"] = bool(ev.get("allow_input"))
        s["monitors"] = ev.get("monitors") or []
        s["active_monitor"] = int(ev.get("active_monitor") or 1)
        if s["enabled"]:
            self.overlay.show_overlay()
        else:
            self.overlay.hide_overlay()
            self._screen_pixmap = None
            self._screen_marker = None
            self._screen_meta_text = "截图仅在共享期间采集并发送给 DeepSeek；停止共享后隐藏并清除历史截图。"
            s["width"] = 0
            s["height"] = 0
        # Persist state changes that happen after startup (e.g. reset stops sharing,
        # backend revokes input permission). Ignore the initial disabled state so a
        # saved "screen_shared=True" is not overwritten before restoration runs.
        if prev_enabled and not s["enabled"]:
            self.prefs.update(screen_shared=False, allow_input=False)
            self._restore_share_waiting = False
            self._restore_allow_pending = False
        elif prev_enabled and prev_allow != s["allow_input"]:
            self.prefs.update(allow_input=s["allow_input"])
        # If saved settings included screen-sharing + allowed input, only enable
        # allow_input after the share has actually succeeded. The first disabled
        # screen_state is the initial pre-restore snapshot; a second one means the
        # start request failed, so drop the pending allow instead of auto-enabling
        # it later on a manual share click.
        if self._restore_share_waiting:
            if s["enabled"]:
                if self._restore_allow_pending:
                    self.backend.post({"type": "allow_input", "value": True})
                self._restore_share_waiting = False
                self._restore_allow_pending = False
            else:
                self._restore_share_disabled_events += 1
                if self._restore_share_disabled_events >= 2:
                    self._restore_share_waiting = False
                    self._restore_allow_pending = False
        sw = self.settings_window
        if sw is not None:
            sw._sync_screen()

    def _apply_preview(self, ev: dict) -> None:
        try:
            raw = base64.b64decode(ev["jpeg_base64"])
            pix = QPixmap()
            if not pix.loadFromData(raw):
                raise ValueError("JPEG decode failed")
            self._screen_pixmap = pix
        except Exception:
            self.log.exception("decode preview failed")
            return
        s = self.screen
        s.update(width=int(ev.get("width") or 0), height=int(ev.get("height") or 0),
                 left=int(ev.get("left") or 0), top=int(ev.get("top") or 0),
                 cursor_x=int(ev.get("cursor_x") or 0), cursor_y=int(ev.get("cursor_y") or 0),
                 active_monitor=int(ev.get("monitor") or 1))
        self._screen_marker = None
        self._screen_meta_text = (
            f"显示器 {s['active_monitor']} · {s['width']}×{s['height']} · 用户鼠标 "
            f"({ev.get('cursor_x', 0)},{ev.get('cursor_y', 0)}) · 截图会发送给 DeepSeek"
        )
        sw = self.settings_window
        if sw is not None:
            sw.preview.set_pixmap(self._screen_pixmap)
            sw.preview.set_marker(None)
            sw.screen_meta_label.setText(self._screen_meta_text)

    def _handle_screen_action(self, ev: dict) -> None:
        name = ev.get("name")
        a = ev.get("arguments") or {}
        cur = ev.get("ai_cursor")
        if isinstance(cur, dict) and "x" in cur and "y" in cur:
            self.overlay.move_to(int(cur["x"]), int(cur["y"]),
                                 pulse=name in {"mouse_click", "mouse_drag", "mouse_scroll", "mouse_move"})
        if name == "mouse_click":
            if isinstance(a.get("x"), (int, float)):
                self._show_marker(int(a["x"]), int(a.get("y", 0)))
                self.chat_view.add_system(f"AI 点击屏幕 ({a.get('x')}, {a.get('y')})", "action")
        elif name == "mouse_drag":
            if isinstance(a.get("to_x"), (int, float)):
                self._show_marker(int(a["to_x"]), int(a.get("to_y", 0)))
            self.chat_view.add_system(f"AI 拖动鼠标 ({a.get('from_x')}, {a.get('from_y')}) → ({a.get('to_x')}, {a.get('to_y')})", "action")
        elif name == "mouse_scroll":
            self.chat_view.add_system("AI 在屏幕上向" + ("上" if a.get("direction") == "up" else "下") + "滚动", "action")
        elif name == "keyboard_type":
            text = str(a.get("text") or "")
            self.chat_view.add_system("AI 输入文字：" + text[:30] + ("…" if len(text) > 30 else ""), "action")
        elif name == "keyboard_press":
            self.chat_view.add_system("AI 按键：" + str(a.get("keys") or ""), "action")

    def _show_marker(self, x: int, y: int) -> None:
        if not self.screen.get("width") or not self.screen.get("height"):
            return
        self._screen_marker = (x, y, self.screen["width"], self.screen["height"])
        sw = self.settings_window
        if sw is not None:
            sw.preview.set_marker(*self._screen_marker)

    # ------------------------------------------------------------------ tray / background
    def _setup_tray(self) -> None:
        """Keep SkyDive ready in the system tray after closing/minimizing the window."""
        self._tray = None
        try:
            if not QSystemTrayIcon.isSystemTrayAvailable():
                return
            tray = QSystemTrayIcon(QIcon(str(ROOT / "assets" / "skydive.ico")), self)
            tray.setToolTip("SkyDive DeepSeek · 后台运行中")
            menu = QMenu(self)
            menu.setStyleSheet(
                "QMenu { background: #171830; color: #f4f3ff; border: 1px solid #3e4582;"
                " padding: 6px; border-radius: 10px; }"
                "QMenu::item { padding: 7px 20px; border-radius: 6px; }"
                "QMenu::item:selected { background: #3b3d7e; }"
                "QMenu::separator { height: 1px; background: #3e4582; margin: 5px 8px; }"
            )
            show_action = QAction("显示主窗口", menu)
            show_action.triggered.connect(self.show_from_background)
            quit_action = QAction("退出 SkyDive", menu)
            quit_action.triggered.connect(self.quit_application)
            menu.addAction(show_action)
            menu.addSeparator()
            menu.addAction(quit_action)
            tray.setContextMenu(menu)
            tray.activated.connect(self._on_tray_activated)
            self._tray_menu = menu
            self._tray_show_action = show_action
            self._tray_quit_action = quit_action
            tray.show()
            self._tray = tray
        except Exception as exc:
            try:
                self.log.warning("system tray unavailable: %s", exc)
            except Exception:
                pass
            self._tray = None

    def _on_tray_activated(self, reason) -> None:
        try:
            if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
                self.show_from_background()
        except Exception:
            pass

    def show_from_background(self) -> None:
        """Restore the main window (tray click, tray menu, or a second launch)."""
        if getattr(self, "_closing", False):
            return
        try:
            if self.isMinimized():
                self.showNormal()
            else:
                self.show()
            self.raise_()
            self.activateWindow()
            import ctypes
            hwnd = int(self.winId())
            user32 = ctypes.windll.user32
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        except Exception:
            pass

    def hide_to_background(self) -> None:
        """X / Alt+F4 hides all SkyDive UI but keeps the backend and tray alive."""
        if getattr(self, "_closing", False):
            return
        for attr in ("settings_window", "skills_window", "shortcuts_window", "api_window",
                     "diagnostics_window", "input_window"):
            win = getattr(self, attr, None)
            if win is not None:
                try:
                    win.hide()
                except Exception:
                    pass
        self.hide()
        if self._tray is not None:
            if not self._tray_notice_shown:
                self._tray_notice_shown = True
                try:
                    self._tray.showMessage(
                        "SkyDive 仍在后台运行",
                        "点托盘图标可重新打开窗口；右键托盘图标 → 退出 SkyDive 可完全退出。",
                        QSystemTrayIcon.Information, 3800,
                    )
                except Exception:
                    pass
        else:
            # Fallback if the tray is unavailable: keep a taskbar window instead of vanishing.
            try:
                self.showMinimized()
            except Exception:
                pass
            self.show_toast("系统托盘不可用，已最小化到任务栏")

    def quit_application(self) -> None:
        """Real exit, only from the tray menu (or an explicit programmatic call)."""
        self._force_quit = True
        self.close()

    # ------------------------------------------------------------------ shutdown
    def shutdown(self) -> None:
        if getattr(self, "_closing", False):
            return
        self._closing = True
        try:
            self._hotkey.stop()
        except Exception:
            pass
        try:
            if self._tray is not None:
                self._tray.hide()
        except Exception:
            pass
        try:
            self._timer.stop()
            self._toast_timer.stop()
        except Exception:
            pass
        try:
            self.overlay.close()
        except Exception:
            pass
        try:
            self.input_window.close()
        except Exception:
            pass
        try:
            self.transcript_window.close()
        except Exception:
            pass
        if self.settings_window is not None:
            try:
                self.settings_window.close()
            except Exception:
                pass
        if self.diagnostics_window is not None:
            try:
                self.diagnostics_window.close()
            except Exception:
                pass
        if self.skills_window is not None:
            try:
                self.skills_window.close()
            except Exception:
                pass
        if self.api_window is not None:
            try:
                self.api_window.close()
            except Exception:
                pass
        if self.shortcuts_window is not None:
            try:
                self.shortcuts_window.close()
            except Exception:
                pass
        try:
            self.backend.post({"type": "interrupt"})
        except Exception:
            pass
        self.backend.shutdown()

    def closeEvent(self, event) -> None:
        if getattr(self, "_force_quit", False) or getattr(self, "_closing", False):
            self.shutdown()
            event.accept()
            app = QApplication.instance()
            if app is not None:
                app.quit()
            return
        # Clicking X / Alt+F4 parks SkyDive in the tray; backend, mic state and AI
        # cursor stay alive. Use the tray menu's “退出 SkyDive” for a real exit.
        event.ignore()
        self.hide_to_background()


def _instance_server_name() -> str:
    user = re.sub(r"[^A-Za-z0-9_.-]+", "_", getpass.getuser() or "user")
    return f"SkyDiveDeepSeek-Desktop-{user}"


def _notify_existing_instance(name: str) -> bool:
    """If another SkyDive owns the tray, ask it to show its window and exit this launch."""
    try:
        sock = QLocalSocket()
        sock.connectToServer(name)
        if not sock.waitForConnected(350):
            return False
        # The second launch is the foreground process; let the first one raise its window.
        try:
            import ctypes
            ctypes.windll.user32.AllowSetForegroundWindow(-1)
        except Exception:
            pass
        sock.write(b"show\n")
        sock.flush()
        sock.waitForBytesWritten(350)
        sock.disconnectFromServer()
        return True
    except Exception:
        return False


def _accept_instance_connection(server, window) -> None:
    try:
        while server.hasPendingConnections():
            sock = server.nextPendingConnection()
            if sock is not None:
                try:
                    sock.readAll()
                except Exception:
                    pass
                sock.disconnectFromServer()
                sock.deleteLater()
    except Exception:
        pass
    window.show_from_background()


def main() -> None:
    setup_logging()
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setApplicationName("SkyDive DeepSeek")
    app.setWindowIcon(QIcon(str(ROOT / "assets" / "skydive.ico")))
    # Keep the process alive in the tray even when the main window is hidden/closed.
    app.setQuitOnLastWindowClosed(False)
    font = QFont(FONT)
    font.setPixelSize(13)
    app.setFont(font)
    app.setStyleSheet(QSS)
    server_name = _instance_server_name()
    if _notify_existing_instance(server_name):
        return
    server = QLocalServer()
    if not server.listen(server_name):
        QLocalServer.removeServer(server_name)
        if not server.listen(server_name):
            server = None
    window = SkyDiveWindow()
    if server is not None:
        server.newConnection.connect(lambda: _accept_instance_connection(server, window))
    app.aboutToQuit.connect(window.shutdown)
    window.show()
    try:
        sys.exit(app.exec())
    finally:
        if server is not None:
            server.close()


if __name__ == "__main__":
    main()
