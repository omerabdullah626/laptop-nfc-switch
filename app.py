"""Cross-platform Tkinter desktop app with a Windows 11 Settings-style NFC toggle."""

from datetime import datetime
from pathlib import Path
import platform
import queue
import re
import shutil
import socket
import subprocess
import threading
import tkinter as tk
from tkinter import font as tkfont, ttk

from nfc_backend import get_status, set_enabled
from nfc_launcher import PkexecTagMonitor
from widgets import THEME, DetailIcon, NfcIcon, StatusBanner, StatusGlyph, TagStatusIcon, ToggleSwitch

ASSETS_DIR = Path(__file__).resolve().parent / "assets"
APP_ICON_PNG = ASSETS_DIR / "nfc-switch-icon.png"
APP_ICON_ICO = ASSETS_DIR / "nfc-switch-icon.ico"
TAG_CHIME_PATH = ASSETS_DIR / "tag-chime.wav"
DEFAULT_NFC_DEVICE = "nfc0"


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


class _UiQueue(queue.SimpleQueue):
    """Wake Tk on worker messages without calling Tk from a background thread."""

    def __init__(self, root, callback):
        super().__init__()
        self.root = root
        self.callback = callback
        self.event_driven = hasattr(root.tk, "createfilehandler")
        if self.event_driven:
            self.reader, self.writer = socket.socketpair()
            self.writer.setblocking(False)
            root.tk.createfilehandler(self.reader, tk.READABLE, self._wake)

    def put(self, item):
        super().put(item)
        if self.event_driven:
            try:
                self.writer.send(b"x")
            except OSError:
                # A full socket already has a pending wakeup, or Tk has closed.
                pass

    def _wake(self, _file, _mask):
        self.reader.recv(4096)
        self.callback()

    def close(self):
        if self.event_driven:
            self.root.tk.deletefilehandler(self.reader)
            self.reader.close()
            self.writer.close()


class NfcSettingsApp(tk.Tk):
    """Main Windows 11 Settings-inspired window for laptop NFC control."""

    def __init__(self):
        super().__init__()
        self._system = platform.system()
        self._family = _pick_font_family(self)
        self._queue = _UiQueue(self, self._poll_queue)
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
        self._chime = None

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
        self._render_tag_status()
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
        if self._window_icon is not None:
            factor = (max(self._window_icon.width(), self._window_icon.height()) + 47) // 48
            self._header_icon = self._window_icon.subsample(factor)
        else:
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

        self._build_header(outer)
        self._build_toggle(outer)

        tabs = self._tabs = ttk.Notebook(outer)
        tabs.pack(fill=tk.BOTH, expand=True)
        overview = tk.Frame(tabs, bg=THEME["bg"], pady=6)
        self._reader_page = tk.Frame(tabs, bg=THEME["surface"], padx=16, pady=16)
        self._scan_id = None
        self._read_btn = None
        tabs.add(overview, text="  Overview  ")
        tabs.add(self._reader_page, text="  Card reader  ")
        self._build_overview(overview)
        self._build_help(tabs)
        tabs.bind("<<NotebookTabChanged>>", self._tab_changed)
        tabs.bind("<Configure>", self._on_resize)

    def _tab_changed(self, _event):
        if self._tabs.select() != str(self._reader_page):
            self._clear_card()
        elif self._read_btn is None:
            self._build_reader(self._reader_page)
        else:
            self._render_reader()

    def _build_header(self, outer):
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

    def _build_toggle(self, outer):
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

    def _build_overview(self, outer):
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

        self._status_banner = StatusBanner(details_inner, self._font, StatusGlyph)
        self._status_banner.pack(fill=tk.X, pady=(12, 0))
        self._tag_banner = StatusBanner(details_inner, self._font, TagStatusIcon)
        self._tag_banner.pack(fill=tk.X, pady=(8, 0))

    def _build_help(self, tabs):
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
            self._status_banner.message,
            self._tag_banner.message,
            self._guidance_header,
            self._guidance_body,
        )

    def _build_reader(self, page):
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
        if self._read_btn is None:
            return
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
        if self._read_btn is None:
            return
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
        from card_view import format_card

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
                self._status_banner.title.configure(text="Working")
                self._status_banner.message.configure(text=message)
                self._status_banner.palette(
                    THEME["info_bg"],
                    THEME["info_border"],
                    THEME["accent"],
                    THEME["text"],
                    glyph_kind="working",
                )

    def _play_tag_chime(self):
        if self._chime is not None and self._chime.poll() is None:
            return
        argv = chime_player_command(self._system, TAG_CHIME_PATH)
        if not argv or not TAG_CHIME_PATH.is_file():
            return
        try:
            self._chime = subprocess.Popen(
                argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL)
        except OSError:
            return
        # Reap the player once it exits, without polling it on the UI thread.
        threading.Thread(target=self._chime.wait, daemon=True).start()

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
        if self._system != "Linux":
            self._tag_state = "error"
            self._monitor_error = "Tag monitoring requires Linux."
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
            monitor = PkexecTagMonitor(
                on_event, on_error=on_error, device_name=self._monitor_device
            )
            monitor.start()
        except Exception as exc:
            self._monitor = None
            self._monitor_failed = True
            self._monitor_error = str(exc) or exc.__class__.__name__
            self._tag_state = "error"
            self._tag_time = None
            return

        self._monitor = monitor
        self._monitor_error = ""
        self._tag_state = "starting"
        self._tag_time = None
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
            self._tag_banner.title.configure(text="Tag monitor unavailable")
            self._tag_banner.message.configure(
                text=f"{detail} Radio toggle remains usable."
            )
            self._tag_banner.palette(
                THEME["warn_bg"], THEME["warn_border"], THEME["warn"], THEME["warn"], "error"
            )
        elif not (available and enabled):
            self._tag_row_icon.set_color(THEME["text_muted"])
            self._tag_monitor_value.configure(text="Stopped", fg=THEME["text_muted"])
            self._tag_banner.title.configure(text="Tag monitor inactive")
            self._tag_banner.message.configure(
                text="Turn NFC on to listen for tag found and lost events."
            )
            self._tag_banner.palette(
                THEME["info_bg"],
                THEME["info_border"],
                THEME["border_strong"],
                THEME["text_secondary"],
                "idle",
            )
        elif self._tag_state in ("starting", "idle"):
            self._tag_row_icon.set_color(THEME["accent"])
            self._tag_monitor_value.configure(text="Starting…", fg=THEME["accent"])
            self._tag_banner.title.configure(text="Starting NFC monitor")
            self._tag_banner.message.configure(text="Waiting for reader setup and authorization.")
            self._tag_banner.palette(THEME["info_bg"], THEME["info_border"],
                                         THEME["accent"], THEME["text"], "idle")
        elif self._tag_state == "found":
            stamp = f" ({self._tag_time})" if self._tag_time else ""
            at_stamp = f" at {self._tag_time}" if self._tag_time else ""
            self._tag_row_icon.set_color(THEME["ok"])
            self._tag_monitor_value.configure(text=f"Tag found{stamp}", fg=THEME["ok"])
            self._tag_banner.title.configure(text="Tag found")
            self._tag_banner.message.configure(
                text=f"An NFC tag was detected on {self._monitor_device}{at_stamp}."
            )
            self._tag_banner.palette(
                THEME["ok_bg"], THEME["ok_border"], THEME["ok"], THEME["ok"], "found"
            )
        else:
            self._tag_row_icon.set_color(THEME["accent"])
            self._tag_monitor_value.configure(text="Listening", fg=THEME["accent"])
            self._tag_banner.title.configure(text="Monitoring NFC tags")
            self._tag_banner.message.configure(
                text=f"Listening for tag presence on {self._monitor_device}."
            )
            self._tag_banner.palette(
                THEME["info_bg"], THEME["info_border"], THEME["accent"], THEME["text"], "watching"
            )

    def _ensure_queue_polling(self):
        # Windows Tk has no file handlers. Only poll while a worker is active.
        if self._queue.event_driven or self._closing or self._poll_job is not None:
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
            self._status_banner.title.configure(
                text="Permission required" if permission_issue else "Could not update NFC"
            )
            self._status_banner.message.configure(text=display_msg)
            self._status_banner.palette(
                THEME["err_bg"], THEME["err_border"], THEME["err"], THEME["err"], glyph_kind="err"
            )
        elif not available or hard_blocked:
            self._status_banner.title.configure(
                text="Hardware switch active" if hard_blocked else "NFC unavailable"
            )
            self._status_banner.message.configure(text=display_msg)
            self._status_banner.palette(
                THEME["warn_bg"], THEME["warn_border"], THEME["warn"], THEME["warn"], glyph_kind="warn"
            )
        elif enabled:
            self._status_banner.title.configure(text="NFC is on")
            self._status_banner.message.configure(text=display_msg)
            self._status_banner.palette(
                THEME["ok_bg"], THEME["ok_border"], THEME["ok"], THEME["ok"], glyph_kind="ok"
            )
        else:
            self._status_banner.title.configure(text="NFC is off")
            self._status_banner.message.configure(text=display_msg)
            self._status_banner.palette(
                THEME["info_bg"], THEME["info_border"], THEME["accent"], THEME["text"], glyph_kind="info"
            )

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
        self._queue.close()
        self._toggle._cancel_anim()
        self.destroy()


def main():
    _enable_dpi_awareness()
    app = NfcSettingsApp()
    app.mainloop()


if __name__ == "__main__":
    main()
