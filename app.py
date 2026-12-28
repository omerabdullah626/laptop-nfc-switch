"""Cross-platform Tkinter desktop app with a Windows 11 Settings-style NFC toggle."""

from datetime import datetime
from pathlib import Path
import platform
import queue
import re
import shutil
import subprocess
import threading
import tkinter as tk
from tkinter import font as tkfont, ttk

from card_view import format_card

from nfc_backend import get_status, set_enabled
from nfc_monitor import NfcTagMonitor, PkexecTagMonitor

ASSETS_DIR = Path(__file__).resolve().parent / "assets"
APP_ICON_PNG = ASSETS_DIR / "nfc-switch-icon.png"
APP_ICON_ICO = ASSETS_DIR / "nfc-switch-icon.ico"
TAG_CHIME_PATH = ASSETS_DIR / "tag-chime.wav"
DEFAULT_NFC_DEVICE = "nfc0"


THEME = {
    "bg": "#F3F3F3",
    "surface": "#FFFFFF",
    "surface_alt": "#F9F9F9",
    "border": "#E5E5E5",
    "border_strong": "#D6D6D6",
    "text": "#1A1A1A",
    "text_secondary": "#5C5C5C",
    "text_muted": "#737373",
    "accent": "#0067C0",
    "accent_hover": "#005FB8",
    "accent_soft": "#E8F2FC",
    "accent_disabled": "#B8CBE0",
    "toggle_off_bg": "#FBFBFB",
    "toggle_off_border": "#666666",
    "toggle_off_knob": "#5C5C5C",
    "toggle_disabled_bg": "#F5F5F5",
    "toggle_disabled_border": "#BFBFBF",
    "toggle_disabled_knob": "#A6A6A6",
    "ok": "#0F7B0F",
    "ok_bg": "#DFF6DD",
    "ok_border": "#BFE5BC",
    "warn": "#9D5D00",
    "warn_bg": "#FFF4CE",
    "warn_border": "#EED894",
    "err": "#C42B1C",
    "err_bg": "#FDE7E9",
    "err_border": "#F1C4C8",
    "info_bg": "#F5F7FA",
    "info_border": "#DCE2EA",
    "btn_bg": "#FFFFFF",
    "btn_hover": "#F5F5F5",
    "btn_active": "#EAEAEA",
    "btn_border": "#D1D1D1",
    "focus": "#1A1A1A",
}

_PERMISSION_RE = re.compile(
    r"permission denied|access (?:is )?denied|not permitted|elevation|"
    r"administrator|0x80070005|/dev/rfkill",
    re.I,
)
_HARD_BLOCK_RE = re.compile(r"hardware switch", re.I)


def _enable_dpi_awareness():
    if platform.system() != "Windows":
        return
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


def _pick_font_family(root):
    system = platform.system()
    if system == "Windows":
        candidates = ("Segoe UI Variable Text", "Segoe UI", "Arial")
    elif system == "Darwin":
        candidates = ("SF Pro Text", "Helvetica Neue", "Arial")
    else:
        candidates = ("Ubuntu", "Noto Sans", "Cantarell", "DejaVu Sans", "Liberation Sans")
    try:
        available = set(tkfont.families(root))
    except tk.TclError:
        return "TkDefaultFont"
    for name in candidates:
        if name in available:
            return name
    return "TkDefaultFont"


def should_play_chime(event, nfc_enabled):
    """Return True only when a tag is found while NFC is enabled."""
    return event == "found" and bool(nfc_enabled)


def chime_player_command(system_name, file_path):
    """Return a safe argv list to play a WAV chime, or None."""
    if not file_path:
        return None
    lower = (system_name or "").lower()
    if lower == "linux":
        for candidate in ("paplay", "pw-play", "aplay"):
            if shutil.which(candidate):
                return [candidate, str(file_path)]
        return None
    if lower == "darwin":
        if shutil.which("afplay"):
            return ["afplay", str(file_path)]
        return None
    return None


def tag_monitor_error_message(message):
    """Add Linux capability guidance when the kernel rejects tag polling."""
    text = str(message or "Tag monitoring is unavailable.")
    if re.search(r"operation not permitted|permission denied|\bEPERM\b", text, re.I):
        if "CAP_NET_ADMIN" not in text:
            return f"{text} Linux NFC polling may require CAP_NET_ADMIN."
    return text


def _is_permission_issue(message):
    return bool(_PERMISSION_RE.search(message or ""))


def _is_hardware_blocked(message):
    return bool(_HARD_BLOCK_RE.search(message or ""))


def _normalize_status(raw, fallback_platform):
    if not isinstance(raw, dict):
        return {
            "available": False,
            "enabled": False,
            "platform": fallback_platform,
            "message": "Received unexpected status data from NFC backend.",
        }
    return {
        "available": bool(raw.get("available", False)),
        "enabled": bool(raw.get("enabled", False)),
        "platform": str(raw.get("platform") or fallback_platform),
        "message": str(raw.get("message") or ""),
    }


def _guidance_for_platform(system_name, permission_issue, hard_blocked):
    lower = (system_name or "").lower()
    if lower == "linux":
        lines = [
            "Linux uses rfkill to inspect and toggle NFC devices.",
            "If toggling fails with permission denied, make sure your account has write access to /dev/rfkill (for example, via a udev rule or your distribution's rfkill group).",
            "Keep the desktop app running as your normal user.",
        ]
    elif lower == "windows":
        lines = [
            "Windows uses PowerShell to detect NFC hardware and pnputil.exe to enable or disable the device.",
            "If toggling fails with access denied, close this window and run it as Administrator (right-click and select Run as administrator).",
            "If no NFC hardware is detected, verify the driver is installed and enabled under Device Manager -> Proximity devices.",
        ]
    else:
        lines = [
            f"NFC control is currently supported on Linux (rfkill) and Windows (pnputil.exe) only, not {system_name or 'this platform'}.",
            "On unsupported platforms, this app stays read-only and will not attempt to change hardware state.",
        ]

    if hard_blocked:
        lines.append(
            "Hardware switch detected: turn off airplane mode or flip your laptop's physical/BIOS NFC switch, then click Refresh."
        )
    if permission_issue:
        header = "Action required: insufficient permissions to change NFC state."
    elif hard_blocked:
        header = "Hardware block detected: software cannot enable NFC until it is cleared."
    else:
        header = "How to grant permission if toggling is blocked"
    return header, lines


class NfcIcon(tk.Canvas):
    """Compact vector NFC badge drawn on a Canvas."""

    def __init__(self, parent, **kwargs):
        super().__init__(
            parent,
            width=36,
            height=36,
            bg=THEME["surface"],
            highlightthickness=0,
            bd=0,
            **kwargs,
        )
        self._state = "neutral"
        self._redraw()

    def set_state(self, state):
        if state != self._state:
            self._state = state
            self._redraw()

    def _redraw(self):
        self.delete("all")
        if self._state == "on":
            badge_bg = THEME["accent_soft"]
            fg = THEME["accent"]
        elif self._state == "warn":
            badge_bg = THEME["warn_bg"]
            fg = THEME["warn"]
        elif self._state == "err":
            badge_bg = THEME["err_bg"]
            fg = THEME["err"]
        else:
            badge_bg = "#F0F0F0"
            fg = THEME["text_secondary"]

        self.create_oval(2, 2, 34, 34, fill=badge_bg, outline="")
        self.create_rectangle(9, 12, 14, 24, outline=fg, width=2)
        self.create_arc(11, 13, 21, 23, start=-48, extent=96, style=tk.ARC, outline=fg, width=2)
        self.create_arc(7, 9, 25, 27, start=-48, extent=96, style=tk.ARC, outline=fg, width=2)
        self.create_arc(3, 5, 29, 31, start=-48, extent=96, style=tk.ARC, outline=fg, width=2)


class TagStatusIcon(tk.Canvas):
    """Compact vector NFC tag-monitor badge drawn on a Canvas."""

    def __init__(self, parent, bg=THEME["info_bg"], **kwargs):
        super().__init__(
            parent,
            width=32,
            height=32,
            bg=bg,
            highlightthickness=0,
            bd=0,
            **kwargs,
        )
        self._state = "idle"
        self._redraw()

    def set_state(self, state, bg=None):
        changed = state != self._state
        self._state = state
        if bg is not None:
            self.configure(bg=bg)
            changed = True
        if changed:
            self._redraw()

    def _redraw(self):
        self.delete("all")
        if self._state == "found":
            badge_bg = "#CBEEC7"
            fg = THEME["ok"]
        elif self._state == "watching":
            badge_bg = THEME["accent_soft"]
            fg = THEME["accent"]
        elif self._state == "lost":
            badge_bg = "#E8EEF5"
            fg = THEME["accent"]
        elif self._state == "error":
            badge_bg = "#FBE4A0"
            fg = THEME["warn"]
        else:
            badge_bg = "#E8ECEF"
            fg = THEME["text_muted"]

        self.create_oval(1, 1, 31, 31, fill=badge_bg, outline="")
        self.create_rectangle(7, 10, 19, 22, outline=fg, width=2)
        self.create_line(10, 14, 10, 18, fill=fg, width=2)

        if self._state == "found":
            self.create_arc(16, 12, 24, 20, start=-50, extent=100, style=tk.ARC, outline=fg, width=2)
            self.create_oval(21, 5, 29, 13, fill=fg, outline=badge_bg, width=1)
        elif self._state == "watching":
            self.create_arc(15, 12, 23, 20, start=-50, extent=100, style=tk.ARC, outline=fg, width=2)
            self.create_arc(13, 9, 27, 23, start=-50, extent=100, style=tk.ARC, outline=fg, width=2)
        elif self._state == "lost":
            self.create_oval(22, 7, 28, 13, outline=fg, width=1.5)
            self.create_line(21, 16, 26, 16, fill=fg, width=2)
        elif self._state == "error":
            self.create_line(24, 10, 24, 17, fill=fg, width=2)
            self.create_oval(23, 19, 25, 21, fill=fg, outline="")
        else:
            self.create_line(21, 16, 25, 16, fill=fg, width=2)


class StatusGlyph(tk.Canvas):
    """Small vector status glyph for banners (no emojis)."""

    def __init__(self, parent, bg=THEME["info_bg"], **kwargs):
        super().__init__(
            parent,
            width=20,
            height=20,
            bg=bg,
            highlightthickness=0,
            bd=0,
            **kwargs,
        )
        self._kind = "info"
        self._fg = THEME["accent"]
        self._redraw()

    def set_state(self, kind, fg, bg):
        self._kind = kind
        self._fg = fg
        self.configure(bg=bg)
        self._redraw()

    def _redraw(self):
        self.delete("all")
        fg = self._fg
        if self._kind == "ok":
            self.create_oval(2, 2, 18, 18, outline=fg, width=1.6)
            self.create_line(6, 10, 9, 13, 14, 7, fill=fg, width=1.8, capstyle=tk.ROUND, joinstyle=tk.ROUND)
        elif self._kind == "warn":
            self.create_polygon(10, 2, 18, 17, 2, 17, fill="", outline=fg, width=1.6, joinstyle=tk.ROUND)
            self.create_line(10, 7, 10, 12, fill=fg, width=1.6, capstyle=tk.ROUND)
            self.create_oval(9, 14, 11, 16, fill=fg, outline="")
        elif self._kind == "err":
            self.create_oval(2, 2, 18, 18, outline=fg, width=1.6)
            self.create_line(7, 7, 13, 13, fill=fg, width=1.6, capstyle=tk.ROUND)
            self.create_line(13, 7, 7, 13, fill=fg, width=1.6, capstyle=tk.ROUND)
        elif self._kind == "working":
            self.create_arc(2, 2, 18, 18, start=30, extent=270, style=tk.ARC, outline=fg, width=2)
        else:
            self.create_oval(2, 2, 18, 18, outline=fg, width=1.6)
            self.create_oval(9, 5, 11, 7, fill=fg, outline="")
            self.create_line(10, 9, 10, 14, fill=fg, width=1.6, capstyle=tk.ROUND)


class DetailIcon(tk.Canvas):
    """Compact 16x16 vector icon for device status rows."""

    def __init__(self, parent, icon_kind, color=THEME["text_secondary"], bg=THEME["surface"], **kwargs):
        super().__init__(
            parent,
            width=16,
            height=16,
            bg=bg,
            highlightthickness=0,
            bd=0,
            **kwargs,
        )
        self._kind = icon_kind
        self._color = color
        self._redraw()

    def set_color(self, color):
        if color != self._color:
            self._color = color
            self._redraw()

    def _redraw(self):
        self.delete("all")
        c = self._color
        if self._kind == "hardware":
            self.create_rectangle(3, 4, 11, 12, outline=c, width=1.4)
            self.create_arc(8, 5, 14, 11, start=-50, extent=100, style=tk.ARC, outline=c, width=1.4)
        elif self._kind == "power":
            self.create_arc(3, 3, 13, 13, start=125, extent=290, style=tk.ARC, outline=c, width=1.4)
            self.create_line(8, 2, 8, 8, fill=c, width=1.4, capstyle=tk.ROUND)
        elif self._kind == "platform":
            self.create_rectangle(2, 3, 14, 11, outline=c, width=1.4)
            self.create_line(5, 14, 11, 14, fill=c, width=1.4, capstyle=tk.ROUND)
            self.create_line(8, 11, 8, 14, fill=c, width=1.4)
        elif self._kind == "clock":
            self.create_oval(2, 2, 14, 14, outline=c, width=1.4)
            self.create_line(8, 8, 8, 4, fill=c, width=1.4, capstyle=tk.ROUND)
            self.create_line(8, 8, 11, 10, fill=c, width=1.4, capstyle=tk.ROUND)
        elif self._kind == "tag":
            self.create_rectangle(2, 4, 10, 12, outline=c, width=1.4)
            self.create_arc(8, 5, 13, 11, start=-50, extent=100, style=tk.ARC, outline=c, width=1.4)
            self.create_arc(6, 3, 15, 13, start=-50, extent=100, style=tk.ARC, outline=c, width=1.4)


class ToggleSwitch(tk.Canvas):
    """Windows 11 Settings-style pill toggle switch."""

    _CANVAS_W = 52
    _CANVAS_H = 28
    _OX = 3
    _OY = 3
    _W = 46
    _H = 22
    _STEP_MS = 16
    _STEPS = 7

    def __init__(self, parent, command=None, bg=THEME["surface"], **kwargs):
        super().__init__(
            parent,
            width=self._CANVAS_W,
            height=self._CANVAS_H,
            bg=bg,
            highlightthickness=0,
            bd=0,
            takefocus=1,
            cursor="hand2",
            **kwargs,
        )
        self._command = command
        self._on = False
        self._disabled = True
        self._hover = False
        self._focused = False
        self._pos = 0.0
        self._target_pos = 0.0
        self._anim_job = None

        self.bind("<Button-1>", self._on_click)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<FocusIn>", self._on_focus_in)
        self.bind("<FocusOut>", self._on_focus_out)
        self.bind("<space>", self._on_key_activate)
        self.bind("<Return>", self._on_key_activate)
        self._redraw()

    def is_on(self):
        return self._on

    def set_state(self, on, disabled=False, animate=True):
        on = bool(on)
        disabled = bool(disabled)
        changed = (on != self._on) or (disabled != self._disabled)
        self._on = on
        self._disabled = disabled
        self.configure(cursor="arrow" if disabled else "hand2")
        self._target_pos = 1.0 if on else 0.0

        if not animate:
            self._cancel_anim()
            self._pos = self._target_pos
            self._redraw()
            return

        if changed or abs(self._pos - self._target_pos) > 1e-3:
            self._start_anim()
        else:
            self._redraw()

    def _cancel_anim(self):
        if self._anim_job is not None:
            try:
                self.after_cancel(self._anim_job)
            except tk.TclError:
                pass
            self._anim_job = None

    def _start_anim(self):
        self._cancel_anim()
        self._tick_anim()

    def _tick_anim(self):
        diff = self._target_pos - self._pos
        step = 1.0 / self._STEPS
        if abs(diff) <= step:
            self._pos = self._target_pos
            self._anim_job = None
            self._redraw()
            return
        self._pos += step if diff > 0 else -step
        self._redraw()
        self._anim_job = self.after(self._STEP_MS, self._tick_anim)

    def _activate(self):
        if self._disabled or self._command is None:
            return
        self._command(not self._on)

    def _on_click(self, _event):
        if not self._disabled:
            self.focus_set()
        self._activate()

    def _on_key_activate(self, _event):
        self._activate()
        return "break"

    def _on_enter(self, _event):
        self._hover = True
        self._redraw()

    def _on_leave(self, _event):
        self._hover = False
        self._redraw()

    def _on_focus_in(self, _event):
        self._focused = True
        self._redraw()

    def _on_focus_out(self, _event):
        self._focused = False
        self._redraw()

    def _redraw(self):
        self.delete("all")
        ox, oy, w, h = self._OX, self._OY, self._W, self._H
        r = h / 2

        if self._focused:
            self.create_rectangle(
                1,
                1,
                self._CANVAS_W - 2,
                self._CANVAS_H - 2,
                outline=THEME["focus"],
                width=1,
            )

        if self._disabled:
            if self._on:
                border = THEME["accent_disabled"]
                track = THEME["accent_disabled"]
                knob = "#FFFFFF"
            else:
                border = THEME["toggle_disabled_border"]
                track = THEME["toggle_disabled_bg"]
                knob = THEME["toggle_disabled_knob"]
        elif self._on:
            border = THEME["accent_hover"] if self._hover else THEME["accent"]
            track = border
            knob = "#FFFFFF"
        else:
            border = THEME["toggle_off_border"]
            track = "#F2F2F2" if self._hover else THEME["toggle_off_bg"]
            knob = THEME["toggle_off_knob"]

        # Outer pill (border)
        self.create_oval(ox, oy, ox + h, oy + h, fill=border, outline="")
        self.create_oval(ox + w - h, oy, ox + w, oy + h, fill=border, outline="")
        self.create_rectangle(ox + r, oy, ox + w - r, oy + h, fill=border, outline="")

        # Inner pill (track fill inset by 1px to avoid arc seam gaps)
        self.create_oval(ox + 1, oy + 1, ox + h - 1, oy + h - 1, fill=track, outline="")
        self.create_oval(
            ox + w - h + 1, oy + 1, ox + w - 1, oy + h - 1, fill=track, outline=""
        )
        self.create_rectangle(
            ox + r, oy + 1, ox + w - r, oy + h - 1, fill=track, outline=""
        )

        # Thumb knob (slightly larger on hover like Windows 11 Settings)
        travel = w - h
        cx = ox + r + self._pos * travel
        cy = oy + r
        kr = 7.0 if (self._hover and not self._disabled) else 6.0
        self.create_oval(cx - kr, cy - kr, cx + kr, cy + kr, fill=knob, outline="")


class NfcSettingsApp(tk.Tk):
    """Main Windows 11 Settings-inspired window for laptop NFC control."""

    def __init__(self):
        super().__init__()
        self._system = platform.system()
        self._family = _pick_font_family(self)
        self._queue = queue.Queue()
        self._busy = False
        self._closing = False
        self._poll_job = None
        self._request_id = 0
        self._last_checked = None
        self._status = {
            "available": False,
            "enabled": False,
            "platform": self._system,
            "message": "Checking NFC hardware status...",
        }
        self._last_error = ""
        self._window_icon = None
        self._header_icon = None
        self._monitor = None
        self._monitor_id = 0
        self._monitor_device = DEFAULT_NFC_DEVICE
        self._monitor_failed = False
        self._monitor_error = ""
        self._tag_state = "idle"
        self._tag_time = None
        self._tag_reset_job = None
        self._tag_reset_token = 0
        self._chime_procs = []

        self.title("NFC Settings")
        self.configure(bg=THEME["bg"])
        # Desktop font scaling can differ from Tk's reported screen DPI.
        scale = max(1, tkfont.Font(font=self._font(10)).metrics("linespace") / 17)
        width = min(int(570 * scale + 95), self.winfo_screenwidth() - 40)
        height = min(int(385 * scale + 255), self.winfo_screenheight() - 100)
        self.geometry(f"{width}x{height}")
        self.minsize(min(width, int(540 * scale)), min(height, int(350 * scale + 240)))
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<F5>", lambda _event: self.refresh())

        self._apply_window_icon()
        self._build_ui()
        self._render_status(animate=False)
        self.after(20, self.refresh)

    def _load_icon_photo(self, target_px=None):
        if not APP_ICON_PNG.is_file():
            return None
        try:
            photo = tk.PhotoImage(file=str(APP_ICON_PNG))
        except (tk.TclError, OSError):
            return None
        if target_px:
            max_dim = max(photo.width(), photo.height())
            factor = max(1, (max_dim + target_px - 1) // target_px)
            if factor > 1:
                photo = photo.subsample(factor, factor)
        return photo

    def _apply_window_icon(self):
        ico_applied = False
        if (self._system or "").lower() == "windows" and APP_ICON_ICO.is_file():
            try:
                self.iconbitmap(default=str(APP_ICON_ICO))
                ico_applied = True
            except (tk.TclError, OSError):
                ico_applied = False
        if not ico_applied:
            win_photo = self._load_icon_photo(target_px=256)
            if win_photo is not None:
                self._window_icon = win_photo
                try:
                    self.iconphoto(True, self._window_icon)
                except tk.TclError:
                    pass
        self._header_icon = self._load_icon_photo(target_px=48)

    def _font(self, size, weight="normal"):
        return (self._family, size, weight)

    def _make_card(self, parent, bg=THEME["surface"], border=THEME["border"]):
        return tk.Frame(
            parent,
            bg=bg,
            highlightthickness=1,
            highlightbackground=border,
            highlightcolor=border,
            bd=0,
        )

    def _build_ui(self):
        outer = tk.Frame(self, bg=THEME["bg"], padx=24, pady=20)
        outer.pack(fill=tk.BOTH, expand=True)

        # Header
        header = tk.Frame(outer, bg=THEME["bg"])
        header.pack(fill=tk.X, pady=(0, 14))

        if self._header_icon is not None:
            tk.Label(
                header,
                image=self._header_icon,
                bg=THEME["bg"],
                bd=0,
            ).pack(side=tk.LEFT, padx=(0, 12))
        else:
            fallback_icon = NfcIcon(header)
            fallback_icon.configure(bg=THEME["bg"])
            fallback_icon.set_state("on")
            fallback_icon.pack(side=tk.LEFT, padx=(0, 12))

        title_col = tk.Frame(header, bg=THEME["bg"])
        title_col.pack(side=tk.LEFT, fill=tk.X, expand=True)

        tk.Label(
            title_col,
            text="NFC",
            font=self._font(20, "bold"),
            fg=THEME["text"],
            bg=THEME["bg"],
            anchor="w",
        ).pack(fill=tk.X)

        tk.Label(
            title_col,
            text="Network & internet  \u203a  Near Field Communication",
            font=self._font(9),
            fg=THEME["text_secondary"],
            bg=THEME["bg"],
            anchor="w",
        ).pack(fill=tk.X, pady=(2, 0))

        self._refresh_btn = tk.Button(
            header,
            text="Refresh",
            font=self._font(9),
            fg=THEME["text"],
            bg=THEME["btn_bg"],
            activebackground=THEME["btn_active"],
            activeforeground=THEME["text"],
            disabledforeground=THEME["text_muted"],
            relief=tk.FLAT,
            bd=0,
            padx=14,
            pady=6,
            cursor="hand2",
            highlightthickness=1,
            highlightbackground=THEME["btn_border"],
            highlightcolor=THEME["accent"],
            command=self.refresh,
        )
        self._refresh_btn.pack(before=title_col, side=tk.RIGHT, anchor="s", pady=(6, 0))
        self._refresh_btn.bind(
            "<Enter>",
            lambda _e: self._refresh_btn.configure(bg=THEME["btn_hover"])
            if str(self._refresh_btn["state"]) != "disabled"
            else None,
        )
        self._refresh_btn.bind(
            "<Leave>",
            lambda _e: self._refresh_btn.configure(bg=THEME["btn_bg"]),
        )

        # Primary toggle card
        toggle_card = self._make_card(outer)
        toggle_card.pack(fill=tk.X, pady=(0, 10))

        toggle_inner = tk.Frame(toggle_card, bg=THEME["surface"], padx=16, pady=14)
        toggle_inner.pack(fill=tk.X)

        self._nfc_icon = NfcIcon(toggle_inner)
        self._nfc_icon.pack(side=tk.LEFT, padx=(0, 14))

        label_col = tk.Frame(toggle_inner, bg=THEME["surface"])
        label_col.pack(side=tk.LEFT, fill=tk.X, expand=True)

        tk.Label(
            label_col,
            text="Near Field Communication (NFC)",
            font=self._font(11, "bold"),
            fg=THEME["text"],
            bg=THEME["surface"],
            anchor="w",
        ).pack(fill=tk.X)

        self._toggle_subtitle = tk.Label(
            label_col,
            text="Turn NFC radio on or off for this device",
            font=self._font(9),
            fg=THEME["text_secondary"],
            bg=THEME["surface"],
            anchor="w",
        )
        self._toggle_subtitle.pack(fill=tk.X, pady=(2, 0))

        switch_col = tk.Frame(toggle_inner, bg=THEME["surface"])
        switch_col.pack(before=label_col, side=tk.RIGHT, padx=(12, 0))

        self._state_word = tk.Label(
            switch_col,
            text="Off",
            font=self._font(10),
            fg=THEME["text"],
            bg=THEME["surface"],
            width=4,
            anchor="e",
        )
        self._state_word.pack(side=tk.LEFT, padx=(0, 6))

        self._toggle = ToggleSwitch(switch_col, command=self._on_toggle_requested)
        self._toggle.pack(side=tk.LEFT)

        tabs = self._tabs = ttk.Notebook(outer)
        tabs.pack(fill=tk.BOTH, expand=True)
        settings = tk.Frame(tabs, bg=THEME["bg"], pady=6)
        reader = tk.Frame(tabs, bg=THEME["surface"], padx=16, pady=16)
        tabs.add(settings, text="  Overview  ")
        tabs.add(reader, text="  Card reader  ")
        self._build_reader(reader)
        tabs.bind("<<NotebookTabChanged>>",
                  lambda _event: self._clear_card() if tabs.select() != str(reader) else None)
        outer = settings

        # Device details & live status card
        details_card = self._make_card(outer)
        details_card.pack(fill=tk.X, pady=(0, 10))

        details_inner = tk.Frame(details_card, bg=THEME["surface"], padx=16, pady=14)
        details_inner.pack(fill=tk.X)

        tk.Label(
            details_inner,
            text="Device status",
            font=self._font(10, "bold"),
            fg=THEME["text"],
            bg=THEME["surface"],
            anchor="w",
        ).pack(fill=tk.X, pady=(0, 10))

        grid = tk.Frame(details_inner, bg=THEME["surface"])
        grid.pack(fill=tk.X)
        grid.columnconfigure(2, weight=1)

        self._hardware_icon, self._hardware_value = self._add_detail_row(
            grid, 0, "hardware", "NFC hardware"
        )
        self._power_icon, self._power_value = self._add_detail_row(
            grid, 1, "power", "Current state"
        )
        self._platform_icon, self._platform_value = self._add_detail_row(
            grid, 2, "platform", "Platform"
        )
        self._checked_icon, self._checked_value = self._add_detail_row(
            grid, 3, "clock", "Last checked"
        )
        self._tag_row_icon, self._tag_monitor_value = self._add_detail_row(
            grid, 4, "tag", "Tag monitor", is_last=True
        )

        # Status banner inside details card
        self._status_banner = tk.Frame(
            details_inner,
            bg=THEME["info_bg"],
            highlightthickness=1,
            highlightbackground=THEME["info_border"],
            bd=0,
        )
        self._status_banner.pack(fill=tk.X, pady=(12, 0))

        self._status_accent = tk.Frame(
            self._status_banner, bg=THEME["accent"], width=4
        )
        self._status_accent.pack(side=tk.LEFT, fill=tk.Y)

        banner_body = tk.Frame(
            self._status_banner, bg=THEME["info_bg"], padx=12, pady=10
        )
        banner_body.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._banner_body = banner_body

        self._status_glyph = StatusGlyph(banner_body, bg=THEME["info_bg"])
        self._status_glyph.pack(side=tk.LEFT, padx=(0, 10))

        status_text_col = tk.Frame(banner_body, bg=THEME["info_bg"])
        status_text_col.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._status_text_col = status_text_col

        self._status_title = tk.Label(
            status_text_col,
            text="Status",
            font=self._font(9, "bold"),
            fg=THEME["text"],
            bg=THEME["info_bg"],
            anchor="w",
        )
        self._status_title.pack(fill=tk.X)

        self._status_message = tk.Label(
            status_text_col,
            text="Checking NFC hardware status...",
            font=self._font(9),
            fg=THEME["text_secondary"],
            bg=THEME["info_bg"],
            anchor="w",
            justify=tk.LEFT,
            wraplength=440,
        )
        self._status_message.pack(fill=tk.X, pady=(2, 0))

        # Tag-monitor status banner inside details card
        self._tag_banner = tk.Frame(
            details_inner,
            bg=THEME["info_bg"],
            highlightthickness=1,
            highlightbackground=THEME["info_border"],
            bd=0,
        )
        self._tag_banner.pack(fill=tk.X, pady=(8, 0))

        self._tag_accent = tk.Frame(
            self._tag_banner, bg=THEME["border_strong"], width=4
        )
        self._tag_accent.pack(side=tk.LEFT, fill=tk.Y)

        tag_banner_body = tk.Frame(
            self._tag_banner, bg=THEME["info_bg"], padx=12, pady=9
        )
        tag_banner_body.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._tag_banner_body = tag_banner_body

        self._tag_status_icon = TagStatusIcon(tag_banner_body, bg=THEME["info_bg"])
        self._tag_status_icon.pack(side=tk.LEFT, padx=(0, 10))

        tag_text_col = tk.Frame(tag_banner_body, bg=THEME["info_bg"])
        tag_text_col.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._tag_text_col = tag_text_col

        self._tag_status_title = tk.Label(
            tag_text_col,
            text="Tag monitor inactive",
            font=self._font(9, "bold"),
            fg=THEME["text"],
            bg=THEME["info_bg"],
            anchor="w",
        )
        self._tag_status_title.pack(fill=tk.X)

        self._tag_status_message = tk.Label(
            tag_text_col,
            text="Turn NFC on to listen for tag found and lost events.",
            font=self._font(9),
            fg=THEME["text_secondary"],
            bg=THEME["info_bg"],
            anchor="w",
            justify=tk.LEFT,
            wraplength=440,
        )
        self._tag_status_message.pack(fill=tk.X, pady=(2, 0))

        # Permission guidance card
        self._guidance_card = self._make_card(tabs)
        tabs.add(self._guidance_card, text="  Help  ")

        self._guidance_inner = tk.Frame(
            self._guidance_card, bg=THEME["surface"], padx=16, pady=14
        )
        self._guidance_inner.pack(fill=tk.BOTH, expand=True)

        self._guidance_title = tk.Label(
            self._guidance_inner,
            text="Permissions & help",
            font=self._font(10, "bold"),
            fg=THEME["text"],
            bg=THEME["surface"],
            anchor="w",
        )
        self._guidance_title.pack(fill=tk.X)

        self._guidance_header = tk.Label(
            self._guidance_inner,
            text="",
            font=self._font(9, "bold"),
            fg=THEME["text_secondary"],
            bg=THEME["surface"],
            anchor="w",
            justify=tk.LEFT,
            wraplength=500,
        )
        self._guidance_header.pack(fill=tk.X, pady=(4, 6))

        self._guidance_body = tk.Label(
            self._guidance_inner,
            text="",
            font=self._font(9),
            fg=THEME["text_secondary"],
            bg=THEME["surface"],
            anchor="nw",
            justify=tk.LEFT,
            wraplength=500,
        )
        self._guidance_body.pack(fill=tk.BOTH, expand=True)

        self._wrappable_labels = (
            self._status_message,
            self._tag_status_message,
            self._guidance_header,
            self._guidance_body,
        )
        outer.bind("<Configure>", self._on_resize)

    def _build_reader(self, page):
        self._scan_id = None
        self._scan_timer = None
        self._scan_note = ""
        controls = tk.Frame(page, bg=THEME["surface"])
        controls.pack(fill=tk.X)
        self._read_btn = tk.Button(
            controls, text="Read card", command=self._toggle_scan, font=self._font(10, "bold"),
            bg=THEME["accent"], fg="white", activebackground=THEME["accent_hover"],
            activeforeground="white", relief="flat", padx=16, pady=7, cursor="hand2")
        self._read_btn.pack(side=tk.LEFT)
        tk.Button(controls, text="Clear", command=self._clear_card, relief="flat",
                  font=self._font(10), bg=THEME["bg"], padx=12, pady=7,
                  cursor="hand2").pack(side=tk.RIGHT)
        self._scan_status = tk.Label(page, anchor="w", justify="left", wraplength=410,
                                     font=self._font(10), bg=THEME["surface"], fg=THEME["accent"])
        self._scan_status.pack(fill=tk.X, pady=12)
        page.bind("<Configure>", lambda e: self._scan_status.configure(
            wraplength=max(200, e.width - 40)))
        tk.Label(page, text="Read only  ·  Results clear when you leave this tab.",
                 anchor="w", bg=THEME["surface"], fg=THEME["text_secondary"],
                 font=self._font(9)).pack(side=tk.BOTTOM, fill=tk.X, pady=(10, 0))
        from tkinter.scrolledtext import ScrolledText
        self._output = ScrolledText(page, width=1, height=1, wrap="word", state="disabled",
                                    bg=THEME["info_bg"], fg=THEME["text"], relief="flat",
                                    padx=12, pady=12, spacing1=3, font="TkFixedFont")
        self._output.pack(fill=tk.BOTH, expand=True)
        self._render_reader()

    def _render_reader(self):
        ready = False
        if self._system != "Linux":
            note = "Card reading requires a Linux NFC reader."
        elif not self._status["available"]:
            note = self._status["message"]
        elif not self._status["enabled"]:
            note = "Turn NFC on above to read a card."
        elif self._monitor_error:
            note = self._monitor_error
        elif self._tag_state in ("starting", "idle"):
            note = "Starting the reader… Approve any NFC prompts."
        else:
            ready = True
            note = self._scan_note or "Select Read card, then hold one card against the reader."
        self._scan_status.configure(text=note)
        self._read_btn.configure(text="Cancel" if self._scan_id else "Read card",
                                 state="normal" if ready else "disabled")

    def _clear_card(self):
        if self._scan_id and self._monitor:
            self._monitor.scan(False)
        if self._scan_timer:
            self.after_cancel(self._scan_timer)
        self._scan_timer = self._scan_id = None
        self._scan_note = ""
        self._output.configure(state="normal")
        self._output.delete("1.0", "end")
        self._output.configure(state="disabled")
        self._render_reader()

    def _toggle_scan(self):
        cancel = self._scan_id is not None
        self._clear_card()
        if cancel or not self._monitor:
            return
        self._scan_id = self._monitor.scan(True)
        if self._scan_id:
            self._scan_note = "Hold one card steady against the reader…"
            self._scan_timer = self.after(20000, self._scan_timeout)
        else:
            self._scan_note = "Reader unavailable. Click Refresh to retry."
        self._render_reader()

    def _scan_timeout(self):
        self._clear_card()
        self._scan_note = "No card read in 20 seconds. Try repositioning the card."
        self._render_reader()

    def _show_card(self, monitor_id, token, card):
        if monitor_id != self._monitor_id or token != self._scan_id or self._closing:
            return
        self.after_cancel(self._scan_timer)
        self._scan_timer = self._scan_id = None
        self._scan_note = datetime.now().strftime("Last scan at %H:%M:%S")
        self._output.configure(state="normal")
        self._output.insert("1.0", format_card(card))
        self._output.configure(state="disabled")
        self._render_reader()

    def _add_detail_row(self, parent, row_index, icon_kind, label_text, is_last=False):
        pad_bottom = 0 if is_last else 6
        icon = DetailIcon(parent, icon_kind)
        icon.grid(row=row_index, column=0, sticky="w", padx=(0, 8), pady=(0, pad_bottom))

        tk.Label(
            parent,
            text=label_text,
            font=self._font(9),
            fg=THEME["text_secondary"],
            bg=THEME["surface"],
            anchor="w",
        ).grid(row=row_index, column=1, sticky="w", padx=(0, 20), pady=(0, pad_bottom))

        value_label = tk.Label(
            parent,
            text="-",
            font=self._font(9, "bold"),
            fg=THEME["text"],
            bg=THEME["surface"],
            anchor="w",
        )
        value_label.grid(row=row_index, column=2, sticky="w", pady=(0, pad_bottom))
        return icon, value_label

    def _on_resize(self, event):
        wrap = max(220, event.width - 130)
        for label in self._wrappable_labels:
            label.configure(wraplength=wrap)

    def _set_busy(self, busy, message=None):
        self._busy = busy
        self._refresh_btn.configure(state=tk.DISABLED if busy else tk.NORMAL)
        if busy:
            self._toggle.set_state(self._status["enabled"], disabled=True, animate=False)
            if message:
                self._status_title.configure(text="Working")
                self._status_message.configure(text=message)
                self._set_banner_palette(
                    THEME["info_bg"],
                    THEME["info_border"],
                    THEME["accent"],
                    THEME["text"],
                    glyph_kind="working",
                )

    def _set_banner_palette(self, bg, border, accent, title_fg, glyph_kind="info"):
        self._status_banner.configure(bg=bg, highlightbackground=border, highlightcolor=border)
        self._status_accent.configure(bg=accent)
        self._banner_body.configure(bg=bg)
        self._status_text_col.configure(bg=bg)
        self._status_title.configure(bg=bg, fg=title_fg)
        self._status_message.configure(bg=bg)
        self._status_glyph.set_state(glyph_kind, accent, bg)

    def _set_tag_banner_palette(self, bg, border, accent, title_fg, icon_state):
        self._tag_banner.configure(bg=bg, highlightbackground=border, highlightcolor=border)
        self._tag_accent.configure(bg=accent)
        self._tag_banner_body.configure(bg=bg)
        self._tag_text_col.configure(bg=bg)
        self._tag_status_title.configure(bg=bg, fg=title_fg)
        self._tag_status_message.configure(bg=bg)
        self._tag_status_icon.set_state(icon_state, bg=bg)

    def _prune_chime_processes(self):
        alive = []
        for proc in self._chime_procs:
            try:
                if proc.poll() is None:
                    alive.append(proc)
            except Exception:
                pass
        self._chime_procs = alive

    def _play_tag_chime(self):
        if not TAG_CHIME_PATH.is_file():
            return
        if (self._system or "").lower() == "windows":
            try:
                import winsound

                winsound.PlaySound(
                    str(TAG_CHIME_PATH),
                    winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
                )
            except Exception:
                pass
            return

        argv = chime_player_command(self._system, str(TAG_CHIME_PATH))
        if not argv:
            return
        self._prune_chime_processes()
        try:
            proc = subprocess.Popen(
                argv,
                shell=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._chime_procs.append(proc)
        except Exception:
            pass

    def _cancel_tag_status_reset(self):
        self._tag_reset_token = getattr(self, "_tag_reset_token", 0) + 1
        job = getattr(self, "_tag_reset_job", None)
        self._tag_reset_job = None
        if job is not None:
            try:
                self.after_cancel(job)
            except tk.TclError:
                pass

    def _stop_tag_monitor(self):
        self._clear_card()
        self._cancel_tag_status_reset()
        self._monitor_id += 1
        monitor = self._monitor
        self._monitor = None
        if monitor is not None:
            try:
                monitor.stop()
            except Exception:
                pass

    def _start_tag_monitor(self):
        if self._closing or self._monitor is not None or self._monitor_failed:
            return
        self._monitor_id += 1
        monitor_id = self._monitor_id

        def on_event(event, _info=None):
            if event == "card":
                self._queue.put(("card", monitor_id, *_info))
                return
            self._queue.put(("monitor_event", monitor_id, event))

        def on_error(message):
            self._queue.put(
                (
                    "monitor_error",
                    monitor_id,
                    str(message or "NFC tag monitoring failed."),
                )
            )

        try:
            monitor_type = PkexecTagMonitor if self._system == "Linux" else NfcTagMonitor
            monitor = monitor_type(
                on_event, on_error=on_error, device_name=self._monitor_device
            )
            monitor.start()
        except Exception as exc:
            self._monitor = None
            self._monitor_failed = True
            self._monitor_error = str(exc) or exc.__class__.__name__
            self._tag_state = "error"
            self._tag_time = None
            self._render_tag_status()
            return

        self._monitor = monitor
        self._monitor_error = ""
        self._tag_state = "starting"
        self._tag_time = None
        self._render_tag_status()
        self._ensure_queue_polling()

    def _sync_tag_monitor(self):
        should_monitor = (
            not self._closing
            and bool(self._status["available"])
            and bool(self._status["enabled"])
        )
        if not should_monitor:
            self._stop_tag_monitor()
            self._monitor_failed = False
            self._monitor_error = ""
            self._tag_state = "idle"
            self._tag_time = None
        elif self._monitor is None and not self._monitor_failed:
            self._start_tag_monitor()
        self._render_tag_status()

    def _handle_monitor_event(self, monitor_id, event):
        if monitor_id != self._monitor_id or self._closing:
            return
        if event == "ready":
            self._cancel_tag_status_reset()
            self._tag_time = None
            self._tag_state = "watching"
            self._render_tag_status()
            return
        if event not in ("found", "lost"):
            return
        self._cancel_tag_status_reset()
        if should_play_chime(event, self._status["enabled"]):
            self._play_tag_chime()
        if event == "lost":
            self._tag_state = "watching"
            self._tag_time = None
            self._render_tag_status()
            return

        self._tag_state = "found"
        self._tag_time = datetime.now().strftime("%H:%M:%S")
        token = self._tag_reset_token

        def reset_status():
            if (self._closing or token != self._tag_reset_token
                    or self._tag_state != "found"):
                return
            self._tag_reset_job = None
            self._tag_state = "watching"
            self._tag_time = None
            self._render_tag_status()

        self._tag_reset_job = self.after(3000, reset_status)
        self._render_tag_status()

    def _handle_monitor_error(self, monitor_id, error_message):
        if monitor_id != self._monitor_id or self._closing:
            return
        self._stop_tag_monitor()
        self._monitor_failed = True
        self._monitor_error = tag_monitor_error_message(
            error_message or "Tag monitoring is unavailable."
        )
        self._tag_state = "error"
        self._tag_time = None
        self._render_tag_status()

    def _render_tag_status(self):
        self._render_reader()
        available = self._status["available"]
        enabled = self._status["enabled"]

        if self._tag_state == "error" or self._monitor_error:
            detail = self._monitor_error or "Tag monitoring is unavailable."
            self._tag_row_icon.set_color(THEME["warn"])
            self._tag_monitor_value.configure(text="Unavailable", fg=THEME["warn"])
            self._tag_status_title.configure(text="Tag monitor unavailable")
            self._tag_status_message.configure(
                text=f"{detail} Radio toggle remains usable."
            )
            self._set_tag_banner_palette(
                THEME["warn_bg"], THEME["warn_border"], THEME["warn"], THEME["warn"], "error"
            )
        elif not (available and enabled):
            self._tag_row_icon.set_color(THEME["text_muted"])
            self._tag_monitor_value.configure(text="Stopped", fg=THEME["text_muted"])
            self._tag_status_title.configure(text="Tag monitor inactive")
            self._tag_status_message.configure(
                text="Turn NFC on to listen for tag found and lost events."
            )
            self._set_tag_banner_palette(
                THEME["info_bg"],
                THEME["info_border"],
                THEME["border_strong"],
                THEME["text_secondary"],
                "idle",
            )
        elif self._tag_state in ("starting", "idle"):
            self._tag_row_icon.set_color(THEME["accent"])
            self._tag_monitor_value.configure(text="Starting…", fg=THEME["accent"])
            self._tag_status_title.configure(text="Starting NFC monitor")
            self._tag_status_message.configure(text="Waiting for reader setup and authorization.")
            self._set_tag_banner_palette(THEME["info_bg"], THEME["info_border"],
                                         THEME["accent"], THEME["text"], "idle")
        elif self._tag_state == "found":
            stamp = f" ({self._tag_time})" if self._tag_time else ""
            at_stamp = f" at {self._tag_time}" if self._tag_time else ""
            self._tag_row_icon.set_color(THEME["ok"])
            self._tag_monitor_value.configure(text=f"Tag found{stamp}", fg=THEME["ok"])
            self._tag_status_title.configure(text="Tag found")
            self._tag_status_message.configure(
                text=f"An NFC tag was detected on {self._monitor_device}{at_stamp}."
            )
            self._set_tag_banner_palette(
                THEME["ok_bg"], THEME["ok_border"], THEME["ok"], THEME["ok"], "found"
            )
        else:
            self._tag_row_icon.set_color(THEME["accent"])
            self._tag_monitor_value.configure(text="Listening", fg=THEME["accent"])
            self._tag_status_title.configure(text="Monitoring NFC tags")
            self._tag_status_message.configure(
                text=f"Listening for tag presence on {self._monitor_device}."
            )
            self._set_tag_banner_palette(
                THEME["info_bg"], THEME["info_border"], THEME["accent"], THEME["text"], "watching"
            )

    def _ensure_queue_polling(self):
        if self._closing or self._poll_job is not None:
            return
        self._poll_job = self.after(50, self._poll_queue)

    def refresh(self):
        if self._busy or self._closing:
            return
        self._monitor_failed = False
        self._monitor_error = ""
        if (self._system == "Linux" and self._monitor is not None
                and self._tag_state in ("watching", "found") and self._scan_id is None):
            if self._monitor.restart_poll():
                self._cancel_tag_status_reset()
                self._tag_state = "starting"
                self._tag_time = None
                self._render_tag_status()
        self._start_worker("refresh", get_status, None, "Checking NFC hardware status...")

    def _on_toggle_requested(self, target_enabled):
        if self._busy or self._closing or not self._status["available"]:
            return
        if not target_enabled:
            self._stop_tag_monitor()
            self._monitor_failed = False
            self._monitor_error = ""
            self._tag_state = "idle"
            self._tag_time = None
            self._render_tag_status()
        action = "Enabling NFC..." if target_enabled else "Disabling NFC..."
        self._start_worker("toggle", set_enabled, bool(target_enabled), action)

    def _start_worker(self, kind, fn, arg, busy_message):
        self._request_id += 1
        req_id = self._request_id
        self._set_busy(True, busy_message)

        def runner():
            try:
                raw = fn() if arg is None else fn(arg)
                result = _normalize_status(raw, self._system)
                error = ""
            except Exception as exc:
                result = None
                error = str(exc) or exc.__class__.__name__
            self._queue.put(("worker", req_id, kind, result, error))

        threading.Thread(target=runner, daemon=True).start()
        self._ensure_queue_polling()

    def _poll_queue(self):
        self._poll_job = None
        if self._closing:
            return

        self._prune_chime_processes()
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            msg_type = item[0]
            if msg_type == "worker":
                _, req_id, kind, result, error = item
                if req_id != self._request_id:
                    continue
                self._busy = False
                self._refresh_btn.configure(state=tk.NORMAL)
                self._last_checked = datetime.now().strftime("%H:%M:%S")

                if error:
                    self._last_error = error
                    if kind == "refresh":
                        self._status = {
                            "available": False,
                            "enabled": False,
                            "platform": self._system,
                            "message": error,
                        }
                else:
                    self._last_error = ""
                    self._status = result

                self._render_status(animate=True)
                self._sync_tag_monitor()
            elif msg_type == "card":
                self._show_card(*item[1:])
            elif msg_type == "monitor_event":
                _, monitor_id, event = item
                self._handle_monitor_event(monitor_id, event)
            elif msg_type == "monitor_error":
                _, monitor_id, error_message = item
                self._handle_monitor_error(monitor_id, error_message)

        if not self._closing and (
            self._busy or self._monitor is not None or not self._queue.empty()
        ):
            self._ensure_queue_polling()

    def _render_status(self, animate=True):
        available = self._status["available"]
        enabled = self._status["enabled"]
        system_name = self._status["platform"] or self._system
        status_msg = self._status["message"] or (
            "NFC is enabled." if enabled else "NFC is disabled."
        )
        display_msg = self._last_error or status_msg
        hard_blocked = _is_hardware_blocked(status_msg) or _is_hardware_blocked(self._last_error)
        permission_issue = _is_permission_issue(display_msg)

        # Toggle & state label
        toggle_disabled = (not available) or (hard_blocked and not enabled)
        self._toggle.set_state(enabled, disabled=toggle_disabled, animate=animate)

        if not available:
            self._state_word.configure(text="Off", fg=THEME["text_muted"])
            self._nfc_icon.set_state("neutral")
            self._toggle_subtitle.configure(text="NFC hardware not detected or unsupported")
        elif hard_blocked and not enabled:
            self._state_word.configure(text="Off", fg=THEME["warn"])
            self._nfc_icon.set_state("warn")
            self._toggle_subtitle.configure(text="Blocked by a hardware switch")
        elif enabled:
            self._state_word.configure(text="On", fg=THEME["text"])
            self._nfc_icon.set_state("on")
            self._toggle_subtitle.configure(text="NFC radio is turned on")
        else:
            self._state_word.configure(text="Off", fg=THEME["text"])
            self._nfc_icon.set_state("neutral")
            self._toggle_subtitle.configure(text="NFC radio is turned off")

        # Device details rows
        if available:
            self._hardware_icon.set_color(THEME["ok"])
            self._hardware_value.configure(text="Detected", fg=THEME["ok"])
            if hard_blocked and not enabled:
                self._power_icon.set_color(THEME["warn"])
                self._power_value.configure(text="Off (hardware switch)", fg=THEME["warn"])
            elif enabled:
                self._power_icon.set_color(THEME["ok"])
                self._power_value.configure(text="On", fg=THEME["ok"])
            else:
                self._power_icon.set_color(THEME["text_secondary"])
                self._power_value.configure(text="Off", fg=THEME["text"])
        else:
            self._hardware_icon.set_color(THEME["warn"])
            self._hardware_value.configure(text="Not detected", fg=THEME["warn"])
            self._power_icon.set_color(THEME["text_muted"])
            self._power_value.configure(text="Unavailable", fg=THEME["text_muted"])

        self._platform_value.configure(text=system_name, fg=THEME["text"])
        self._checked_value.configure(
            text=self._last_checked or "Pending...",
            fg=THEME["text"] if self._last_checked else THEME["text_muted"],
        )

        # Status banner
        if self._last_error or permission_issue:
            self._nfc_icon.set_state("err")
            self._status_title.configure(
                text="Permission required" if permission_issue else "Could not update NFC"
            )
            self._status_message.configure(text=display_msg)
            self._set_banner_palette(
                THEME["err_bg"], THEME["err_border"], THEME["err"], THEME["err"], glyph_kind="err"
            )
        elif not available or hard_blocked:
            self._status_title.configure(
                text="Hardware switch active" if hard_blocked else "NFC unavailable"
            )
            self._status_message.configure(text=display_msg)
            self._set_banner_palette(
                THEME["warn_bg"], THEME["warn_border"], THEME["warn"], THEME["warn"], glyph_kind="warn"
            )
        elif enabled:
            self._status_title.configure(text="NFC is on")
            self._status_message.configure(text=display_msg)
            self._set_banner_palette(
                THEME["ok_bg"], THEME["ok_border"], THEME["ok"], THEME["ok"], glyph_kind="ok"
            )
        else:
            self._status_title.configure(text="NFC is off")
            self._status_message.configure(text=display_msg)
            self._set_banner_palette(
                THEME["info_bg"], THEME["info_border"], THEME["accent"], THEME["text"], glyph_kind="info"
            )

        self._render_tag_status()

        # Permission guidance card
        header, lines = _guidance_for_platform(system_name, permission_issue, hard_blocked)
        self._guidance_header.configure(
            text=header,
            fg=THEME["err"] if permission_issue else (THEME["warn"] if hard_blocked else THEME["text_secondary"]),
        )
        self._guidance_body.configure(text="\n".join(f"\u2022  {line}" for line in lines))

        if permission_issue:
            card_border = THEME["err_border"]
        elif hard_blocked:
            card_border = THEME["warn_border"]
        else:
            card_border = THEME["border"]
        self._guidance_card.configure(
            highlightbackground=card_border, highlightcolor=card_border
        )

    def _on_close(self):
        self._closing = True
        self._stop_tag_monitor()
        if self._poll_job is not None:
            try:
                self.after_cancel(self._poll_job)
            except tk.TclError:
                pass
            self._poll_job = None
        self._toggle._cancel_anim()
        self.destroy()


def main():
    _enable_dpi_awareness()
    app = NfcSettingsApp()
    app.mainloop()


if __name__ == "__main__":
    main()
