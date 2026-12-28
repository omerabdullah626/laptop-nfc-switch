"""Shared Tk palette, NFC icons and keyboard-accessible radio switch."""

import tkinter as tk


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

    def set_state(self, state, _accent, bg):
        changed = state != self._state
        self._state = state
        if bg != self["bg"]:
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
        if (kind, fg, bg) == (self._kind, self._fg, self["bg"]):
            return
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


class StatusBanner(tk.Frame):
    """Shared layout for the radio and tag monitor status messages."""

    def __init__(self, parent, font, icon_type):
        bg = THEME["info_bg"]
        super().__init__(parent, bg=bg, highlightthickness=1, bd=0)
        self.accent = tk.Frame(self, width=4)
        self.accent.pack(side=tk.LEFT, fill=tk.Y)
        self.icon = icon_type(self, bg=bg)
        self.icon.pack(side=tk.LEFT, padx=(12, 10))
        self.title = tk.Label(self, font=font(9, "bold"), anchor="w", bg=bg)
        self.title.pack(fill=tk.X, padx=(0, 12), pady=(9, 0))
        self.message = tk.Label(self, font=font(9), anchor="w", justify=tk.LEFT,
                                bg=bg, fg=THEME["text_secondary"], wraplength=440)
        self.message.pack(fill=tk.X, padx=(0, 12), pady=(2, 9))

    def palette(self, bg, border, accent, title_fg, glyph_kind):
        self.configure(bg=bg, highlightbackground=border, highlightcolor=border)
        self.accent.configure(bg=accent)
        self.title.configure(bg=bg, fg=title_fg)
        self.message.configure(bg=bg)
        self.icon.set_state(glyph_kind, accent, bg)
