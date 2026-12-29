"""Card fixtures and a Tk smoke test. No live reader or authorization needed."""
import json
import os
from pathlib import Path
import runpy
import threading
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

import app
from card_view import format_card
from nfc_monitor import _parse_card, _read_card, _Reader


def read(protocol, *responses, **attrs):
    raw = Mock()
    raw.recv.side_effect = [b"\x00" + packet for packet in responses]
    result = _read_card(raw, protocol, attrs, threading.Event())
    return result, [call.args[0] for call in raw.sendall.call_args_list]


class DesktopLauncherTests(unittest.TestCase):
    @patch("app.main")
    def test_dedicated_executable(self, main):
        root = app.ASSETS_DIR.parent
        entry = root / "laptop-nfc-switch.desktop"
        fields = dict(line.split("=", 1) for line in entry.read_text().splitlines() if "=" in line)
        self.assertEqual(fields["TryExec"], fields["Exec"])
        self.assertEqual(Path(fields["Exec"]).name, entry.stem)
        script = root / entry.stem
        self.assertTrue(os.access(script, os.X_OK))
        runpy.run_path(str(script), run_name="__main__")
        main.assert_called_once_with()


class ReaderTests(unittest.TestCase):
    def test_type2_text(self):
        header = bytes(12) + bytes.fromhex("e1100200")
        message = b"\xd1\x01\x05T\x02enHi"
        block = (b"\x03\x09" + message + b"\xfe").ljust(16, b"\0")
        card, commands = read(2, header, block, uid="04ab", sak="00")
        self.assertEqual(commands, [b"\x30\0", b"\x30\x04"])
        text = format_card(_parse_card(json.dumps(card)))
        self.assertIn("04 AB", text)
        self.assertIn("Text\nHi", text)
        self.assertIn(block.hex(" ").upper(), text)

    def test_type4_uri(self):
        ok = bytes.fromhex("9000")
        cc = bytes.fromhex("000f20003b00340406e104010000ff")
        message = b"\xd1\x01\x04U\x04abc"
        card, commands = read(4, ok, ok, cc + ok, ok, b"\0\x08" + ok, message + ok)
        self.assertIn("https://abc", format_card(card))
        self.assertEqual(commands[-1], bytes.fromhex("00b0000208"))
        self.assertEqual({c[1] for c in commands}, {0xa4, 0xb0})

    def test_restricted_and_unsupported(self):
        card, commands = read(6, bytes.fromhex("6982"), sensb="aabb")
        self.assertEqual(len(commands), 1)
        self.assertIn("restricted", format_card(card))
        self.assertIn("AA BB", format_card(card))
        card, commands = read(2, sak="08")
        self.assertEqual(commands, [])
        self.assertEqual(card["status"], "metadata")

    def test_partial_and_malformed(self):
        header = bytes(12) + bytes.fromhex("e1100400")
        card, _ = read(2, header, bytes(16), b"")
        self.assertEqual(card["status"], "partial")
        self.assertEqual(card["data"], "00" * 16)
        for invalid in ({"uid": "invalid"}, {"data": "aa"*1025}, {"other": "ab"}):
            with self.assertRaises(ValueError):
                _parse_card(json.dumps({**card, **invalid}))

    def test_new_request_survives_old_completion(self):
        reader = _Reader()
        reader.pending = 3
        with patch("builtins.print") as output:
            reader.complete(1, {})
            output.assert_not_called()
            reader.complete(3, {})
            output.assert_called_once()
        self.assertIsNone(reader.pending)

    @patch("app.NfcSettingsApp.refresh")
    @patch("app.PkexecTagMonitor")
    def test_window_scan_and_clear(self, monitor, refresh):
        try:
            window = app.NfcSettingsApp()
        except tk.TclError as exc:
            if "display" in str(exc):
                self.skipTest(str(exc))
            raise
        self.addCleanup(window._on_close)
        self.assertEqual(window._header_icon.width(), 72)
        if window._system == "Linux":
            launcher = (app.ASSETS_DIR.parent / "laptop-nfc-switch.desktop").read_text()
            self.assertIn(f"StartupWMClass={window.winfo_class()}\n", launcher)
            self.assertIn(f"/assets/{app.APP_ICON_PNG.name}\n", launcher)
            self.assertEqual(window._window_icon.width(), 240)
        window._system = "Linux"
        window._status.update(available=True, enabled=True)
        window._sync_tag_monitor()
        self.assertIsNone(window._read_btn)
        window._tabs.select(1)
        window.update()
        self.assertEqual(str(window._read_btn["state"]), "disabled")
        def drain_events():
            if window._queue.event_driven:
                window.update()
                self.assertIsNone(window._poll_job)
            else:
                window.after_cancel(window._poll_job)
                window._poll_queue()

        emit = monitor.call_args.args[0]
        worker = threading.Thread(target=emit, args=("ready",))
        worker.start()
        worker.join()
        drain_events()
        monitor.return_value.scan.side_effect = [1, 2, 3]
        window._read_btn.invoke()
        window._read_btn.invoke()
        window._read_btn.invoke()
        card = dict(protocol=2, data="", uid="aabb", status="metadata")
        emit("card", (1, card))
        drain_events()
        self.assertEqual(window._output.get("1.0", "end-1c"), "")
        emit("card", (3, card))
        drain_events()
        self.assertIn("AA BB", window._output.get("1.0", "end"))
        window._tabs.select(0)
        window.update()
        self.assertEqual(window._output.get("1.0", "end-1c"), "")
