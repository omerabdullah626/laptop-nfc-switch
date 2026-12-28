"""Pure UI-notification policy tests; no Tk window or NFC hardware is used."""
import unittest
from unittest.mock import patch

import app


class NotificationPolicyTests(unittest.TestCase):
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
