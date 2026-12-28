"""Opt-in Linux NFC presence notifications. Callbacks run on the worker thread."""

import ctypes
import errno
import hashlib
import json
import os
import re
import select
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
from collections import deque
from contextlib import closing
from pathlib import Path


# linux/{netlink,genetlink,nfc}.h. Wire integers are native endian.
NETLINK_GENERIC, SOL_NETLINK, NETLINK_ADD_MEMBERSHIP = 16, 270, 1
NLMSG_ERROR, NLMSG_DONE = 2, 3
NLM_F_REQUEST, NLM_F_ACK, NLM_F_DUMP, NLM_F_DUMP_INTR = 1, 4, 0x300, 0x10
GENL_ID_CTRL, CTRL_CMD_NEWFAMILY, CTRL_CMD_GETFAMILY = 16, 1, 3
FAMILY_ID, FAMILY_NAME, MCAST_GROUPS = 1, 2, 7
GROUP_NAME, GROUP_ID = 1, 2
GET_DEVICE, DEV_UP, DEV_DOWN, START_POLL, STOP_POLL, GET_TARGET = 1, 2, 3, 6, 7, 8
TARGETS_FOUND, TARGET_LOST = 9, 12
DEVICE_INDEX, DEVICE_NAME, PROTOCOLS, TARGET_INDEX = 1, 2, 3, 4
AF_NFC = getattr(socket, "AF_NFC", 39)
NFC_SOCKPROTO_RAW = 0
NFC_PROTOCOL_MASK = 0xfe  # Linux NFC protocol numbers 1 through 7
PRESENCE_QUIET_SECONDS = 2.0
_HEADER = struct.Struct("=IHHII")
_ATTR = struct.Struct("=HH")


def _attr(kind, value):
    return _ATTR.pack(4 + len(value), kind) + value + bytes(-len(value) % 4)


def _records(data, header):
    """Walk aligned messages or attributes without decoding unused values."""
    data = memoryview(data)
    while data:
        if len(data) < header.size:
            raise ValueError("Truncated netlink header")
        length, *fields = header.unpack_from(data)
        if not header.size <= length <= len(data):
            raise ValueError("Invalid netlink record length")
        yield (*fields, data[header.size:length])
        data = data[(length + 3) & ~3:]


def _attrs(data, *wanted):
    result = {}
    for kind, value in _records(data, _ATTR):
        kind &= 0x3fff  # strip NLA flags, including NLA_F_NESTED
        if kind in wanted:
            if kind in result:
                raise ValueError("Duplicate netlink attribute")
            result[kind] = value
    return result


def _number(attrs, kind, fmt="=I"):
    value = attrs.get(kind)
    if value is None or len(value) != struct.calcsize(fmt):
        raise ValueError("Missing or invalid numeric netlink attribute")
    return struct.unpack(fmt, value)[0]


def _generic(data):
    if len(data) < 4:
        raise ValueError("Truncated generic netlink header")
    return data[0], data[4:]


def _connect_target(sock, device, target, protocol):
    # Python sockets lack a sockaddr_nfc address converter. Linux lays out
    # the family followed by two padding bytes and three native u32 fields.
    address = struct.pack("=H2xIII", AF_NFC, device, target, protocol)
    address_buffer = ctypes.create_string_buffer(address)
    connect = ctypes.CDLL(None, use_errno=True).connect
    connect.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_uint)
    connect.restype = ctypes.c_int
    if connect(sock.fileno(), ctypes.byref(address_buffer), len(address)) < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def _check_status(data):
    if len(data) < 4:
        raise ValueError("Truncated netlink status")
    status = struct.unpack_from("=i", data)[0]
    if status < 0:
        raise OSError(-status, os.strerror(-status))
    if status:
        raise ValueError("Invalid netlink status")


# Linux NFC target attributes and maximum byte lengths (linux/nfc.h).
_CARD_FIELDS = {5: ("atqa", 2), 6: ("sak", 1), 7: ("uid", 10),
                8: ("sensb", 12), 9: ("sensf", 18), 26: ("dsfid", 1),
                27: ("iso_uid", 8), 32: ("ats", 254)}
_MAX_DATA = 1024


def _read_card(raw, protocol, fields, stopped):
    """Only fixed Type 2 READ and Type 4 NDEF selection/read operations."""
    result = dict(fields, protocol=protocol, status="metadata", data="")
    deadline = time.monotonic() + 1.5

    def exchange(command):
        remaining = deadline - time.monotonic()
        if stopped.is_set() or remaining <= 0:
            raise TimeoutError
        raw.settimeout(min(remaining, 0.5))
        raw.sendall(command)
        packet = raw.recv(512)
        # Linux NFC SOCK_SEQPACKET prefixes successful responses with zero.
        if packet[:1] != b'\x00':
            raise ValueError
        return packet[1:]

    def apdu(command):
        response = exchange(command)
        if response[-2:] != b'\x90\x00':
            if response[-2:] in (b'\x69\x82', b'\x69\x85'):
                raise PermissionError
            raise ValueError
        return response[:-2]

    def binary(offset, size):
        data = apdu(struct.pack(">BBHB", 0, 0xb0, offset, size))
        if len(data) != size:
            raise ValueError
        return data

    try:
        if protocol == 2 and fields.get("sak", "00") == "00":
            header = exchange(b'\x30\x00')
            if len(header) != 16 or header[12] != 0xe1:
                raise ValueError
            if header[15] >> 4:
                raise PermissionError
            size = header[14] * 8
            limit = min(size, 1008)
            for offset in range(0, limit, 16):
                block = exchange(bytes((0x30, 4 + offset // 4)))
                if len(block) != 16:
                    raise ValueError
                result["data"] += block[:limit-offset].hex()
        elif protocol in (4, 6):
            apdu(bytes.fromhex("00 A4 04 00 07 D2760000850101 00"))
            apdu(bytes.fromhex("00 A4 00 0C 02 E103"))
            cc = binary(0, 15)
            if cc[7:9] != b'\x04\x06' or cc[9:11] in (b'\x00\x00', b'\xff\xff'):
                raise ValueError
            if cc[13]:
                raise PermissionError
            chunk = min(240, int.from_bytes(cc[3:5], "big"))
            if not chunk:
                raise ValueError
            apdu(bytes.fromhex("00 A4 00 0C 02") + cc[9:11])
            size = int.from_bytes(binary(0, 2), "big")
            limit = min(size, _MAX_DATA)
            for offset in range(0, limit, chunk):
                result["data"] += binary(2 + offset, min(chunk, limit-offset)).hex()
        else:
            return result
        result["status"] = "partial" if size > limit else "ok"
    except PermissionError:
        result["status"] = "restricted"
    except (OSError, ValueError):
        result["status"] = "partial" if result["data"] else "unavailable"
    return result


def _parse_card(line):
    card = json.loads(line)
    limits = dict(_CARD_FIELDS.values(), data=_MAX_DATA)
    if (not isinstance(card, dict) or type(card.get("protocol")) is not int
            or card["protocol"] not in range(1, 8) or "data" not in card
            or card.get("status") not in ("ok", "partial", "metadata", "restricted", "unavailable")):
        raise ValueError
    for key, value in card.items():
        if key in ("protocol", "status"):
            continue
        if (key not in limits or not isinstance(value, str) or len(value) > limits[key]*2
                or not re.fullmatch(r"(?:[0-9a-f]{2})*", value)):
            raise ValueError
    return card


class _Stopped(Exception):
    """A request was cancelled by the monitor's owner."""


class _Netlink:
    def __init__(self, sock, stopped):
        self.stopped = stopped
        self.sock = sock
        self.seq = 0
        self.pending = deque()
        self.events = deque()
        self.family = None

    def receive(self):
        if not self.pending:
            try:
                data, sender = self.sock.recvfrom(65536)
            except socket.timeout:
                return None
            if sender[0] != 0:
                return None
            self.pending.extend(_records(data, _HEADER))
        if not self.pending:
            return None
        family, flags, seq, pid, body = self.pending.popleft()
        if seq == 0 and family == self.family:
            cmd, attrs = _generic(body)
            if cmd == TARGETS_FOUND:
                index = _number(_attrs(attrs, DEVICE_INDEX), DEVICE_INDEX)
                self.events.append((cmd, index, None))
            elif cmd == TARGET_LOST:
                fields = _attrs(attrs, DEVICE_NAME, DEVICE_INDEX, TARGET_INDEX)
                if TARGET_INDEX in fields:
                    if DEVICE_NAME in fields:
                        source = bytes(fields[DEVICE_NAME])
                    elif DEVICE_INDEX in fields:
                        source = _number(fields, DEVICE_INDEX)
                    else:
                        return family, seq, flags, body
                    self.events.append((cmd, source, _number(fields, TARGET_INDEX)))
        return family, seq, flags, body

    def request(self, family, cmd, attrs, reply=None, *, target_protocols=None,
                allow_stopped=False, card=None):
        self.seq += 1
        flags = NLM_F_REQUEST
        dumping = target_protocols is not None
        selected = None
        saw_target = False
        if dumping:
            flags |= NLM_F_DUMP
        elif reply is None:
            flags |= NLM_F_ACK
        body = struct.pack("=BBH", cmd, 1, 0) + attrs
        header = _HEADER.pack(16 + len(body), family, flags, self.seq, 0)
        self.sock.sendto(header + body, (0, 0))
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if self.stopped.is_set() and not allow_stopped:
                raise _Stopped
            record = self.receive()
            if record is None or record[1] != self.seq:
                continue
            kind, _, flags, data = record
            if dumping and flags & NLM_F_DUMP_INTR:
                raise ValueError("Interrupted NFC target dump")
            if kind == NLMSG_ERROR:
                _check_status(data)
                if dumping:
                    continue
                if reply is None:
                    return
            elif dumping and kind == NLMSG_DONE:
                if data:
                    _check_status(data)
                if selected is None:
                    if not saw_target:
                        return None
                    raise ValueError("No compatible NFC target found")
                return selected
            elif kind == family:
                response, values = _generic(data)
                if response == reply:
                    if not dumping:
                        return values
                    fields = _attrs(values, TARGET_INDEX, PROTOCOLS,
                                    *(_CARD_FIELDS if card is not None else ()))
                    target = _number(fields, TARGET_INDEX)
                    common = _number(fields, PROTOCOLS) & target_protocols & NFC_PROTOCOL_MASK
                    saw_target = True
                    if common and selected is None:
                        protocol = (common & -common).bit_length() - 1
                        selected = target, protocol
                        if card is not None:
                            for key, (label, limit) in _CARD_FIELDS.items():
                                if key in fields and 0 < len(fields[key]) <= limit:
                                    card[label] = fields[key].hex()
                    # Attribute views also reference the unused UID bytes.
                    # Release the datagram before blocking for another part.
                    del fields, values, data, record
                    continue
            raise ValueError("Unexpected netlink response")
        raise TimeoutError("NFC netlink request timed out")

    def discover(self):
        data = self.request(GENL_ID_CTRL, CTRL_CMD_GETFAMILY,
                            _attr(FAMILY_NAME, b"nfc\0"), CTRL_CMD_NEWFAMILY)
        attrs = _attrs(data, FAMILY_ID, FAMILY_NAME, MCAST_GROUPS)
        self.family = _number(attrs, FAMILY_ID, "=H")
        if self.family <= GENL_ID_CTRL or attrs.get(FAMILY_NAME) != b"nfc\0":
            raise ValueError("Invalid NFC netlink family")
        for _, group in _records(attrs.get(MCAST_GROUPS, b""), _ATTR):
            fields = _attrs(group, GROUP_NAME, GROUP_ID)
            if fields.get(GROUP_NAME) == b"events\0":
                group_id = _number(fields, GROUP_ID)
                if group_id:
                    return group_id
        raise ValueError("NFC events group unavailable")

    def monitor(self, name, index, emit, reader=None):
        group = self.discover()
        if self.stopped.is_set():
            return
        device = _attr(DEVICE_INDEX, struct.pack("=I", index))
        data = self.request(self.family, GET_DEVICE, device, GET_DEVICE)
        attrs = _attrs(data, DEVICE_INDEX, DEVICE_NAME, PROTOCOLS)
        wire_name = name.encode("ascii") + b"\0"
        if (_number(attrs, DEVICE_INDEX) != index or
                attrs.get(DEVICE_NAME) != wire_name):
            raise ValueError("NFC device does not match requested name and index")
        protocols = _number(attrs, PROTOCOLS)
        if not protocols:
            raise ValueError("NFC device has no supported protocols")
        poll = device + _attr(PROTOCOLS, bytes(attrs[PROTOCOLS]))
        self.sock.setsockopt(SOL_NETLINK, NETLINK_ADD_MEMBERSHIP, group)
        ready = False
        powered_here = False
        polling = False
        present = False
        target = None
        last_found = 0.0
        try:
            try:
                self.request(self.family, DEV_UP, device)
                powered_here = True
            except OSError as exc:
                if exc.errno != errno.EALREADY:
                    raise
            while not self.stopped.is_set():
                # Finish releasing any activated target before restarting discovery.
                if reader is not None and reader.restart.is_set():
                    reader.restart.clear()
                    self.events.clear()
                    present = ready = False
                    target = None
                try:
                    self.request(self.family, START_POLL, poll)
                except _Stopped:
                    polling = None  # Closing this netlink socket cancels an uncertain start.
                    raise
                polling = True
                if reader is not None and not ready:
                    emit("ready", {})
                    ready = True
                while not self.stopped.is_set():
                    event = self.wait_event(index, wire_name, target, timeout=0.1)
                    if (event != TARGETS_FOUND and reader is not None
                            and reader.restart.is_set()):
                        try:
                            self.request(self.family, STOP_POLL, device)
                        except OSError as exc:
                            # A detection can end the poll before STOP_POLL arrives.
                            if exc.errno != errno.EALREADY:
                                raise
                        polling = False
                        break
                    if event != TARGETS_FOUND:
                        if present and (event == TARGET_LOST or
                                        time.monotonic() - last_found >= PRESENCE_QUIET_SECONDS):
                            emit("lost", {"device_name": name, "device_index": index})
                            present = False
                        continue
                    polling = False  # TARGETS_FOUND ends the kernel poll.
                    request_id = reader.pending if reader else None
                    card = {} if request_id is not None else None
                    selection = self.request(self.family, GET_TARGET, device, GET_TARGET,
                                             target_protocols=protocols, card=card)
                    if selection is None:  # A tag left between TARGETS_FOUND and GET_TARGET.
                        if present:
                            emit("lost", {"device_name": name, "device_index": index})
                            present = False
                        break
                    now = time.monotonic()
                    expired = present and now - last_found >= PRESENCE_QUIET_SECONDS
                    target, protocol = selection
                    if self.stopped.is_set():
                        return
                    try:
                        with closing(socket.socket(AF_NFC, socket.SOCK_SEQPACKET,
                                                   NFC_SOCKPROTO_RAW)) as raw:
                            _connect_target(raw, index, target, protocol)
                            if card is not None and reader.pending == request_id:
                                result = _read_card(raw, protocol, card, self.stopped)
                                reader.complete(request_id, result)
                                del result, card
                    except OSError as exc:
                        gone_errors = {errno.ENODEV, errno.ENXIO, errno.ENOTCONN,
                                       getattr(errno, "EHOSTDOWN", -1)}
                        if exc.errno not in gone_errors:
                            raise
                        if present:
                            emit("lost", {"device_name": name, "device_index": index})
                            present = False
                        break
                    if expired:
                        emit("lost", {"device_name": name, "device_index": index})
                    if not present or expired:
                        emit("found", {"device_name": name, "device_index": index})
                    present = True
                    last_found = time.monotonic()
                    # Releasing the raw socket deactivates this target. Restart
                    # polling; NCI drivers may not send TARGET_LOST on tag removal.
                    break
        finally:
            if polling is True:
                try:
                    self.request(self.family, STOP_POLL, device, allow_stopped=True)
                except OSError:
                    polling = None
                else:
                    polling = False
            if powered_here and polling is False:
                try:
                    self.request(self.family, DEV_DOWN, device, allow_stopped=True)
                except OSError:
                    pass

    def wait_event(self, index, wire_name, target, timeout):
        deadline = time.monotonic() + timeout
        while not self.stopped.is_set() and time.monotonic() < deadline:
            if not self.events:
                self.receive()
                continue
            cmd, source, lost_target = self.events.popleft()
            if cmd == TARGETS_FOUND and source == index:
                return cmd
            if cmd == TARGET_LOST and source in (index, wire_name) and lost_target == target:
                return cmd
        return None


class NfcTagMonitor:
    """Listen for presence and balance NFC power-up only when needed."""

    def __init__(self, on_event, on_error=None, device_name="nfc0"):
        self.reader = None
        self._emit = on_event
        self._error = on_error
        self._name = device_name
        self._lock = threading.Lock()
        self._thread = None
        self._stopped = threading.Event()

    @property
    def running(self):
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def start(self):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stopped.clear()
            self._thread = threading.Thread(target=self._run, name="NFC monitor", daemon=True)
            self._thread.start()

    def stop(self):
        with self._lock:
            self._stopped.set()
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join()

    def _run(self):
        try:
            if not hasattr(socket, "AF_NETLINK"):
                raise RuntimeError("Linux netlink is unavailable")
            if not re.fullmatch(r"nfc(0|[1-9][0-9]{0,9})", self._name):
                raise ValueError("Invalid NFC device name")
            index = int(self._name[3:])
            if index > 0xffffffff:
                raise ValueError("Invalid NFC device index")
            with closing(socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, NETLINK_GENERIC)) as sock:
                sock.bind((0, 0))
                sock.settimeout(0.1)
                _Netlink(sock, self._stopped).monitor(self._name, index, self._emit, self.reader)
        except _Stopped:
            return
        except Exception as exc:
            if self._error is not None:
                self._error(f"NFC monitor: {exc}")


# Presence messages never contain card fields.
_LINES = {event: json.dumps({"event": event}) + "\n"
          for event in ("found", "lost", "error", "ready")}
_EVENTS = {line.encode("ascii"): event for event, line in _LINES.items()}


class _Reader:
    """One outstanding scan. A newer command invalidates any in-flight read."""
    def __init__(self):
        self.pending = None
        self.restart = threading.Event()
        self.lock = threading.Lock()

    def complete(self, request_id, result):
        with self.lock:
            if self.pending != request_id:
                return
            self.pending = None
        print(str(request_id) + " " + json.dumps(result), flush=True)


def run_helper():
    """Only monitor nfc0. EOF stops the helper. No caller-supplied card commands."""
    def send(event, _info=None):
        print(_LINES[event], end="", flush=True)

    if select.select([sys.stdin], [], [], 0)[0]:
        return  # The app stopped while the authorization dialog was open.
    monitor = NfcTagMonitor(send, lambda _message: send("error"))
    monitor.reader = _Reader()
    sequence = 0
    try:
        monitor.start()
        while monitor.running:
            if select.select([sys.stdin], [], [], 0.1)[0]:
                command = os.read(sys.stdin.fileno(), 1)
                if command == b"F":
                    monitor.reader.restart.set()
                    continue
                if command not in (b"R", b"C"):
                    break
                sequence += 1
                with monitor.reader.lock:
                    monitor.reader.pending = sequence if command == b"R" else None
    finally:
        monitor.stop()


_SOURCE = Path(__file__).resolve()
_HELPER = Path("/usr/local/libexec/laptop-nfc-switch/nfc_monitor.py")
_PKEXEC = ["/usr/bin/pkexec", "--disable-internal-agent"]


def _helper_matches(digest):
    # Check from / down so an unprivileged user cannot replace a checked
    # component. Only missing paths and stale, safe files are installable.
    for path in (*reversed(_HELPER.parents), _HELPER):
        try:
            info = path.lstat()
        except FileNotFoundError:
            return False
        expected = stat.S_ISREG if path == _HELPER else stat.S_ISDIR
        if info.st_uid != 0 or info.st_mode & 0o022 or not expected(info.st_mode):
            raise PermissionError("Unsafe NFC helper path")
    return hashlib.sha256(_HELPER.read_bytes()).hexdigest() == digest


def _install_helper(source):
    # Never let a privileged installer reopen a mutable checkout path.
    import fcntl

    if not hasattr(os, "memfd_create") or not hasattr(os, "MFD_ALLOW_SEALING"):
        raise OSError("Sealed installation source unavailable")
    with os.fdopen(os.memfd_create("nfc_monitor.py", os.MFD_ALLOW_SEALING), "w+b") as snapshot:
        snapshot.write(source)
        snapshot.seek(0)
        # linux/fcntl.h values for Python builds missing the seal constants.
        add_seals = getattr(fcntl, "F_ADD_SEALS", 1024 + 9)
        # F_SEAL_WRITE | F_SEAL_GROW | F_SEAL_SHRINK | F_SEAL_SEAL
        fcntl.fcntl(snapshot, add_seals, 0x0f)
        command = [*_PKEXEC, "/usr/bin/install", "-D", "-T", "-o", "0", "-g", "0",
                   "-m", "0644", "--", "/proc/self/fd/0", str(_HELPER)]
        process = subprocess.Popen(command, stdin=snapshot, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
    return process.wait()


class PkexecTagMonitor:
    """Authorize installation when needed, then launch the verified monitor."""

    def __init__(self, on_event, on_error, device_name="nfc0"):
        if device_name != "nfc0":
            raise ValueError("The polling helper only supports nfc0.")
        self._emit = on_event
        self._error = on_error
        self._stopped = threading.Event()
        self._thread = None
        self._sequence = 0
        self._process = None
        self._lock = threading.Lock()

    def start(self):
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="NFC helper", daemon=True)
        self._thread.start()

    def stop(self):
        with self._lock:
            self._stopped.set()
            if self._process is not None:
                self._process.stdin.close()
        if self._thread is not None and self._thread is not threading.current_thread():
            # Polkit may still be awaiting a decision. Leave the worker to reap it.
            self._thread.join(timeout=0.5)

    def _run(self):
        try:
            message = self._authorize()
        except (OSError, UnicodeError):
            message = "Cannot verify or launch NFC helper. Check file permissions and pkexec."
        if message and not self._stopped.is_set():
            self._error(message)

    def restart_poll(self):
        return self._control(b"F")

    def scan(self, active):
        return self._control(b"R" if active else b"C")

    def _control(self, command):
        with self._lock:
            if self._stopped.is_set() or self._process is None:
                return None
            try:
                os.write(self._process.stdin.fileno(), command)
            except (ValueError, OSError):
                return None
            if command == b"F":
                return True
            self._sequence += 1
            return self._sequence

    def _authorize(self):
        source = _SOURCE.read_bytes()
        digest = hashlib.sha256(source).hexdigest()
        if digest != _SOURCE.with_suffix(".sha256").read_text(encoding="ascii").strip():
            return "NFC helper differs from the reviewed version. Check your installation."
        if not _helper_matches(digest):
            if self._stopped.is_set():
                return
            status = _install_helper(source)
            if self._stopped.is_set():
                return
            if status:
                return {
                    126: "NFC helper installation cancelled. Click Refresh to retry.",
                    127: "NFC helper authorization failed. Check your graphical polkit agent.",
                }.get(status, "NFC helper installation failed. Click Refresh to retry.")
            if _SOURCE.read_bytes() != source or not _helper_matches(digest):
                return "Installed NFC helper failed verification. Monitoring disabled."

        command = [*_PKEXEC, "/usr/bin/python3", "-I", "-S", str(_HELPER), "--monitor"]
        with self._lock:
            if self._stopped.is_set():
                return
            self._process = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL)
        self._read()

    def _read(self):
        process = self._process
        message = None
        try:
            while not self._stopped.is_set():
                line = process.stdout.readline(4096)
                if not line or self._stopped.is_set():
                    break
                event = _EVENTS.get(line)
                if line[:1].isdigit() and line.endswith(b"\n"):
                    token, _, body = line.partition(b" ")
                    self._emit("card", (int(token), _parse_card(body)))
                    del body, line
                    continue
                if event not in ("found", "lost", "ready"):
                    message = "NFC tag monitoring failed. Check the reader and click Refresh."
                    break
                self._emit(event, {})
        except (OSError, ValueError, RecursionError):
            message = "Lost connection to the NFC monitor."
        finally:
            process.stdin.close()
            process.stdout.close()
            status = process.wait()
        if not self._stopped.is_set():
            if message is None:
                message = {
                    126: "NFC monitor authorization cancelled. Click Refresh to retry.",
                    127: "NFC monitor authorization failed. Check your graphical polkit agent.",
                }.get(status, "NFC monitor stopped unexpectedly. Click Refresh to retry.")
            self._error(message)


if __name__ == "__main__":
    if sys.argv[1:] != ["--monitor"]:
        sys.exit(2)
    run_helper()
