"""Pure UI-notification policy tests; no Tk window or NFC hardware is used."""
import unittest
from unittest.mock import Mock, patch

import app


class NotificationPolicyTests(unittest.TestCase):
    def test_only_linux_uses_pkexec_and_queues_events(self):
        ui = Mock(_system="Linux", _closing=False, _monitor=None,
                  _monitor_failed=False, _monitor_id=0, _monitor_device="nfc0")
        with patch("app.PkexecTagMonitor") as monitor:
            app.NfcSettingsApp._start_tag_monitor(ui)
            monitor.return_value.start.assert_called_once()
            monitor.call_args.args[0]("found", {"uid": "secret"})
            ui._queue.put.assert_called_with(("monitor_event", 1, "found"))
            monitor.call_args.kwargs["on_error"]("cancelled")
            ui._queue.put.assert_called_with(("monitor_error", 1, "cancelled"))
            app.NfcSettingsApp._stop_tag_monitor(ui)
            monitor.return_value.stop.assert_called_once()

    def test_windows_skips_linux_worker(self):
        ui = Mock(_system="Windows", _closing=False, _monitor=None, _monitor_failed=False)
        with patch("app.PkexecTagMonitor") as monitor:
            app.NfcSettingsApp._start_tag_monitor(ui)
            monitor.assert_not_called()
            self.assertEqual(ui._tag_state, "error")

    def test_found_expires_without_a_removal_event(self):
        ui = Mock(_monitor_id=4, _closing=False, _status={"enabled": True},
                  _tag_state="watching", _tag_time=None, _monitor_error="",
                  _tag_reset_job=None, _tag_reset_token=0)
        app.NfcSettingsApp._handle_monitor_event(ui, 4, "found")
        reset = ui.after.call_args.args[1]

        reset()

        self.assertEqual(ui._tag_state, "watching")
        self.assertIsNone(ui._tag_time)
        ui._render_tag_status.assert_called()

    def test_lost_event_returns_ui_to_listening(self):
        ui = Mock(_monitor_id=4, _closing=False, _status={"enabled": True},
                  _tag_state="watching", _tag_time=None, _monitor_error="",
                  _tag_reset_job=None, _tag_reset_token=0)
        ui._cancel_tag_status_reset.side_effect = (
            lambda: app.NfcSettingsApp._cancel_tag_status_reset(ui)
        )
        app.NfcSettingsApp._handle_monitor_event(ui, 4, "found")

        app.NfcSettingsApp._handle_monitor_event(ui, 4, "lost")

        self.assertEqual(ui._tag_state, "watching")
        self.assertIsNone(ui._tag_time)
        ui.after_cancel.assert_called_once()

    def test_stale_reset_does_not_hide_a_later_tag_event(self):
        ui = Mock(_monitor_id=4, _closing=False, _status={"enabled": True},
                  _tag_state="watching", _tag_time=None, _monitor_error="",
                  _tag_reset_job=None, _tag_reset_token=0)
        ui._cancel_tag_status_reset.side_effect = (
            lambda: app.NfcSettingsApp._cancel_tag_status_reset(ui)
        )
        app.NfcSettingsApp._handle_monitor_event(ui, 4, "found")
        reset = ui.after.call_args.args[1]
        app.NfcSettingsApp._handle_monitor_event(ui, 4, "lost")

        reset()

        self.assertEqual(ui._tag_state, "watching")

    def test_chime_only_for_found_event_while_nfc_is_enabled(self):
        self.assertTrue(app.should_play_chime("found", True))
        self.assertFalse(app.should_play_chime("lost", True))
        self.assertFalse(app.should_play_chime("found", False))
        self.assertFalse(app.should_play_chime("lost", False))
        self.assertFalse(app.should_play_chime("other", True))

    def test_linux_prefers_available_low_latency_player(self):
        present = {"paplay": None, "pw-play": "/usr/bin/pw-play", "aplay": "/usr/bin/aplay"}
        with patch.object(app.shutil, "which", side_effect=lambda name: present.get(name)):
            self.assertEqual(app.chime_player_command("Linux", "/tmp/tag-chime.wav"),
                             ["pw-play", "/tmp/tag-chime.wav"])

    def test_no_linux_player_returns_none(self):
        with patch.object(app.shutil, "which", return_value=None):
            self.assertIsNone(app.chime_player_command("Linux", "/tmp/tag-chime.wav"))

    def test_macos_uses_afplay(self):
        with patch.object(app.shutil, "which", return_value="/usr/bin/afplay"):
            self.assertEqual(app.chime_player_command("Darwin", "/tmp/tag-chime.wav"),
                             ["afplay", "/tmp/tag-chime.wav"])

    def test_windows_uses_native_winsound_path(self):
        self.assertIsNone(app.chime_player_command("Windows", "/tmp/tag-chime.wav"))

    def test_monitor_permission_error_explains_linux_capability(self):
        message = app.tag_monitor_error_message(
            "NFC monitor: [Errno 1] Operation not permitted"
        )
        self.assertIn("CAP_NET_ADMIN", message)

    def test_other_monitor_errors_are_preserved(self):
        self.assertEqual(
            app.tag_monitor_error_message("NFC monitor: no compatible target"),
            "NFC monitor: no compatible target",
        )


if __name__ == "__main__":
    unittest.main()
