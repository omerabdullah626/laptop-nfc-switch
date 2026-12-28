import json
import subprocess
import unittest
from unittest.mock import patch

import nfc_backend as backend


ON = "7 nfc unblocked unblocked nfc0\n"
OFF = "7 nfc blocked unblocked nfc0\n"
OTHER = "1 wlan unblocked unblocked nfc1\n2 nfc blocked unblocked bluetooth0\n"
INSTANCE = r"USB\VID_1234&PID_0001\5&ABC&0"


def result(stdout="", code=0, stderr=""):
    return subprocess.CompletedProcess([], code, stdout, stderr)


def reader(code=0, name="Vendor NFC Controller", kind="Proximity", identifier=INSTANCE):
    return dict(PNPClass=kind, Name=name, ConfigManagerErrorCode=code, PNPDeviceID=identifier)


def windows(*rows):
    return result(json.dumps(rows))


class BackendTests(unittest.TestCase):
    def setUp(self):
        system = patch.object(backend.platform, "system", return_value="Linux")
        run = patch.object(backend.subprocess, "run")
        self.system = system.start()
        self.addCleanup(system.stop)
        self.run = run.start()
        self.addCleanup(run.stop)

    def commands(self):
        return [call.args[0] for call in self.run.call_args_list]

    def refused(self, response, message, target=False):
        self.run.reset_mock()
        self.run.return_value = response
        status = backend.get_status()
        self.assertFalse(status["available"])
        self.assertFalse(status["enabled"])
        self.assertRegex(status["message"], message)
        with self.assertRaisesRegex(RuntimeError, message):
            backend.set_enabled(target)
        self.assertEqual(self.run.call_count, 2)
        self.assertEqual(self.commands()[0], self.commands()[1])

    def test_linux_status_and_no_change(self):
        self.run.return_value = result(OTHER + ON)
        expected = dict(available=True, enabled=True, platform="Linux", message="NFC is enabled.")
        self.assertEqual(backend.get_status(), expected)
        self.assertEqual(backend.set_enabled(True), expected)
        self.assertEqual(self.commands(), [
            ["rfkill", "--raw", "--noheadings", "--output", "ID,TYPE,SOFT,HARD,DEVICE"]
        ] * 2)

    def test_linux_requires_both_identifiers(self):
        self.refused(result(OTHER), "No supported")
        self.refused(result(ON.replace("nfc0", "nfc1")), "No supported")

    def test_linux_ambiguous(self):
        self.refused(result(ON + "9 nfc blocked unblocked nfc1"), "Multiple")

    def test_linux_invalid_output(self):
        for data, error in [(ON.replace("7", "all"), "Invalid"),
                            (ON + "7 wlan blocked blocked wifi", "Duplicate"),
                            (ON.replace("unblocked", "unknown"), "state"),
                            ("7 nfc", "Unexpected")]:
            with self.subTest(data=data):
                self.refused(result(data), error)

    def test_linux_hardware_block(self):
        self.run.return_value = result("0 nfc unblocked blocked nfc0")
        status = backend.get_status()
        self.assertTrue(status["available"])
        self.assertFalse(status["enabled"])
        self.assertIn("hardware", status["message"])
        with self.assertRaisesRegex(RuntimeError, "hardware"):
            backend.set_enabled(True)
        self.assertEqual(self.run.call_count, 2)

    def check_change(self, before, after, target, command):
        self.run.reset_mock()
        self.run.side_effect = [before, result(), after]
        status = backend.set_enabled(target)
        self.assertIs(status["enabled"], target)
        self.assertTrue(status["available"])
        self.assertEqual(status["platform"], self.system.return_value)
        query, change, verify = self.commands()
        self.assertEqual(query, verify)
        self.assertEqual(change, command)
        for call in self.run.call_args_list:
            self.assertIs(call.kwargs["shell"], False)
            self.assertEqual(call.kwargs["stdin"], subprocess.DEVNULL)
            self.assertGreater(call.kwargs["timeout"], 0)

    def test_linux_toggle_only_matching_id(self):
        self.check_change(result(OTHER + ON), result(OFF), False, ["rfkill", "block", "7"])
        self.check_change(result(OFF), result(ON), True, ["rfkill", "unblock", "7"])

    def test_disable_persists_under_hardware_block(self):
        self.check_change(result("0 nfc unblocked blocked nfc0"),
                          result("0 nfc blocked blocked nfc0"),
                          False, ["rfkill", "block", "0"])

    def test_linux_permission_error(self):
        self.run.side_effect = [result(ON), result("", 1, "Operation not permitted")]
        with self.assertRaisesRegex(RuntimeError, "Permission denied.*rfkill"):
            backend.set_enabled(False)
        self.assertEqual(self.run.call_count, 2)

    def test_verification_failure(self):
        for after in (ON, OFF.replace("7", "8")):
            self.run.side_effect = [result(ON), result(), result(after)]
            with self.assertRaisesRegex(RuntimeError, "verify"):
                backend.set_enabled(False)

    def test_windows_toggle_by_instance(self):
        self.system.return_value = "Windows"
        on = windows(reader(), reader(name="Bluetooth", identifier="other"))
        off = windows(reader(22, name="Near Field Communication Reader"))
        self.check_change(on, off, False, ["pnputil.exe", "/disable-device", INSTANCE])
        self.check_change(off, on, True, ["pnputil.exe", "/enable-device", INSTANCE])
        query = self.commands()[0]
        self.assertIn("-NonInteractive", query)
        self.assertNotIn(INSTANCE, query[-1])
        self.assertIn("Present = TRUE", query[-1])
        self.assertIn("PNPClass = 'Proximity'", query[-1])

    def test_windows_excludes_unrelated_devices(self):
        self.system.return_value = "Windows"
        self.refused(windows(reader(kind="Net"), reader(name="NFControl"),
                             reader(name="Proximity Sensor")), "No supported")

    def test_windows_ambiguous(self):
        self.system.return_value = "Windows"
        self.refused(windows(reader(), reader(22, identifier=r"ACPI\NFC1\0")), "Multiple")

    def test_windows_unsupported_data(self):
        self.system.return_value = "Windows"
        for response, error in [(result("bad"), "Invalid"), (result("{}"), "Unexpected"),
                                (windows(reader(10)), "PnP code"),
                                (windows(reader(identifier="/deviceid")), "instance ID"),
                                (windows(reader(identifier=INSTANCE + '; echo "bad"')), "instance ID")]:
            with self.subTest(error=error):
                self.refused(response, error)

    def test_windows_access_denied(self):
        self.system.return_value = "Windows"
        self.run.side_effect = [windows(reader()), result("Access is denied.", 5)]
        with self.assertRaisesRegex(RuntimeError, "Administrator"):
            backend.set_enabled(False)

    def test_command_errors(self):
        for error, message in [(FileNotFoundError(), "not installed"),
                               (PermissionError(), "Permission denied"),
                               (subprocess.TimeoutExpired("rfkill", 20), "timed out"),
                               (OSError("failed"), "Cannot run")]:
            self.run.side_effect = error
            self.refused(None, message)

    def test_unsupported_platform(self):
        self.system.return_value = "Darwin"
        self.assertFalse(backend.get_status()["available"])
        with self.assertRaisesRegex(RuntimeError, "unsupported"):
            backend.set_enabled(True)
        self.run.assert_not_called()

    def test_non_boolean(self):
        with self.assertRaisesRegex(RuntimeError, "boolean"):
            backend.set_enabled("false")
        self.run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
