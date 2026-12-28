"""NFC hardware control with explicit device selection and state verification."""

import json
import os
import platform
import re
import subprocess
from dataclasses import dataclass


@dataclass(frozen=True)
class _Device:
    identifier: str
    software_enabled: bool
    hard_blocked: bool = False

    @property
    def enabled(self):
        return self.software_enabled and not self.hard_blocked


def _run(args):
    try:
        result = subprocess.run(
            args, shell=False, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=20,
            env={**os.environ, "LC_ALL": "C"},
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"{args[0]} is not installed or could not be found.") from exc
    except PermissionError as exc:
        raise RuntimeError(f"Permission denied running {args[0]}.") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{args[0]} timed out. Check NFC status again.") from exc
    except OSError as exc:
        raise RuntimeError(f"Cannot run {args[0]}: {exc}") from exc

    if result.returncode:
        detail = (result.stderr.strip() or result.stdout.strip())[:500]
        if result.returncode == 5 or re.search(
            r"permission denied|access (?:is )?denied|not permitted|elevation|administrator|0x80070005",
            detail, re.I,
        ):
            hint = ("Check write access to /dev/rfkill." if args[0] == "rfkill"
                    else "Administrator privileges may be required.")
            raise RuntimeError(f"Permission denied by {args[0]}. {hint}")
        raise RuntimeError(f"{args[0]} failed (exit {result.returncode}): {detail}")
    return result.stdout


def _single(devices):
    if not devices:
        raise RuntimeError("No supported NFC device found.")
    if len(devices) != 1:
        raise RuntimeError("Multiple NFC devices found. Device selection is ambiguous.")
    return devices[0]


def _linux_device():
    output = _run(["rfkill", "--raw", "--noheadings", "--output",
                   "ID,TYPE,SOFT,HARD,DEVICE"])
    devices = []
    seen = set()
    for line in output.splitlines():
        if not line.strip():
            continue
        fields = line.split(maxsplit=4)
        if len(fields) != 5:
            raise RuntimeError("Unexpected rfkill output.")
        identifier, kind, soft, hard, name = fields
        if not re.fullmatch(r"0|[1-9][0-9]{0,9}", identifier) or int(identifier) > 0xffffffff:
            raise RuntimeError("Invalid rfkill device ID.")
        if identifier in seen:
            raise RuntimeError("Duplicate rfkill device ID.")
        seen.add(identifier)
        if kind.lower() != "nfc" or not name.lower().startswith("nfc"):
            continue
        states = {"blocked", "unblocked"}
        if soft not in states or hard not in states:
            raise RuntimeError("Unknown rfkill block state.")
        devices.append((name, _Device(identifier, soft == "unblocked", hard == "blocked")))
    name, device = _single(devices)
    if name != "nfc0":
        raise RuntimeError("No supported nfc0 reader found.")
    return device


_QUERY = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$devices = @(Get-CimInstance -ClassName Win32_PnPEntity -Filter "Present = TRUE AND PNPClass = 'Proximity'" |
    Select-Object PNPClass, Name, PNPDeviceID, ConfigManagerErrorCode)
ConvertTo-Json -InputObject $devices -Compress
"""


def _windows_device():
    output = _run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _QUERY])
    try:
        rows = json.loads(output)
    except ValueError as exc:
        raise RuntimeError("Invalid PowerShell device data.") from exc
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise RuntimeError("Unexpected PowerShell device list.")
    matches = [
        row for row in rows
        if str(row.get("PNPClass")).lower() == "proximity"
        and re.search(r"\b(?:NFC|Near[- ]Field Communication)\b", str(row.get("Name")), re.I)
    ]
    row = _single(matches)
    identifier = row.get("PNPDeviceID")
    if not isinstance(identifier, str) or not re.fullmatch(
        r"[A-Za-z0-9_]+\\[A-Za-z0-9_&.{}+-]+\\[A-Za-z0-9_&.{}+-]+", identifier
    ):
        raise RuntimeError("Unsupported NFC device instance ID.")
    code = row.get("ConfigManagerErrorCode")
    if type(code) is not int or code not in (0, 22):
        raise RuntimeError(f"Unsupported NFC device state (PnP code {code}).")
    return _Device(identifier, code == 0)


def _discover(system):
    if system == "Linux":
        return _linux_device()
    if system == "Windows":
        return _windows_device()
    raise RuntimeError(f"NFC control is unsupported on {system}.")


def _status(system, device):
    if device.hard_blocked:
        message = "NFC is blocked by a hardware switch."
    else:
        message = "NFC is enabled." if device.enabled else "NFC is disabled."
    return dict(available=True, enabled=device.enabled, platform=system, message=message)


def get_status() -> dict:
    system = platform.system()
    try:
        return _status(system, _discover(system))
    except RuntimeError as exc:
        return dict(available=False, enabled=False, platform=system, message=str(exc))


def set_enabled(enabled: bool) -> dict:
    if type(enabled) is not bool:
        raise RuntimeError("enabled must be a boolean.")
    system = platform.system()
    device = _discover(system)
    if enabled and device.hard_blocked:
        raise RuntimeError("Cannot enable NFC while the hardware switch is blocking it.")
    if device.software_enabled == enabled:
        return _status(system, device)

    if system == "Linux":
        _run(["rfkill", "unblock" if enabled else "block", device.identifier])
    else:
        _run(["pnputil.exe", "/enable-device" if enabled else "/disable-device",
              device.identifier])
    updated = _discover(system)
    if (updated.identifier != device.identifier or updated.enabled != enabled
            or updated.software_enabled != enabled):
        raise RuntimeError("Could not verify the requested state on the same NFC device.")
    return _status(system, updated)
