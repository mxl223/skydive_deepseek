"""SkyDive DeepSeek native desktop UI — compact Tkinter window + settings panel."""
from __future__ import annotations

import base64
import ctypes
import io
import logging
import queue
import sys
import time
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import ttk

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:  # physical-pixel coordinates on high-DPI screens
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

import numpy as np  # noqa: E402
from PIL import Image, ImageDraw, ImageFilter, ImageTk  # noqa: E402

from desktop.backend import DesktopBackend  # noqa: E402

# —— 浮光 · 玫瑰（灵感来源：xiaxia-motion/xiaxia-motion-library 第32期「16种浮光UI」）——
# 深黑底 + 有厚度的半透明玻璃 + 底缘柔光 + 玫瑰高光；语义色名保留给事件逻辑复用。
BG = "#09070b"
BG2 = "#120b13"
PANEL = "#170e17"
PANEL2 = "#2a1423"
PANEL3 = "#1b101a"
BORDER = "#3b2035"
TEXT = "#fff4fa"
MUTED = "#d8b7c9"
DIM = "#9e7c91"
CYAN = "#ff7fbe"
GREEN = "#ffc2df"
AMBER = "#ffd6a3"
DANGER = "#ff6a87"
ACCENT = "#ff79bd"
ACCENT2 = "#ffb1d4"
ACCENT_RGB = (255, 118, 183)
GLASS_TOP = (41, 25, 38)
GLASS_BOTTOM = (23, 14, 22)
FONT = "Microsoft YaHei UI"
MONO = "Cascadia Code"


def setup_logging() -> None:
    logdir = ROOT / "logs"
    logdir.mkdir(exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.FileHandler(logdir / "desktop.log", encoding="utf-8"), logging.StreamHandler()],
    )


def _rgb(color) -> tuple[int, int, int]:
    if isinstance(color, (tuple, list)):
        return int(color[0]), int(color[1]), int(color[2])
    h = str(color).strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _rounded_mask(w: int, h: int, box, radius: float, ss: int = 3) -> Image.Image:
    """Anti-aliased rounded-rectangle coverage mask."""
    m = Image.new("L", (w * ss, h * ss), 0)
    ImageDraw.Draw(m).rounded_rectangle(tuple(int(round(v * ss)) for v in box),
                                         radius=max(1, int(round(radius * ss))), fill=255)
    return m.resize((w, h), Image.Resampling.LANCZOS)


def _glass_photo(w: int, h: int, *, radius: float = 24, bg: str = BG,
                 glow: float = 0.24) -> ImageTk.PhotoImage:
    """浮光玻璃卡片：深黑底、底缘玫瑰背光、淡粉上沿高光、圆角细边。"""
    w, h = max(int(w), 12), max(int(h), 12)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    accent = np.array(ACCENT_RGB, dtype=np.float32)
    base = np.empty((h, w, 3), dtype=np.float32)
    base[:] = np.array(_rgb(bg), dtype=np.float32)
    # 右下方玫瑰色柔光，与大圆角玻璃面板的底缘背光（参考 32-afterglow.js .skin）
    g1 = np.exp(-(((xx - 0.80 * w) / (0.56 * w)) ** 2 + ((yy - 1.04 * h) / (0.62 * h)) ** 2))
    g2 = np.exp(-(((xx - 0.97 * w) / (0.24 * w)) ** 2 + ((yy + 0.02 * h) / (0.44 * h)) ** 2))
    glow = glow * 1.35
    base += accent[None, None, :] * (g1[..., None] * glow + g2[..., None] * glow * 0.26)
    mask = np.asarray(_rounded_mask(w, h, (1, 1, w - 1, h - 1), radius), dtype=np.float32) / 255.0
    # 卡面：上缘略亮、下缘转深，让玻璃有厚度
    t = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None, None]
    fill = (np.array(GLASS_TOP, dtype=np.float32)[None, None, :] * (1 - t)
            + np.array(GLASS_BOTTOM, dtype=np.float32)[None, None, :] * t)
    # 下缘内部透光
    under = np.exp(-(((xx - 0.5 * w) / (0.52 * w)) ** 2 + ((yy - 1.02 * h) / (0.48 * h)) ** 2))
    fill = fill + accent[None, None, :] * under[..., None] * 0.24
    arr = base * (1 - mask[..., None]) + fill * mask[..., None]
    # 细边与顶缘 specular
    inner = np.asarray(_rounded_mask(w, h, (2, 2, w - 2, h - 2), max(1, radius - 1)), dtype=np.float32) / 255.0
    border = np.clip(mask - inner, 0.0, 1.0)
    arr = arr * (1 - border[..., None] * 0.34) + np.array([255, 233, 245], dtype=np.float32) * border[..., None] * 0.34
    spec = np.exp(-(((yy - 1.8) / 1.2) ** 2)) * np.exp(-(((xx - 0.42 * w) / (0.42 * w)) ** 2))
    arr += np.array([255, 240, 248], dtype=np.float32) * spec[..., None] * 0.08 * mask[..., None]
    img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGB")
    return ImageTk.PhotoImage(img)


def _pill_photo(w: int, h: int, *, style: str, hover: bool, pressed: bool, bg) -> ImageTk.PhotoImage:
    """浮光胶囊按钮背景：玫瑰高光、下缘柔光、白字玻璃或渐变强调。"""
    w, h = max(int(w), 12), max(int(h), 12)
    gap = 6
    box = (gap, gap, w - gap - 1, h - gap - 1)
    radius = max(4.0, (box[3] - box[1]) / 2.0)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    accent = np.array(ACCENT_RGB, dtype=np.float32)
    base = np.empty((h, w, 3), dtype=np.float32)
    base[:] = np.array(_rgb(bg), dtype=np.float32)
    disabled = style == "disabled"
    if not disabled:
        # soft bottom/elevated glow outside the pill
        g = np.exp(-(((xx - w * 0.5) / (w * 0.45)) ** 2 + ((yy - h * 0.70) / (h * 0.34)) ** 2))
        strength = 0.35 if style == "accent" else (0.25 if style == "danger" else 0.15)
        base += accent[None, None, :] * (g[..., None] * strength)
    mask_img = _rounded_mask(w, h, box, radius)
    mask = np.asarray(mask_img, dtype=np.float32) / 255.0
    t = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None, None]
    if style == "accent":
        top = np.array([255, 139, 200] if hover else [255, 122, 188], dtype=np.float32)
        bot = np.array([238, 79, 160] if hover else [231, 60, 148], dtype=np.float32)
        if pressed:
            top, bot = top - 18, bot - 18
        border_col = np.array([255, 241, 249], dtype=np.float32)
        border_a = 0.42
    elif style == "danger":
        top = np.array([86, 34, 52] if hover else [73, 29, 46], dtype=np.float32)
        bot = np.array([52, 20, 34], dtype=np.float32)
        if pressed:
            top, bot = top - 12, bot - 12
        border_col = np.array([255, 189, 214], dtype=np.float32)
        border_a = 0.38
    elif style == "disabled":
        top = np.array([31, 21, 30], dtype=np.float32)
        bot = np.array([23, 15, 23], dtype=np.float32)
        border_col = np.array([255, 225, 240], dtype=np.float32)
        border_a = 0.08
    else:
        top = np.array([78, 43, 68] if hover else [62, 34, 54], dtype=np.float32)
        bot = np.array([44, 24, 39] if hover else [33, 18, 31], dtype=np.float32)
        if pressed:
            top, bot = top - 10, bot - 8
        border_col = np.array([255, 230, 244], dtype=np.float32)
        border_a = 0.30 if hover else 0.19
    fill = top[None, None, :] * (1 - t) + bot[None, None, :] * t
    # top-left glass highlight
    fill = fill + np.array([255, 238, 248], dtype=np.float32) * np.exp(-(((yy - h * 0.25) / (h * 0.17)) ** 2))[..., None] * 0.10
    arr = base * (1 - mask[..., None]) + fill * mask[..., None]
    inner = np.asarray(_rounded_mask(w, h, (box[0] + 1, box[1] + 1, box[2] - 1, box[3] - 1),
                                      max(1.0, radius - 1.0)), dtype=np.float32) / 255.0
    border = np.clip(mask - inner, 0.0, 1.0)
    arr = arr * (1 - border[..., None] * border_a) + border_col * border[..., None] * border_a
    img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGB")
    return ImageTk.PhotoImage(img)


class GlassCard(tk.Frame):
    """A frame with a soft rose backlit glass background drawn behind its children."""

    def __init__(self, parent, *, radius: int = 24, glow: float = 0.24, **kwargs):
        self._card_bg = kwargs.pop("bg", BG)
        super().__init__(parent, bg=PANEL, highlightthickness=0, bd=0, **kwargs)
        self._radius = radius
        self._glow = glow
        self._canvas = tk.Canvas(self, bg=self._card_bg, highlightthickness=0, bd=0)
        self._canvas.place(x=0, y=0, relwidth=1, relheight=1)
        self._photo = None
        self._render_job = None
        self.bind("<Configure>", self._on_configure, add="+")

    def _on_configure(self, event) -> None:
        if self._render_job:
            try:
                self.after_cancel(self._render_job)
            except Exception:
                pass
        w, h = int(event.width), int(event.height)
        self._render_job = self.after(25, lambda: self._render(w, h))

    def _render(self, w: int, h: int) -> None:
        self._render_job = None
        if getattr(self, "_closing", False):
            return
        if w < 8 or h < 8:
            return
        try:
            self._photo = _glass_photo(w, h, radius=self._radius, bg=self._card_bg, glow=self._glow)
            self._canvas.delete("all")
            self._canvas.create_image(0, 0, anchor="nw", image=self._photo)
            try:
                self._canvas.tk.call("lower", self._canvas._w)
            except Exception:
                pass
        except Exception:
            logging.getLogger("skydive.desktop").exception("glass card render failed")


class GlowButton(tk.Canvas):
    """浮光胶囊按钮：自绘玻璃/玫瑰渐变背景，保留 text/state/command/pack 等常用接口。"""

    def __init__(self, parent, text: str, command=None, *, style: str = "glass",
                 small: bool = False, **kwargs) -> None:
        try:
            bg = parent.cget("bg")
        except Exception:
            bg = PANEL
        super().__init__(parent, bg=bg, highlightthickness=0, bd=0, cursor="hand2", **kwargs)
        self._bg_color = bg
        self._text = str(text)
        self._command = command
        self._style = style or "glass"
        self._small = bool(small)
        self._state = "normal"
        self._hover = False
        self._pressed = False
        self._photo = None
        self._font = tkfont.Font(family=FONT, size=9 if small else 10,
                                 weight="bold" if self._style in {"accent", "danger"} else "normal")
        self._restyle()
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)

    def _restyle(self) -> None:
        disabled = self._state == "disabled"
        style = "disabled" if disabled else self._style
        weight = "bold" if style in {"accent", "danger"} else "normal"
        self._font.configure(size=9 if self._small else 10, weight=weight)
        padx = 13 if self._small else 18
        base_h = 34 if self._small else 42
        gap = 6
        text_w = self._font.measure(self._text or " ")
        w = text_w + 2 * padx + 2 * gap
        h = base_h + 2 * gap
        tk.Canvas.configure(self, width=w, height=h)
        self._photo = _pill_photo(w, h, style=style, hover=self._hover, pressed=self._pressed, bg=self._bg_color)
        self.delete("all")
        self.create_image(0, 0, anchor="nw", image=self._photo)
        if disabled:
            fg = "#8d7084"
        elif style == "accent":
            fg = "#fff7fb"
        elif style == "danger":
            fg = "#ffd7e5"
        else:
            fg = "#fff0f8"
        self.create_text(w / 2.0, h / 2.0 - 0.5, text=self._text, fill=fg, font=self._font)

    def _on_enter(self, _event=None) -> None:
        if self._state == "normal":
            self._hover = True
            self._restyle()

    def _on_leave(self, _event=None) -> None:
        self._hover = False
        self._pressed = False
        self._restyle()

    def _on_press(self, _event=None) -> None:
        if self._state == "normal":
            self._pressed = True
            self._hover = True
            self._restyle()

    def _on_release(self, _event=None) -> None:
        was_pressed = self._pressed
        self._pressed = False
        self._restyle()
        if was_pressed and self._hover and self._state == "normal" and self._command is not None:
            self._command()

    def configure(self, cnf=None, **kwargs):
        if isinstance(cnf, str):
            if cnf in {"text", "state", "style"}:
                return self.cget(cnf)
            return tk.Canvas.cget(self, cnf)
        if isinstance(cnf, dict):
            kwargs = {**cnf, **kwargs}
        changed = False
        if "text" in kwargs:
            self._text = str(kwargs.pop("text"))
            changed = True
        if "style" in kwargs:
            self._style = kwargs.pop("style") or "glass"
            changed = True
        if "state" in kwargs:
            self._state = "disabled" if str(kwargs.pop("state")) == "disabled" else "normal"
            changed = True
        # The old UI handlers pass Tk.Button colors; the pill palette handles these itself.
        for ignored in ("bg", "fg", "activebackground", "activeforeground", "disabledforeground"):
            kwargs.pop(ignored, None)
        if changed:
            self._restyle()
        return None

    config = configure

    def cget(self, key):
        if key == "text":
            return self._text
        if key == "state":
            return self._state
        if key == "style":
            return self._style
        return tk.Canvas.cget(self, key)


class AiCursorOverlay:
    """Click-through topmost window drawing the AI's own cursor, separate from the real mouse."""

    KEY_COLOR = "#010203"

    def __init__(self, master: tk.Tk) -> None:
        self.master = master
        self.top = tk.Toplevel(master)
        self.top.withdraw()
        self.top.overrideredirect(True)
        self.top.configure(bg=self.KEY_COLOR)
        self.top.attributes("-topmost", True)
        try:
            self.top.attributes("-transparentcolor", self.KEY_COLOR)
        except Exception:
            pass
        u = ctypes.windll.user32
        self.left = u.GetSystemMetrics(76)
        self.top_y = u.GetSystemMetrics(77)
        self.width = max(u.GetSystemMetrics(78), 1)
        self.height = max(u.GetSystemMetrics(79), 1)
        self.top.geometry(f"{self.width}x{self.height}+{self.left}+{self.top_y}")
        self.canvas = tk.Canvas(self.top, width=self.width, height=self.height, bg=self.KEY_COLOR,
                                highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.top.update_idletasks()
        self._make_click_through()
        self.visible = False
        self.x = 0
        self.y = 0
        self._pulse_after = None

    def _make_click_through(self) -> None:
        try:
            u = ctypes.windll.user32
            hwnd = u.GetParent(self.top.winfo_id()) or self.top.winfo_id()
            GWL_EXSTYLE = -20
            style = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
            u.SetWindowLongW(hwnd, GWL_EXSTYLE, style | 0x80000 | 0x20 | 0x80 | 0x08000000)
        except Exception:
            logging.getLogger("skydive.desktop").exception("AI cursor click-through style failed")

    def show(self) -> None:
        self.visible = True
        self.top.deiconify()
        self.top.lift()
        try:
            self.top.attributes("-topmost", True)
        except Exception:
            pass
        self._draw()

    def hide(self) -> None:
        self.visible = False
        self.top.withdraw()

    def move_to(self, gx: int, gy: int, pulse: bool = False) -> None:
        self.x = int(gx) - self.left
        self.y = int(gy) - self.top_y
        self._draw()
        if pulse:
            self.canvas.delete("pulse")
            r = 13
            self.canvas.create_oval(self.x - r, self.y - r, self.x + r, self.y + r,
                                    outline=AMBER, width=2.5, tags="pulse")
            if self._pulse_after:
                try:
                    self.master.after_cancel(self._pulse_after)
                except Exception:
                    pass
            self._pulse_after = self.master.after(550, lambda: self.canvas.delete("pulse"))

    def _draw(self) -> None:
        if not self.visible:
            return
        self.canvas.delete("cursor")
        x, y = self.x, self.y
        pts = [x, y, x, y + 24, x + 6.5, y + 18.5, x + 11, y + 28, x + 15, y + 26,
               x + 10.5, y + 16.5, x + 19, y + 16.5]
        self.canvas.create_polygon(pts, fill=AMBER, outline="#10233a", width=1.5, tags="cursor")
        self.canvas.create_rectangle(x + 21, y + 9, x + 53, y + 29, fill=AMBER, outline="#10233a",
                                     width=1.2, tags="cursor")
        self.canvas.create_text(x + 37, y + 19, text="AI", fill="#241600", font=(FONT, 9, "bold"), tags="cursor")
        self.top.lift()


class DesktopApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.log = logging.getLogger("skydive.desktop")
        self.root.title("SkyDive DeepSeek")
        self.root.configure(bg=BG)
        try:
            self.root.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            dark = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
        except Exception:
            pass
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        w, h = min(920, sw - 80), min(650, sh - 100)
        self.root.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 2)}")
        self.root.minsize(760, 560)
        try:
            self.root.tk.call("tk", "scaling", 1.0)
        except Exception:
            pass

        self.backend = DesktopBackend()
        self.backend.start()
        self.overlay = AiCursorOverlay(root)
        self._after_id = None
        self._closing = False

        self.ready = False
        self.info: dict = {}
        self.ui_state = "idle"
        self.mic_on = False
        self.mic_silent = False
        self.speech_active = False
        self.dead_turns: set[int] = set()
        self.active_turn_id: int | None = None
        self.current_assistant_turn: int | None = None
        self.screen = {
            "available": False, "enabled": False, "allow_input": False,
            "monitors": [], "active_monitor": 1, "width": 0, "height": 0,
            "left": 0, "top": 0, "cursor_x": 0, "cursor_y": 0,
        }
        self.tasks: dict[str, dict] = {}
        self.task_widgets: dict[str, dict] = {}
        self.metrics: dict = {"first_audio_ms": None, "asr_final_ms": None, "audio_ms": None, "refine_ms": 0}
        self.mic_devices: list[dict] = []
        self._mic_label_to_index: dict[str, int] = {}
        self._updating_mic_combo = False
        self._updating_screen_ui = False
        self._updating_settings = False
        self._screen_pil: Image.Image | None = None
        self._screen_photo = None
        self._screen_marker_id = None
        self._screen_placeholder_id = None
        self._toast_after = None
        self._rms = 0.0
        self._threshold = 0.003

        self._build_theme()
        self._build_main()
        self._build_settings_window()
        self.chat_clear()
        self._set_state("idle")
        self._after_id = self.root.after(30, self._poll_backend)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    # ------------------------------------------------------------------ theme / helpers
    def _build_theme(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("Dark.TCombobox", fieldbackground="#1b101a", background="#2a1423",
                        foreground=TEXT, arrowcolor=CYAN, bordercolor=BORDER, lightcolor=BORDER,
                        darkcolor=BORDER, selectbackground="#4a1c38", selectforeground=TEXT, padding=4)
        style.map("Dark.TCombobox", fieldbackground=[("readonly", "#1b101a")], foreground=[("readonly", TEXT)])
        style.configure("Sky.Horizontal.TProgressbar", troughcolor="#1b101a", background=CYAN,
                        bordercolor=BORDER, lightcolor=CYAN, darkcolor=CYAN, thickness=6)

    def _btn(self, parent, text, command=None, bg=PANEL2, fg=TEXT, accent=False, small=False,
             style=None, **kwargs):
        return GlowButton(parent, text, command, style=style or ("accent" if accent else "glass"), small=small)

    def _section(self, parent, title: str) -> tk.Frame:
        box = GlassCard(parent, bg=BG, radius=22, glow=0.22)
        tk.Label(box, text="✦  " + title, bg=PANEL, fg=CYAN, font=(FONT, 10, "bold")).pack(
            anchor="w", padx=14, pady=(12, 4))
        return box

    # ------------------------------------------------------------------ main compact window
    def _build_main(self) -> None:
        # 浮光玻璃顶栏
        hdr = GlassCard(self.root, bg=BG, radius=24, glow=0.22)
        hdr.pack(fill="x", padx=16, pady=(12, 4))
        brand = tk.Frame(hdr, bg=PANEL)
        brand.pack(side="left", padx=(12, 0), pady=7)
        tk.Label(brand, text="✦ SkyDive", bg=PANEL, fg=TEXT, font=(FONT, 15, "bold")).pack(side="left")
        tk.Label(brand, text=" DeepSeek", bg=PANEL, fg=CYAN, font=(FONT, 15, "bold")).pack(side="left")
        self.theme_badge = tk.Label(hdr, text="浮光 · 玫瑰", bg="#281221", fg=ACCENT2,
                                    font=(FONT, 8, "bold"), padx=9, pady=4,
                                    highlightthickness=1, highlightbackground="#5b2344")
        self.theme_badge.pack(side="right", padx=(0, 10), pady=10)
        self.conn_badge = tk.Label(hdr, text="● 启动中…", bg=PANEL, fg=MUTED, font=(FONT, 9))
        self.conn_badge.pack(side="right", padx=(0, 10), pady=10)

        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True, padx=16, pady=(2, 10))

        # chat —— 大圆角玻璃面板 + 暖粉底缘背光
        chat_frame = GlassCard(body, bg=BG, radius=26, glow=0.26)
        chat_frame.pack(fill="both", expand=True)
        chat_frame.grid_rowconfigure(0, weight=1)
        chat_frame.grid_columnconfigure(0, weight=1)
        self.chat = tk.Text(chat_frame, bg=PANEL, fg=TEXT, insertbackground=ACCENT,
                            selectbackground="#5a2446", selectforeground="#ffffff", relief="flat", bd=0,
                            wrap="word", padx=16, pady=10, font=(FONT, 11), state="disabled",
                            highlightthickness=0, spacing1=2, spacing2=3, cursor="arrow", height=14, width=40)
        self.chat.grid(row=0, column=0, sticky="nsew", padx=(8, 0), pady=8)
        sb = tk.Scrollbar(chat_frame, command=self.chat.yview, bg=PANEL2, troughcolor=PANEL,
                          activebackground=CYAN, highlightthickness=0, bd=0, width=9)
        self.chat.configure(yscrollcommand=sb.set)
        sb.grid(row=0, column=1, sticky="ns", padx=(0, 8), pady=8)
        self._configure_chat_tags()

        # live caption (one slim line; wraps when needed)
        self.caption_var = tk.StringVar(value="点“开始对话”后直接说话；键盘、风扇等杂音会被过滤。唤醒词门控可在设置里开启。")
        self.caption = tk.Label(body, textvariable=self.caption_var, bg=BG, fg=MUTED, font=(FONT, 10),
                                anchor="w", justify="left", wraplength=850)
        self.caption.pack(fill="x", padx=5, pady=(8, 2))

        # hidden-by-default text input row (glass capsule)
        self.input_frame = GlassCard(body, bg=BG, radius=24, glow=0.20)
        self.entry = tk.Entry(self.input_frame, bg="#1c111b", fg=TEXT, insertbackground=ACCENT, relief="flat",
                              highlightthickness=1, highlightbackground=BORDER, highlightcolor=CYAN,
                              font=(FONT, 11))
        self.entry.pack(side="left", fill="x", expand=True, ipady=7, padx=(12, 8), pady=8)
        self.entry.bind("<Return>", lambda e: self.on_send())
        self.send_btn = self._btn(self.input_frame, "发送", self.on_send, accent=True, small=True)
        self.send_btn.pack(side="left", padx=(0, 9), pady=5)

        # bottom bar —— 浮光胶囊玻璃条
        self.bottom_bar = GlassCard(body, bg=BG, radius=26, glow=0.28)
        self.bottom_bar.pack(fill="x", pady=(9, 0))
        self.mic_btn = GlowButton(self.bottom_bar, "开始对话", self.on_mic_click, style="glass")
        self.mic_btn.pack(side="left", padx=(10, 0), pady=4)
        self.ptt_btn = GlowButton(self.bottom_bar, "按住说话", None, style="glass")
        self.ptt_btn.pack(side="left", padx=(0, 0), pady=4)
        self.ptt_btn.bind("<ButtonPress-1>", self.on_ptt_down)
        self.ptt_btn.bind("<ButtonRelease-1>", self.on_ptt_up)
        self.stop_btn = self._btn(self.bottom_bar, "■ 打断", self.on_interrupt, small=True, style="danger")
        self.stop_btn.pack(side="left", pady=4)
        self.toggle_input_btn = self._btn(self.bottom_bar, "打字", self.on_toggle_input, small=True)
        self.toggle_input_btn.pack(side="left", pady=4)
        self.settings_btn = self._btn(self.bottom_bar, "设置", self.open_settings, small=True)
        self.settings_btn.pack(side="right", padx=(0, 10), pady=4)
        self.state_label = tk.Label(self.bottom_bar, text="● 空闲", bg=PANEL, fg=MUTED, font=(FONT, 9))
        self.state_label.pack(side="right", padx=(0, 10))

        # toast (floating in main window)
        self.toast_label = tk.Label(self.root, text="", bg="#2a1024", fg="#ffe5f1", font=(FONT, 10),
                                    padx=16, pady=8, highlightthickness=1, highlightbackground="#7a2d5b")

    # ------------------------------------------------------------------ settings window
    def _build_settings_window(self) -> None:
        win = tk.Toplevel(self.root)
        self.settings_win = win
        win.withdraw()
        win.title("SkyDive 设置")
        win.configure(bg=BG)
        win.geometry("590x840")
        try:
            win.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
            dark = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
        except Exception:
            pass
        win.protocol("WM_DELETE_WINDOW", self.close_settings)
        container = tk.Frame(win, bg=BG)
        container.pack(fill="both", expand=True, padx=16, pady=12)

        # --- voice input ---
        sec1 = self._section(container, "语音输入")
        sec1.pack(fill="x", pady=(0, 8))
        row = tk.Frame(sec1, bg=PANEL)
        row.pack(fill="x", padx=12, pady=(0, 6))
        tk.Label(row, text="麦克风", bg=PANEL, fg=MUTED, font=(FONT, 9)).pack(side="left")
        self.device_var = tk.StringVar()
        self.device_combo = ttk.Combobox(row, textvariable=self.device_var, state="readonly",
                                         style="Dark.TCombobox", width=36, font=(FONT, 9))
        self.device_combo.pack(side="left", padx=(10, 0), fill="x", expand=True)
        self.device_combo.bind("<<ComboboxSelected>>", self.on_mic_device_changed)
        self.level_label = tk.Label(sec1, text="电平 —", bg=PANEL, fg=DIM, font=(MONO, 8), anchor="w")
        self.level_label.pack(fill="x", padx=12)
        self.level_canvas = tk.Canvas(sec1, height=7, bg="#1b101a", highlightthickness=0, bd=0)
        self.level_canvas.pack(fill="x", padx=12, pady=(3, 6))
        self.level_canvas.bind("<Configure>", lambda e: self._draw_level())

        self.wake_var = tk.BooleanVar(value=False)
        self.wake_chk = tk.Checkbutton(sec1, text="唤醒词门控：免提时说“SkyDive”或“小飞”才处理（过滤旁人说话）",
                                       variable=self.wake_var, command=self.on_wake_changed, bg=PANEL, fg=MUTED,
                                       activebackground=PANEL, activeforeground=TEXT, selectcolor="#1c1019",
                                       highlightthickness=0, bd=0, font=(FONT, 9), cursor="hand2", anchor="w")
        self.wake_chk.pack(fill="x", padx=10)
        self.barge_var = tk.BooleanVar(value=False)
        self.barge_chk = tk.Checkbutton(sec1, text="播放回答时允许语音打断（建议戴耳机；外放容易自打断）",
                                        variable=self.barge_var, command=self.on_barge_changed, bg=PANEL, fg=MUTED,
                                        activebackground=PANEL, activeforeground=TEXT, selectcolor="#1c1019",
                                        highlightthickness=0, bd=0, font=(FONT, 9), cursor="hand2", anchor="w")
        self.barge_chk.pack(fill="x", padx=10)
        tk.Label(sec1, text="旁音过滤：Silero VAD 只捕捉人声。开启唤醒词门控后，未说“SkyDive/小飞/小菲”的语音会被忽略且不发给 DeepSeek；"
                            "关闭时任何清晰人声都会转写。按住“按住说话”始终直接识别。暂停聆听会立即丢弃正在录的半句话。",
                 bg=PANEL, fg=DIM, font=(FONT, 8), wraplength=520, justify="left").pack(anchor="w", padx=12, pady=(4, 9))

        # --- screen & AI mouse ---
        sec2 = self._section(container, "屏幕共享与 AI 鼠标")
        sec2.pack(fill="x", pady=(0, 8))
        row = tk.Frame(sec2, bg=PANEL)
        row.pack(fill="x", padx=12)
        self.share_btn = self._btn(row, "共享屏幕", self.on_share_click, small=True)
        self.share_btn.pack(side="left")
        self.screen_status = tk.Label(row, text="未开启", bg=PANEL, fg=CYAN, font=(FONT, 9))
        self.screen_status.pack(side="left", padx=(10, 0))
        self.allow_var = tk.BooleanVar(value=False)
        self.allow_chk = tk.Checkbutton(sec2, text="允许 AI 操作鼠标 / 键盘", variable=self.allow_var,
                                        command=self.on_allow_changed, bg=PANEL, fg=MUTED, activebackground=PANEL,
                                        activeforeground=TEXT, selectcolor="#1c1019", highlightthickness=0,
                                        bd=0, font=(FONT, 9), cursor="hand2", disabledforeground=DIM, anchor="w")
        self.allow_chk.pack(fill="x", padx=10, pady=(6, 2))
        self.screen_canvas = tk.Canvas(sec2, width=430, height=236, bg="#100a11", highlightthickness=1,
                                       highlightbackground=BORDER, bd=0)
        self.screen_canvas.pack(padx=12, pady=(4, 4))
        self.screen_canvas.bind("<Configure>", lambda e: self._redraw_screen_preview())
        self._screen_placeholder_id = self.screen_canvas.create_text(215, 118, text="尚未共享屏幕", fill=DIM,
                                                                     font=(FONT, 10))
        self.screen_meta_var = tk.StringVar(value="截图仅在共享期间采集并发送给 DeepSeek；停止共享后隐藏并清除历史截图。")
        tk.Label(sec2, textvariable=self.screen_meta_var, bg=PANEL, fg=DIM, font=(FONT, 8), wraplength=520,
                 justify="left", anchor="w").pack(fill="x", padx=12)
        tk.Label(sec2, text="AI 有独立的橙色光标；点击/输入时会短暂独占真实鼠标/键盘（阻止同时操作冲突）、"
                            "完成后恢复你鼠标原来的位置。",
                 bg=PANEL, fg=DIM, font=(FONT, 8), wraplength=520, justify="left").pack(anchor="w", padx=12, pady=(4, 9))

        # --- advanced info ---
        sec3 = self._section(container, "运行信息")
        sec3.pack(fill="x")
        self.metrics_var = tk.StringVar(value="正在启动后端…")
        tk.Label(sec3, textvariable=self.metrics_var, bg=PANEL, fg=DIM, font=(FONT, 9), wraplength=520,
                 justify="left", anchor="w").pack(fill="x", padx=12, pady=(0, 6))
        tk.Label(sec3, text="提示：窗口右上角状态 ● 表示空闲/聆听/思考/说话。按 Esc 可关设置窗口。",
                 bg=PANEL, fg=DIM, font=(FONT, 8), wraplength=520, justify="left").pack(anchor="w", padx=12, pady=(0, 10))
        self._btn(container, "关闭设置", self.close_settings, small=True).pack(pady=(10, 0))
        win.bind("<Escape>", lambda e: self.close_settings())

    def open_settings(self) -> None:
        self.settings_win.deiconify()
        self.settings_win.lift()
        self.settings_win.focus_force()
        self.settings_win.update_idletasks()
        self._redraw_screen_preview()

    def close_settings(self) -> None:
        self.settings_win.withdraw()

    def on_wake_changed(self) -> None:
        if self._updating_settings:
            return
        self.backend.post({"type": "set_wake_required", "value": bool(self.wake_var.get())})

    def on_barge_changed(self) -> None:
        if self._updating_settings:
            return
        self.backend.post({"type": "set_barge_in_voice", "value": bool(self.barge_var.get())})

    # ------------------------------------------------------------------ chat
    def _configure_chat_tags(self) -> None:
        t = self.chat
        t.tag_configure("user_label", foreground=ACCENT2, font=(FONT, 9, "bold"), justify="right", spacing1=9)
        t.tag_configure("user", background=PANEL, foreground="#ffe3f0", justify="right", lmargin1=400,
                        lmargin2=400, rmargin=8, spacing1=2, spacing3=9, font=(FONT, 11))
        t.tag_configure("assistant_label", foreground=CYAN, font=(FONT, 9, "bold"), spacing1=9)
        t.tag_configure("assistant", background="#21131f", foreground="#fbebf5", lmargin1=4, lmargin2=4,
                        rmargin=60, spacing1=2, spacing3=9, font=(FONT, 11))
        t.tag_configure("system", foreground="#b998ad", font=(FONT, 9), justify="center", spacing1=4, spacing3=4)
        t.tag_configure("error", foreground="#ffc2d0", background="#3d1425", font=(FONT, 9), spacing1=4)
        t.tag_configure("interrupted", foreground=AMBER, font=(FONT, 9))
        t.tag_configure("welcome_title", foreground="#fff1f8", font=(FONT, 16, "bold"), justify="center", spacing1=20)
        t.tag_configure("welcome", foreground=MUTED, font=(FONT, 10), justify="center", spacing1=4, spacing3=4)
        t.tag_configure("action", foreground="#ffd4a8", font=(FONT, 9), justify="center", spacing1=2)

    def _chat_append(self, text: str, *tags: str) -> None:
        self.chat.configure(state="normal")
        self.chat.insert("end", text, tags or ("system",))
        self.chat.configure(state="disabled")
        self.chat.see("end")

    def chat_clear(self) -> None:
        self.chat.configure(state="normal")
        self.chat.delete("1.0", "end")
        self.chat.configure(state="disabled")
        self._chat_append("开口就行，我在听。\n", "welcome_title")
        self._chat_append("点“开始对话”后直接说话；键盘、风扇等杂音会被 Silero VAD 过滤。\n"
                          "点“设置”可开启唤醒词门控、屏幕共享、允许 AI 操作鼠标，或调整麦克风。\n", "welcome")

    def add_message(self, role: str, text: str) -> None:
        if role == "user":
            self._chat_append("你\n", "user_label")
            self._chat_append(text + "\n", "user")
        else:
            self._chat_append("SkyDive\n", "assistant_label")
            self._chat_append(text + "\n", "assistant")

    def start_assistant(self, turn_id) -> None:
        self._chat_append("SkyDive\n", "assistant_label")
        self.current_assistant_turn = turn_id

    def add_delta(self, text: str) -> None:
        self._chat_append(text, "assistant")

    def add_system(self, text: str, tag: str = "system") -> None:
        self._chat_append(text + "\n", tag)

    # ------------------------------------------------------------------ actions
    def on_send(self) -> None:
        text = self.entry.get().strip()
        if not text:
            return
        self.entry.delete(0, "end")
        self.backend.post({"type": "user_text", "text": text})

    def on_toggle_input(self) -> None:
        if self.input_frame.winfo_manager():
            self.input_frame.pack_forget()
            self.toggle_input_btn.configure(text="打字")
        else:
            self.input_frame.pack(fill="x", pady=(4, 0), before=self.bottom_bar)
            self.toggle_input_btn.configure(text="收起输入")
            self.entry.focus_set()

    def on_mic_click(self) -> None:
        if not self.ready:
            self.show_toast("后端还在加载模型，请稍等…")
            return
        if self.mic_on:
            # Optimistic immediate pause; backend discards the in-flight utterance without
            # waiting for ASR/LLM and confirms with mic_state(off).
            self.mic_on = False
            self.speech_active = False
            self._update_mic_button()
            self._set_state("idle")
            self.caption_var.set("已暂停聆听。点“开始对话”继续。")
            self.caption.configure(fg=MUTED)
            self.backend.post({"type": "mic_off"})
        else:
            self.backend.post({"type": "mic_on"})

    def on_ptt_down(self, _event=None) -> None:
        if not self.ready:
            return
        self.ptt_btn.configure(style="accent")
        self.backend.post({"type": "ptt_down"})

    def on_ptt_up(self, _event=None) -> None:
        self.ptt_btn.configure(style="glass")
        self.backend.post({"type": "ptt_up"})

    def on_interrupt(self) -> None:
        self.backend.post({"type": "interrupt"})

    def on_share_click(self) -> None:
        if not self.ready:
            self.show_toast("后端还在加载模型，请稍等…")
            return
        self.backend.post({"type": "screen_share_stop" if self.screen["enabled"] else "screen_share_start"})

    def on_allow_changed(self) -> None:
        if self._updating_screen_ui:
            return
        self.backend.post({"type": "allow_input", "value": bool(self.allow_var.get())})

    def on_mic_device_changed(self, _event=None) -> None:
        if self._updating_mic_combo:
            return
        idx = self._mic_label_to_index.get(self.device_var.get())
        if idx is not None:
            self.backend.post({"type": "set_mic_device", "index": idx})

    def on_close(self) -> None:
        if self._closing:
            return
        self._closing = True
        if self._after_id:
            try:
                self.root.after_cancel(self._after_id)
            except Exception:
                pass
        try:
            self.overlay.top.destroy()
        except Exception:
            pass
        try:
            self.backend.post({"type": "interrupt"})
        except Exception:
            pass
        self.backend.shutdown()
        self.root.destroy()

    # ------------------------------------------------------------------ state / UI helpers
    STATE_TEXT = {
        "idle": ("● 空闲", MUTED),
        "listening": ("● 正在聆听", GREEN),
        "capturing": ("● 正在听你说…", CYAN),
        "thinking": ("● 正在思考…", AMBER),
        "speaking": ("● 正在说话", GREEN),
    }

    def _set_state(self, kind: str) -> None:
        self.ui_state = kind
        text, color = self.STATE_TEXT.get(kind, self.STATE_TEXT["idle"])
        self.state_label.configure(text=text, fg=color)
        self._update_mic_button()

    def _update_mic_button(self) -> None:
        if self.mic_on:
            self.mic_btn.configure(text="暂停聆听", style="accent")
        else:
            self.mic_btn.configure(text="开始对话", style="accent")

    def _update_metrics_label(self) -> None:
        if not self.ready:
            self.metrics_var.set("正在启动后端…")
            return
        parts = [
            "模型 " + self.info.get("model", "deepseek-flash"),
            "ASR " + ("本地流式+离线校正" if self.info.get("asr_loaded") else "未加载"),
            "TTS " + ("本地 VITS" if self.info.get("tts_loaded") else "未加载"),
            "VAD " + ("Silero" if self.info.get("vad_loaded") else "能量门限"),
            "唤醒词门控 " + ("开启" if self.info.get("wake_required", True) else "关闭"),
        ]
        m = self.metrics
        if m.get("first_audio_ms") is not None:
            parts.append("语音结束→首音 " + str(int(round(m["first_audio_ms"]))) + " ms")
        if m.get("audio_ms") is not None:
            parts.append("语音时长 " + f"{m['audio_ms'] / 1000:.1f} s")
        if m.get("refine_ms"):
            parts.append("DeepSeek校正 " + str(m["refine_ms"]) + " ms")
        self.metrics_var.set("  ·  ".join(parts))

    def show_toast(self, text: str, ms: int = 3200) -> None:
        if not text:
            return
        self.toast_label.configure(text=text)
        self.toast_label.place(relx=0.5, rely=0.93, anchor="s")
        self.toast_label.lift()
        if self._toast_after:
            try:
                self.root.after_cancel(self._toast_after)
            except Exception:
                pass
        self._toast_after = self.root.after(ms, self._hide_toast)

    def _hide_toast(self) -> None:
        try:
            self.toast_label.place_forget()
        except Exception:
            pass

    def _draw_level(self) -> None:
        c = self.level_canvas
        if c is None:
            return
        c.delete("all")
        w = max(c.winfo_width(), 10)
        h = max(c.winfo_height(), 6)
        c.create_rectangle(0, 0, w, h, fill="#1b101a", outline="")
        ratio = min(1.0, self._rms / max(self._threshold * 4.0, 0.008))
        c.create_rectangle(0, 0, int(w * ratio), h, fill=(CYAN if self.speech_active else "#a24a7f"), outline="")

    def _redraw_screen_preview(self) -> None:
        if self._screen_pil is None:
            return
        c = self.screen_canvas
        w = max(c.winfo_width(), 100)
        h = max(c.winfo_height(), 60)
        try:
            img = self._screen_pil.resize((w, h), Image.Resampling.LANCZOS)
            self._screen_photo = ImageTk.PhotoImage(img)
            c.delete("all")
            c.create_image(0, 0, anchor="nw", image=self._screen_photo)
            self._screen_marker_id = None
            self._screen_placeholder_id = None
        except Exception:
            self.log.exception("redraw screen preview failed")

    def _apply_preview(self, ev: dict) -> None:
        try:
            raw = base64.b64decode(ev["jpeg_base64"])
            self._screen_pil = Image.open(io.BytesIO(raw)).convert("RGB")
        except Exception:
            self.log.exception("decode preview failed")
            return
        self._redraw_screen_preview()
        s = self.screen
        s.update(width=int(ev.get("width") or 0), height=int(ev.get("height") or 0),
                 left=int(ev.get("left") or 0), top=int(ev.get("top") or 0),
                 cursor_x=int(ev.get("cursor_x") or 0), cursor_y=int(ev.get("cursor_y") or 0),
                 active_monitor=int(ev.get("monitor") or 1))
        self.screen_meta_var.set(
            f"显示器 {s['active_monitor']} · {s['width']}×{s['height']} · 用户鼠标 "
            f"({ev.get('cursor_x', 0)},{ev.get('cursor_y', 0)}) · 截图会发送给 DeepSeek"
        )

    def _show_screen_marker(self, x: int, y: int) -> None:
        s = self.screen
        if not s["width"] or not s["height"]:
            return
        c = self.screen_canvas
        w = max(c.winfo_width(), 100)
        h = max(c.winfo_height(), 60)
        px = 2 + (w - 4) * x / s["width"]
        py = 2 + (h - 4) * y / s["height"]
        if self._screen_marker_id is not None:
            c.delete(self._screen_marker_id)
        self._screen_marker_id = c.create_oval(px - 6, py - 6, px + 6, py + 6, outline=AMBER, width=2.5)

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
        if not self._closing:
            self._after_id = self.root.after(30, self._poll_backend)

    def _handle_event(self, ev: dict) -> None:
        t = ev.get("type")
        if t == "loading":
            self.conn_badge.configure(text="● 加载模型中…", fg=CYAN)
        elif t == "ready":
            self.ready = True
            self.info = ev
            self.conn_badge.configure(text="● 在线", fg=GREEN)
            self._updating_settings = True
            try:
                self.wake_var.set(bool(ev.get("wake_required", True)))
                self.barge_var.set(bool(ev.get("barge_in_voice", False)))
            finally:
                self._updating_settings = False
            self._update_metrics_label()
            if ev.get("audio_error"):
                self.show_toast("音频输出不可用：" + str(ev.get("audio_error")), 5000)
            if not ev.get("vad_loaded"):
                self.show_toast("Silero VAD 未加载，已退回能量检测，旁音过滤效果会降低。", 5000)
        elif t == "mic_devices":
            self.mic_devices = ev.get("devices") or []
            self._mic_label_to_index = {}
            labels = []
            for d in self.mic_devices:
                label = d["name"]
                if label in self._mic_label_to_index:
                    label = f"{label} #{d['index']}"
                self._mic_label_to_index[label] = int(d["index"])
                labels.append(label)
            self._updating_mic_combo = True
            self.device_combo.configure(values=labels)
            sel = ev.get("selected")
            self.device_combo.set(next((l for l, i in self._mic_label_to_index.items() if i == sel), ""))
            self._updating_mic_combo = False
        elif t == "mic_state":
            self.mic_on = bool(ev.get("on"))
            self._update_mic_button()
            if self.mic_on:
                self._set_state("capturing" if self.speech_active else "listening")
                self.caption_var.set("我在听，请说…")
                self.caption.configure(fg=MUTED)
            else:
                self.speech_active = False
                self.level_label.configure(text="电平 —")
                self._set_state("idle")
                self.caption_var.set("已暂停聆听。点“开始对话”继续。")
                self.caption.configure(fg=MUTED)
        elif t == "speech_started":
            self.speech_active = True
            self.mic_silent = False
            self.caption_var.set("正在听…")
            self.caption.configure(fg=CYAN)
            self._set_state("capturing")
        elif t == "asr_partial":
            self.caption_var.set(ev.get("text") or "正在听…")
            self.caption.configure(fg=CYAN)
        elif t == "asr_final":
            self.caption_var.set(ev.get("text") or "（没有听清）")
            self.caption.configure(fg=TEXT)
            self.speech_active = False
        elif t == "utterance_ignored":
            self.speech_active = False
            self._set_state("listening" if self.mic_on else "idle")
            heard = ev.get("text") or ""
            self.caption_var.set(
                "未命中唤醒词，已忽略" + (f"（听成：“{heard}”）" if heard else "")
                + "。说“小飞/SkyDive”、按住说话，或在设置里关闭唤醒词门控。"
            )
            self.caption.configure(fg=MUTED)
        elif t == "user_text":
            self.add_message("user", ev.get("text", ""))
            self.current_assistant_turn = None
            self._set_state("thinking")
            self.caption_var.set("正在理解你的意思…")
            self.caption.configure(fg=MUTED)
        elif t == "assistant_delta":
            tid = ev.get("turn_id")
            if tid in self.dead_turns:
                return
            self.active_turn_id = tid
            if self.current_assistant_turn != tid:
                self.start_assistant(tid)
            self.add_delta(ev.get("text", ""))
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
        elif t == "turn_cancelled":
            tid = ev.get("turn_id")
            if tid is not None:
                self.dead_turns.add(tid)
            if self.current_assistant_turn == tid:
                self._chat_append("（已被你打断）\n", "interrupted")
                self.current_assistant_turn = None
            self.active_turn_id = None
            if not self.speech_active:
                self._set_state("listening" if self.mic_on else "idle")
        elif t == "tool_call":
            names = {"start_demo_task": "正在启动后台演示任务…", "cancel_background_task": "正在取消后台任务…",
                     "list_background_tasks": "正在查看后台任务真实进度…"}
            if ev.get("name") in names:
                self.add_system(names[ev["name"]])
        elif t == "screen_action":
            self._handle_screen_action(ev)
        elif t == "screen_state":
            self._handle_screen_state(ev)
        elif t == "screen_preview":
            self._apply_preview(ev)
        elif t == "task_update":
            if ev.get("task"):
                self._upsert_task(ev["task"])
        elif t == "metrics":
            self.metrics = ev.get("metrics") or {}
            self._update_metrics_label()
        elif t == "meter":
            self._rms = float(ev.get("rms") or 0.0)
            self._threshold = float(ev.get("threshold") or 0.003)
            self.speech_active = bool(ev.get("speech_active"))
            self._draw_level()
            self.level_label.configure(
                text=f"电平 {self._rms:.4f} · 阈值 {self._threshold:.4f}" + (" · 收音中" if self.speech_active else "")
            )
        elif t == "mic_silent":
            self.mic_silent = bool(ev.get("silent"))
            if self.mic_silent and self.mic_on and not self.speech_active:
                self.caption_var.set("没有检测到声音：请在设置里换一个输入设备，或按住“按住说话”")
                self.caption.configure(fg=TEXT)
        elif t == "settings_state":
            self._updating_settings = True
            try:
                self.wake_var.set(bool(ev.get("wake_required")))
                self.barge_var.set(bool(ev.get("barge_in_voice")))
            finally:
                self._updating_settings = False
            self.info["wake_required"] = bool(ev.get("wake_required"))
            self.info["barge_in_voice"] = bool(ev.get("barge_in_voice"))
            self._update_metrics_label()
        elif t == "toast":
            self.show_toast(ev.get("text", ""))
        elif t == "error":
            self.add_system("出错了：" + (ev.get("message") or "未知错误"), "error")
            self.show_toast("出错了：" + (ev.get("message") or "未知错误"), 4200)
        elif t == "reset_done":
            self.dead_turns.clear()
            self.active_turn_id = None
            self.current_assistant_turn = None
            self.chat_clear()
            self._set_state("listening" if self.mic_on else "idle")
            self.show_toast("已开始新会话")
        elif t == "interrupted":
            if self.ui_state == "speaking":
                self._set_state("listening" if self.mic_on else "idle")
        elif t == "fatal":
            self.add_system(ev.get("message", "后端异常退出"), "error")
            self.show_toast(ev.get("message", "后端异常退出"), 6000)

    def _handle_screen_state(self, ev: dict) -> None:
        s = self.screen
        s["available"] = bool(ev.get("available"))
        s["enabled"] = bool(ev.get("enabled"))
        s["allow_input"] = bool(ev.get("allow_input"))
        s["monitors"] = ev.get("monitors") or []
        s["active_monitor"] = int(ev.get("active_monitor") or 1)
        self._updating_screen_ui = True
        try:
            self.allow_var.set(bool(s["allow_input"]))
            self.allow_chk.configure(state="normal" if s["available"] and s["enabled"] else "disabled")
        finally:
            self._updating_screen_ui = False
        self.screen_status.configure(text="共享中" if s["enabled"] else ("未开启" if s["available"] else "不可用"),
                                     fg=GREEN if s["enabled"] else CYAN)
        self.share_btn.configure(text="停止共享" if s["enabled"] else "共享屏幕",
                                 style="accent" if s["enabled"] else "glass",
                                 state="normal" if s["available"] else "disabled")
        if s["enabled"]:
            self.overlay.show()
        else:
            self.overlay.hide()
            self._screen_pil = None
            self.screen_canvas.delete("all")
            self._screen_marker_id = None
            self._screen_placeholder_id = self.screen_canvas.create_text(
                215, 118, text="尚未共享屏幕", fill=DIM, font=(FONT, 10))
            self.screen_meta_var.set("截图仅在共享期间采集并发送给 DeepSeek；停止共享后隐藏并清除历史截图。")
            s["width"] = 0
            s["height"] = 0

    def _handle_screen_action(self, ev: dict) -> None:
        name = ev.get("name")
        a = ev.get("arguments") or {}
        cur = ev.get("ai_cursor")
        if isinstance(cur, dict) and "x" in cur and "y" in cur:
            self.overlay.move_to(int(cur["x"]), int(cur["y"]),
                                 pulse=name in {"mouse_click", "mouse_drag", "mouse_scroll", "mouse_move"})
        if name == "mouse_click":
            if isinstance(a.get("x"), (int, float)):
                self._show_screen_marker(int(a["x"]), int(a.get("y", 0)))
                self.add_system(f"AI 点击屏幕 ({a.get('x')}, {a.get('y')})", "action")
        elif name == "mouse_drag":
            if isinstance(a.get("to_x"), (int, float)):
                self._show_screen_marker(int(a["to_x"]), int(a.get("to_y", 0)))
            self.add_system(f"AI 拖动鼠标 ({a.get('from_x')}, {a.get('from_y')}) → ({a.get('to_x')}, {a.get('to_y')})", "action")
        elif name == "mouse_scroll":
            self.add_system("AI 在屏幕上向" + ("上" if a.get("direction") == "up" else "下") + "滚动", "action")
        elif name == "keyboard_type":
            text = str(a.get("text") or "")
            self.add_system("AI 输入文字：" + text[:30] + ("…" if len(text) > 30 else ""), "action")
        elif name == "keyboard_press":
            self.add_system("AI 按键：" + str(a.get("keys") or ""), "action")

    def _upsert_task(self, task: dict) -> None:
        tid = task["id"]
        self.tasks[tid] = task
        if tid not in self.task_widgets:
            return  # tasks are intentionally not shown in the simplified main window
        w = self.task_widgets[tid]
        status_labels = {"running": "运行中", "completed": "已完成", "cancelled": "已取消", "failed": "失败"}
        status = task.get("status", "running")
        w["name"].configure(text=str(task.get("label") or "演示任务"))
        w["status"].configure(text=status_labels.get(status, status),
                              fg={"running": CYAN, "completed": GREEN, "cancelled": AMBER, "failed": DANGER}.get(status, CYAN))
        pct = int(task.get("progress_percent", round(float(task.get("progress") or 0) * 100)))
        w["bar"].configure(value=pct)
        w["pct"].configure(text=f"真实进度 {pct}%")
        if status != "running":
            w["cancel"].pack_forget()


def main() -> None:
    setup_logging()
    root = tk.Tk()
    DesktopApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
