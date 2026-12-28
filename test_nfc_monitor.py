"""Wire-level tests. Every socket is replaced before starting a monitor."""

import ctypes
import errno
import gc
import io
import os
import queue
import socket
import stat
import struct
import subprocess
import threading
import unittest
import weakref
from pathlib import Path
from unittest.mock import Mock, patch

import nfc_monitor
from nfc_monitor import NfcTagMonitor


def attr(kind, data):
    return struct.pack("=HH", len(data) + 4, kind) + data + bytes(-len(data) % 4)


def number(kind, value):
    return attr(kind, struct.pack("=I", value))


def packet(family, seq, data, flags=0):
    return struct.pack("=IHHII", 16 + len(data), family, flags, seq, 0) + data


def message(cmd, attrs, seq=0, family=42, flags=0):
    return packet(family, seq, bytes([cmd, 1, 0, 0]) + attrs, flags)


INDEX = number(1, 2)
MASK = number(3, 0x126)
DEVICE = INDEX + attr(2, b"nfc2\0") + MASK
GROUPS = attr(1, attr(1, b"other\0") + number(2, 10))
GROUPS += attr(0x8002, attr(1, b"events\0") + number(2, 77))
FAMILY = attr(1, struct.pack("=H", 42)) + attr(2, b"nfc\0")


TARGET = number(4, 99) + number(3, 0x34) + attr(7, b"secret")
DETAIL = {"device_name": "nfc2", "device_index": 2}


def lost(name=b"nfc2", target=99):
    return message(12, attr(2, name + b"\0") + number(4, target))


def found():
    return message(9, INDEX)


def done(seq, status=0, flags=2):
    return packet(3, seq, struct.pack("=i", status), flags)


class Datagram(bytearray):
    pass


class FakeTarget:
    def __init__(self):
        self.closed = False

    def fileno(self):
        return 123

    def close(self):
        self.closed = True


class FakeSocket:
    def __init__(self):
        self.inbox = queue.Queue()
        self.closed = threading.Event()
        self.started = threading.Event()
        self.second_started = threading.Event()
        self.third_started = threading.Event()
        self.start_count = 0
        self.start_events = []
        self.requests = []
        self.family = FAMILY + attr(0x8007, GROUPS)
        self.device = DEVICE
        self.device_is_up = False
        self.start_error = 0
        self.dev_up_error = 0
        self.dump = lambda seq: [message(8, TARGET, seq, flags=2), done(seq)]
        self.dump_refs = []
        self.dump_sent = threading.Event()
        self.waiting_for_done = threading.Event()
        self.before_ack = b""
        self.separate_before_ack = []
        self.membership = None

    def bind(self, address):
        self.address = address

    def settimeout(self, seconds):
        self.timeout = seconds

    def setsockopt(self, *args):
        self.membership = args

    def sendto(self, data, address):
        size, family, flags, seq, pid, cmd = struct.unpack_from("=IHHIIB", data)
        self.requests.append((family, cmd, flags, data[20:], address))
        if family == 16:
            reply = message(1, self.family, seq, 16)
        elif cmd == 1:
            reply = message(1, self.device, seq)
        elif cmd == 8:
            for part in self.dump(seq):
                data = Datagram(part)
                self.dump_refs.append(weakref.ref(data))
                self.inbox.put((data, (0, 0)))
            self.dump_sent.set()
            return size
        elif cmd in (2, 3, 7):
            error = self.dev_up_error if cmd == 2 else 0
            if cmd == 2 and not error:
                self.device_is_up = True
            elif cmd == 2 and error == errno.EALREADY:
                self.device_is_up = True
            elif cmd == 3 and not error:
                self.device_is_up = False
            reply = packet(2, seq, struct.pack("=i", -error) + data[:16])
        else:
            error = self.start_error if cmd == 6 else errno.EINVAL
            reply = packet(2, seq, struct.pack("=i", -error) + data[:16])
            if cmd == 6:
                for event in self.separate_before_ack:
                    self.inbox.put((event, (0, 0)))
                self.separate_before_ack.clear()
                if self.start_events:
                    self.before_ack = self.start_events.pop(0) + self.before_ack
                reply = self.before_ack + reply
                self.before_ack = b""
                self.started.set()
                self.start_count += 1
                if self.start_count == 2:
                    self.second_started.set()
                if self.start_count == 3:
                    self.third_started.set()
        self.inbox.put((reply, (0, 0)))
        return size

    def recvfrom(self, size):
        try:
            return self.inbox.get(timeout=min(self.timeout, 0.02))
        except queue.Empty:
            if self.dump_sent.is_set():
                self.waiting_for_done.set()
            raise socket.timeout

    def close(self):
        self.closed.set()


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.sock = FakeSocket()
        self.targets = []
        self.factory = self.enterContext(patch("socket.socket", side_effect=self.open_socket))
        libc = self.enterContext(patch("ctypes.CDLL")).return_value
        self.connect = libc.connect
        self.connect.return_value = 0
        self.errors = []
        self.events = queue.Queue()
        self.monitor = NfcTagMonitor(lambda *args: self.events.put(args),
                                     self.errors.append, "nfc2")
        self.addCleanup(self.monitor.stop)

    def open_socket(self, family, kind, protocol):
        if family == socket.AF_NETLINK:
            return self.sock
        self.assertEqual((family, kind, protocol), (39, socket.SOCK_SEQPACKET, 0))
        self.targets.append(FakeTarget())
        return self.targets[-1]

    def failed(self):
        self.monitor.start()
        self.assertTrue(self.sock.closed.wait(1))
        self.monitor.stop()
        self.assertFalse(self.monitor.running)
        self.assertEqual(len(self.errors), 1)
        self.assertIsInstance(self.errors[0], str)
        self.assertNotIn("secret", self.errors[0])

    def test_device_is_powered_before_poll_and_released_after_stop(self):
        self.monitor.start()
        self.assertTrue(self.sock.started.wait(1))
        self.monitor.stop()
        self.assertEqual([request[1] for request in self.sock.requests], [3, 1, 2, 6, 7, 3])
        self.assertEqual(self.sock.requests[2][3], INDEX)
        self.assertEqual(self.sock.requests[-1][3], INDEX)
        self.assertFalse(self.sock.device_is_up)

    def test_already_powered_device_is_not_taken_down(self):
        self.sock.dev_up_error = errno.EALREADY
        self.monitor.start()
        self.assertTrue(self.sock.started.wait(1))
        self.monitor.stop()
        self.assertEqual([request[1] for request in self.sock.requests], [3, 1, 2, 6, 7])
        self.assertTrue(self.sock.device_is_up)

    def test_requested_scan_uses_held_target_without_second_chime(self):
        reader = self.monitor.reader = nfc_monitor._Reader()
        self.sock.start_events = [found()]
        target = TARGET + attr(6, b"\x08")
        self.sock.dump = lambda seq: [message(8, target, seq, flags=2), done(seq)]
        with patch("builtins.print") as output:
            self.monitor.start()
            self.assertEqual(self.events.get(timeout=1), ("ready", {}))
            self.assertEqual(self.events.get(timeout=1), ("found", DETAIL))
            self.assertTrue(self.sock.second_started.wait(1))
            output.assert_not_called()
            reader.pending = 1
            self.sock.inbox.put((found(), (0, 0)))
            self.assertTrue(self.sock.third_started.wait(1))
            self.monitor.stop()
            self.assertTrue(self.events.empty())
            output.assert_called_once()
            line = output.call_args.args[0]
            self.assertTrue(line.startswith("1 "))
            self.assertEqual(nfc_monitor._parse_card(line[2:])["uid"], b"secret".hex())

    def test_matching_removal_rearms_immediately(self):
        self.sock.start_events = [found()]
        self.monitor.start()
        self.assertEqual(self.events.get(timeout=1), ("found", DETAIL))
        self.assertTrue(self.sock.second_started.wait(1))
        for removal in (lost(), message(12, INDEX + number(4, 99))):
            self.sock.inbox.put((removal, (0, 0)))
            self.assertEqual(self.events.get(timeout=1), ("lost", DETAIL))
            self.sock.inbox.put((found(), (0, 0)))
            self.assertEqual(self.events.get(timeout=1), ("found", DETAIL))

    def test_refresh_restarts_poll_and_rearms_chime(self):
        reader = self.monitor.reader = nfc_monitor._Reader()
        self.sock.start_events = [found()]
        self.monitor.start()
        self.assertEqual(self.events.get(timeout=1), ("ready", {}))
        self.assertEqual(self.events.get(timeout=1), ("found", DETAIL))
        self.assertTrue(self.sock.second_started.wait(1))
        reader.restart.set()
        self.assertEqual(self.events.get(timeout=1), ("ready", {}))
        self.assertEqual([r[1] for r in self.sock.requests[-2:]], [7, 6])
        self.sock.inbox.put((found(), (0, 0)))
        self.assertEqual(self.events.get(timeout=1), ("found", DETAIL))

    def test_rearmed_poll_detects_next_tap_after_quiet(self):
        self.sock.start_events = [found()]
        with patch.object(nfc_monitor, "PRESENCE_QUIET_SECONDS", 0.05):
            self.monitor.start()
            self.assertEqual(self.events.get(timeout=1), ("found", DETAIL))
            self.assertTrue(self.sock.second_started.wait(1))
            self.assertEqual(self.events.get(timeout=1), ("lost", DETAIL))
            self.sock.inbox.put((found(), (0, 0)))
            self.assertEqual(self.events.get(timeout=1), ("found", DETAIL))
            self.assertTrue(self.sock.third_started.wait(1))
            self.monitor.stop()

    def test_explicit_lifecycle_and_exact_wire_requests(self):
        self.assertFalse(self.monitor.running)
        self.monitor.stop()
        self.factory.assert_not_called()
        self.monitor.start()
        self.assertTrue(self.sock.started.wait(1))
        self.monitor.start()
        self.assertTrue(self.monitor.running)
        self.monitor.stop()
        self.monitor.stop()
        self.factory.assert_called_once_with(socket.AF_NETLINK, socket.SOCK_RAW, 16)
        self.assertEqual(self.sock.membership, (270, 1, 77))
        self.assertEqual(self.sock.requests, [
            (16, 3, 1, attr(2, b"nfc\0"), (0, 0)),
            (42, 1, 1, INDEX, (0, 0)),
            (42, 2, 5, INDEX, (0, 0)),
            (42, 6, 5, INDEX + MASK, (0, 0)),
            (42, 7, 5, INDEX, (0, 0)),
            (42, 3, 5, INDEX, (0, 0)),
        ])
        self.assertTrue(self.sock.closed.is_set())
        self.assertFalse(self.monitor.running)
        self.assertEqual(self.errors, [])

    def test_rearms_on_repeated_detects_without_target_lost(self):
        self.sock.separate_before_ack = [message(9, number(1, 0)), found()]
        self.sock.start_events = [found()]
        self.monitor.start()
        self.assertEqual(self.events.get(timeout=1), ("found", DETAIL))
        self.assertTrue(self.sock.third_started.wait(1))
        self.assertEqual(self.sock.requests[-1], (42, 6, 5, INDEX + MASK, (0, 0)))
        self.assertEqual(self.connect.call_count, 2)
        self.assertTrue(all(target.closed for target in self.targets))
        self.assertTrue(self.events.empty())
        self.monitor.stop()
        self.assertTrue(self.sock.closed.is_set())
        self.assertEqual([r[1] for r in self.sock.requests], [3, 1, 2, 6, 8, 6, 8, 6, 7, 3])
        self.assertEqual(self.errors, [])

    def test_filters_notifications_and_stops_while_active(self):
        self.sock.before_ack = (message(9, number(1, 0)) + lost()
                                + message(9, INDEX, family=43) + message(10, INDEX)
                                + message(9, INDEX + attr(7, b"secret")))
        self.monitor.start()
        self.assertEqual(self.events.get(timeout=1), ("found", DETAIL))
        self.assertTrue(self.sock.second_started.wait(1))
        self.assertTrue(self.targets[0].closed)
        self.sock.inbox.put((lost(), (123, 0)))
        self.sock.inbox.put((lost(b"nfc20") + lost(target=98) +
                             message(12, INDEX + number(4, 98)), (0, 0)))
        self.assertFalse(self.sock.third_started.wait(0.1))
        self.monitor.stop()
        self.assertTrue(self.sock.closed.is_set())
        self.assertTrue(all(target.closed for target in self.targets))
        self.assertTrue(self.events.empty())
        self.assertEqual(self.errors, [])

    def test_dump_waits_for_matching_done_and_preserves_loss(self):
        self.sock.before_ack = message(9, INDEX)
        self.sock.dump = lambda seq: [
            message(8, number(4, 1) + number(3, 8), seq, flags=2),
            message(8, TARGET, seq, flags=2) + done(seq + 1)]
        self.monitor.start()
        self.assertTrue(self.sock.dump_sent.wait(1))
        self.assertTrue(self.sock.waiting_for_done.wait(1))
        self.assertTrue(self.events.empty())
        self.connect.assert_not_called()
        self.sock.inbox.put((lost() + packet(3, 5, b"", 2), (0, 0)))
        self.assertEqual(self.events.get(timeout=1), ("found", DETAIL))
        self.assertTrue(self.sock.second_started.wait(1))
        self.assertEqual(self.events.get(timeout=1), ("lost", DETAIL))
        self.assertTrue(self.events.empty())
        self.monitor.stop()
        self.assertEqual(self.errors, [])

    def test_stop_during_incomplete_dump(self):
        self.sock.before_ack = message(9, INDEX)
        self.sock.dump = lambda seq: [message(8, TARGET, seq, flags=2)]
        self.monitor.start()
        self.assertTrue(self.sock.waiting_for_done.wait(1))
        gc.collect()
        released = self.sock.dump_refs[0]() is None
        self.monitor.stop()
        self.assertTrue(self.sock.closed.is_set())
        self.assertEqual(self.errors, [])
        self.assertTrue(released, "Target datagram retained while waiting for DONE")
        self.connect.assert_not_called()
        self.assertTrue(self.events.empty())

    def assert_dump_failure(self, dump):
        self.sock.before_ack = message(9, INDEX)
        self.sock.dump = dump
        self.failed()
        self.assertEqual(self.targets, [])
        self.assertTrue(self.events.empty())

    def test_empty_dump_rearms_poll(self):
        self.sock.before_ack = message(9, INDEX)
        calls = [0]

        def dump(seq):
            calls[0] += 1
            if calls[0] == 1:
                return [done(seq)]
            return [message(8, TARGET, seq, flags=2), done(seq)]

        self.sock.dump = dump
        self.monitor.start()
        self.assertTrue(self.sock.second_started.wait(1))
        self.assertEqual(calls[0], 1)
        self.assertEqual([request[1] for request in self.sock.requests].count(6), 2)
        self.assertTrue(self.events.empty())
        self.monitor.stop()
        self.assertEqual(self.errors, [])
        self.assertTrue(self.sock.closed.is_set())

    def test_malformed_later_target(self):
        self.assert_dump_failure(lambda seq: [message(8, TARGET, seq, flags=2),
                                              message(8, number(4, 3), seq, flags=2) + done(seq)])

    def test_no_common_protocol(self):
        self.assert_dump_failure(lambda seq: [message(8, number(4, 0) + number(3, 8),
                                                      seq, flags=2) + done(seq)])

    def test_truncated_done(self):
        self.assert_dump_failure(lambda seq: [message(8, TARGET, seq, flags=2)
                                              + packet(3, seq, b"x", 2)])

    def test_failed_done(self):
        self.assert_dump_failure(lambda seq: [message(8, TARGET, seq, flags=2)
                                              + done(seq, -errno.EIO)])

    def test_interrupted_dump(self):
        self.assert_dump_failure(lambda seq: [message(8, TARGET, seq, flags=2)
                                              + done(seq, flags=0x12)])

    def test_unsupported_nfc_socket(self):
        self.sock.before_ack = message(9, INDEX)
        self.factory.side_effect = [self.sock, OSError(errno.EAFNOSUPPORT, "unsupported")]
        self.failed()
        self.assertIn("unsupported", self.errors[0])
        self.assertTrue(self.events.empty())

    def test_target_removed_before_connect_does_not_stop_monitor(self):
        self.sock.before_ack = found()
        self.connect.return_value = -1
        self.enterContext(patch.object(ctypes, "get_errno", return_value=errno.ENODEV))
        self.monitor.start()
        self.assertTrue(self.sock.second_started.wait(1))
        self.assertTrue(self.targets[0].closed)
        self.assertTrue(self.events.empty())
        self.assertTrue(self.errors == [])
        self.monitor.stop()

    def test_wrong_name(self):
        self.sock.device = INDEX + attr(2, b"nfc20\0") + MASK
        self.failed()
        self.assertFalse(self.sock.started.is_set())

    def test_wrong_index(self):
        self.sock.device = number(1, 3) + DEVICE[len(INDEX):]
        self.failed()
        self.assertFalse(self.sock.started.is_set())

    def test_no_protocols(self):
        self.sock.device = DEVICE[:-len(MASK)] + number(3, 0)
        self.failed()
        self.assertFalse(self.sock.started.is_set())

    def test_missing_events_group(self):
        self.sock.family = FAMILY + attr(7, attr(1, attr(1, b"other\0") + number(2, 5)))
        self.failed()
        self.assertEqual(len(self.sock.requests), 1)

    def test_truncated_attribute(self):
        self.sock.device = DEVICE[:-1]
        self.failed()
        self.assertFalse(self.sock.started.is_set())

    def test_busy_poll_is_never_stopped(self):
        self.sock.start_error = errno.EBUSY
        self.failed()
        self.assertNotIn(7, [request[1] for request in self.sock.requests])
        self.assertEqual(self.sock.requests[-1][1], 3)

    def test_malformed_notification_cleans_up(self):
        self.monitor.start()
        self.assertTrue(self.sock.started.wait(1))
        self.sock.inbox.put((message(9, attr(1, b"x") + attr(7, b"secret")), (0, 0)))
        self.assertTrue(self.sock.closed.wait(1))
        self.monitor.stop()
        self.assertEqual([request[1] for request in self.sock.requests][-2:], [7, 3])
        self.assertTrue(self.events.empty())
        self.assertEqual(len(self.errors), 1)
        self.assertNotIn("secret", self.errors[0])

    def test_unsupported_socket(self):
        self.factory.side_effect = OSError(errno.EAFNOSUPPORT, "unsupported")
        reported = queue.Queue()
        monitor = NfcTagMonitor(self.events.put, reported.put)
        self.addCleanup(monitor.stop)
        monitor.start()
        self.assertIn("unsupported", reported.get(timeout=1))


class HelperTests(unittest.TestCase):
    @patch("nfc_monitor.NfcTagMonitor")
    def test_helper_only_emits_presence_and_sanitized_error(self, monitor):
        def start():
            event, error = monitor.call_args.args
            event("found", {"uid": "secret"})
            event("lost", {"data": "secret"})
            error("secret")

        monitor.return_value.start.side_effect = start
        monitor.return_value.running = False
        with patch("select.select", return_value=([], [], [])), patch("sys.stdout", io.StringIO()) as out:
            nfc_monitor.run_helper()
        self.assertEqual(out.getvalue().splitlines(),
                         ['{"event": "found"}', '{"event": "lost"}', '{"event": "error"}'])
        monitor.return_value.stop.assert_called_once()

    @patch("nfc_monitor.NfcTagMonitor")
    def test_control_pipe_closed_before_or_after_auth(self, monitor):
        eof = ([object()], [], [])
        with patch("select.select", return_value=eof):
            nfc_monitor.run_helper()
        monitor.return_value.start.assert_not_called()
        with patch("select.select", side_effect=[([], [], []), eof]):
            nfc_monitor.run_helper()
        monitor.return_value.start.assert_called_once()
        monitor.return_value.stop.assert_called_once()

    destination = Path("/usr/local/libexec/laptop-nfc-switch/nfc_monitor.py")
    prefix = ["/usr/bin/pkexec", "--disable-internal-agent"]
    install = prefix + ["/usr/bin/install", "-D", "-T", "-o", "0", "-g", "0",
                        "-m", "0644", "--", "/proc/self/fd/0", str(destination)]
    run_command = prefix + ["/usr/bin/python3", "-I", "-S", str(destination), "--monitor"]

    def setUp(self):
        self.source = Path(nfc_monitor.__file__).resolve()
        self.reviewed = self.source.read_bytes()
        self.local = self.installed = self.reviewed
        self.metadata = Mock(st_uid=0, st_mode=stat.S_IFREG | 0o644)
        self.directory = Mock(st_uid=0, st_mode=stat.S_IFDIR | 0o755)

        def metadata(path):
            if path == self.destination:
                if self.installed is None:
                    raise FileNotFoundError
                return self.metadata
            self.assertIn(path, self.destination.parents)
            return self.directory

        def read(path):
            if path == self.source:
                return self.local
            self.assertEqual(path, self.destination)
            return self.installed

        self.enterContext(patch.object(Path, "lstat", metadata))
        self.enterContext(patch.object(Path, "read_bytes", read))
        self.launch = self.enterContext(patch("subprocess.Popen"))
        self.proc = self.launch.return_value
        self.proc.stdin = io.BytesIO()
        self.proc.stdout = io.BytesIO()
        self.proc.wait.return_value = 127
        self.events = []
        self.errors = queue.Queue()
        self.monitor = nfc_monitor.PkexecTagMonitor(
            lambda event, info: self.events.append((event, info)), self.errors.put)
        self.addCleanup(self.monitor.stop)

    def test_stream_and_command(self):
        self.proc.stdout = io.BytesIO(b'{"event": "found"}\n{"event": "lost"}\n{"event": "error"}\n')
        self.monitor.start()
        self.assertIn("monitor", self.errors.get(timeout=1).lower())
        self.monitor.stop()
        self.assertEqual(self.events, [("found", {}), ("lost", {})])
        self.launch.assert_called_once_with(
            self.run_command,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.proc.wait.assert_called_once()

    def simulate_install(self, status=0, update=True):
        installer = Mock()
        def launch(command, **kwargs):
            if command == self.install:
                stream = kwargs["stdin"]
                self.snapshot = stream.read()
                with self.assertRaises(PermissionError):
                    os.write(stream.fileno(), b"tamper")
                return installer
            return self.proc

        def wait():
            if update:
                self.installed = self.reviewed
            return status

        installer.wait.side_effect = wait
        self.launch.side_effect = launch
        return installer

    def commands(self):
        return [call.args[0] for call in self.launch.call_args_list]

    def test_first_install_before_launch(self):
        self.installed = None
        self.simulate_install()
        self.monitor.start()
        self.errors.get(timeout=1)
        self.assertEqual(self.commands(), [self.install, self.run_command])
        self.assertEqual(self.snapshot, self.reviewed)

    def test_stale_helper_updated(self):
        self.installed = b"old"
        self.simulate_install()
        self.monitor.start()
        self.errors.get(timeout=1)
        self.assertEqual(self.commands(), [self.install, self.run_command])

    def test_install_must_actually_match(self):
        self.installed = b"old"
        self.simulate_install(update=False)
        self.monitor.start()
        self.errors.get(timeout=1)
        self.assertEqual(self.commands(), [self.install])

    def test_recheck_owner_after_install(self):
        self.installed = None
        self.metadata.st_uid = 1000
        self.simulate_install()
        self.monitor.start()
        self.errors.get(timeout=1)
        self.assertEqual(self.commands(), [self.install])

    def test_unsafe_existing_path_fails_closed(self):
        self.launch.side_effect = PermissionError
        for node, uid, mode in [
                (self.metadata, 1000, stat.S_IFREG | 0o644),
                (self.metadata, 0, stat.S_IFREG | 0o664),
                (self.metadata, 0, stat.S_IFREG | 0o646),
                (self.metadata, 0, stat.S_IFLNK | 0o777),
                (self.metadata, 0, stat.S_IFIFO | 0o644),
                (self.directory, 0, stat.S_IFDIR | 0o775),
                (self.directory, 1000, stat.S_IFDIR | 0o755)]:
            with self.subTest(uid=uid, mode=mode):
                with patch.object(node, "st_uid", uid), patch.object(node, "st_mode", mode):
                    monitor = nfc_monitor.PkexecTagMonitor(None, self.errors.put)
                    monitor.start()
                    self.errors.get(timeout=1)
                    monitor.stop()
                    self.launch.assert_not_called()

    def test_unreviewed_source_refused(self):
        self.local = self.installed = b"changed"
        self.monitor.start()
        self.errors.get(timeout=1)
        self.launch.assert_not_called()

    def test_source_changed_during_prompt_blocks_launch(self):
        self.installed = None
        installer = self.simulate_install()

        def changed():
            self.installed = self.reviewed
            self.local = b"changed during authorization"
            return 0

        installer.wait.side_effect = changed
        self.monitor.start()
        self.errors.get(timeout=1)
        self.assertEqual(self.commands(), [self.install])

    def test_install_cancelled(self):
        self.installed = None
        self.simulate_install(status=126)
        self.monitor.start()
        self.assertIn("cancel", self.errors.get(timeout=1).lower())
        self.assertEqual(self.commands(), [self.install])

    def test_stop_during_install_prevents_launch(self):
        self.installed = None
        installer = self.simulate_install()
        def stopped():
            self.monitor.stop()
            self.installed = self.reviewed
            return 0
        installer.wait.side_effect = stopped
        self.monitor.start()
        self.monitor._thread.join(timeout=1)
        self.assertEqual(self.commands(), [self.install])
        self.assertTrue(self.errors.empty())

    def test_missing_pkexec(self):
        self.launch.side_effect = FileNotFoundError("secret")
        self.monitor.start()
        message = self.errors.get(timeout=1)
        self.assertIn("pkexec", message)
        self.assertNotIn("secret", message)

    def test_cancelled_auth(self):
        self.proc.wait.return_value = 126
        self.monitor.start()
        self.assertIn("cancel", self.errors.get(timeout=1).lower())

    def test_invalid_output_is_private(self):
        self.proc.stdout = io.BytesIO(b'{"event":"found","uid":"secret"}\n')
        self.monitor.start()
        self.assertNotIn("secret", self.errors.get(timeout=1))
        self.assertEqual(self.events, [])

    def test_stop_closes_pipe_and_reaps_without_error(self):
        reader, writer = os.pipe()
        self.proc.stdout = os.fdopen(reader, "rb")
        self.proc.stdin = os.fdopen(writer, "wb")
        launched = threading.Event()
        def launch(*args, **kwargs):
            launched.set()
            return self.proc
        self.launch.side_effect = launch
        self.monitor.start()
        self.assertTrue(launched.wait(1))
        self.monitor.stop()
        self.assertTrue(self.proc.stdin.closed)
        self.assertTrue(self.proc.stdout.closed)
        self.proc.wait.assert_called_once()
        self.assertTrue(self.errors.empty())
