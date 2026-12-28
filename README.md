# Laptop NFC Switch

A small Tkinter desktop app with a Windows 11 Settings-style switch for NFC. It supports Linux through `rfkill` and Windows through PowerShell device discovery plus `pnputil.exe`. The app only targets an identified NFC device; it will not toggle an ambiguous or unrelated device.

## Run

### Linux

Install Python 3, Tkinter, and `rfkill` using your distribution's package manager, then run:

```bash
python3 app.py
```

On this laptop, you can also double-click the **Laptop NFC Switch** icon on the desktop, or search for **Laptop NFC Switch** in the Applications menu.

Reading status normally does not need elevation. Changing the radio state requires permission to run `rfkill block`/`rfkill unblock` for the NFC device. If the app reports permission denied, grant your account narrowly scoped access to `/dev/rfkill` according to your distribution's policy.

#### Linux tag monitor authorization

Run the desktop app as your normal user. Monitoring `nfc0` can require `CAP_NET_ADMIN`. With NFC on, the app uses `pkexec` and your desktop’s graphical polkit agent. Expect up to two prompts on first use or after a helper update.

1. **Install or update.** The app checks the local `nfc_monitor.py` against `nfc_monitor.sha256`. If the installed copy is missing or outdated, it requests authorization for `/usr/bin/install` to copy a sealed snapshot from `/proc/self/fd/0` to `/usr/local/libexec/laptop-nfc-switch/nfc_monitor.py` as root:root with mode `0644`. This requires Linux memfd sealing and procfs. Editing the checkout during the prompt cannot change the snapshot.
2. **Start monitoring.** Before each launch, the app verifies that the installed file is regular, that it and its parent directories are root-owned, free of symlinks and protected from group and other writes, and that its SHA-256 matches the local source. Unsafe paths or failed checks stop the launch. A matching installation skips the install prompt. The app requests authorization for `/usr/bin/python3 -I -S /usr/local/libexec/laptop-nfc-switch/nfc_monitor.py --monitor`. The helper powers up `nfc0` before polling, then powers it down on stop only if it powered it up. It accepts only `--monitor`. The GUI can request or cancel one scan over the control pipe. The helper accepts no user-specified card commands.

**Only approve expected prompts from a checkout you trust.** The local checksum detects changes to the helper alone. Anyone who can modify the checkout can also replace the checksum or the launcher. Review helper changes before updating the checksum. The app never asks root Python to run a project path and needs no permanent sudo rule or Python capabilities.

Cancel either prompt to skip monitoring. Click **Refresh** to retry. Closing the app or turning NFC off prevents a pending installation from starting a monitor. A graphical prompt may remain open, so dismiss it to avoid authorizing a pending action. An already authorized installation can finish.

### Windows 11

Install Python 3 with Tkinter and run:

```powershell
py app.py
```

Windows may require **Run as administrator** to enable or disable the NFC device. The PnP device must be present and identified as an NFC/Proximity device. Tag-presence alerts currently use Linux's NFC kernel events; on Windows the radio switch works, but tag alerts report unavailable.

## Tag alerts

With NFC on, the Linux monitor polls `nfc0` and chimes once per continuous detection. A matching removal event or two seconds without a detection re-arms the chime. **Tag found** clears after at most three seconds. **Listening** describes polling and does not indicate whether a card is physically present. Click **Refresh** to restart polling and re-arm the chime without another authorization prompt. An active card scan is left uninterrupted.

Normal monitoring sends presence alerts without card identifiers or content. Closing the app or switching NFC off stops monitoring.

## Card reader (Linux)

Turn on NFC, approve the helper prompts and open **Card reader**. Click **Read card** and hold one card steady against the reader. A card already in range can also be scanned. Each request reads once and times out after 20 seconds. **Clear**, leaving the tab, or stopping the monitor clears the results and cancels pending scans.

The view shows the detected protocol and available public identifiers and discovery fields. Identifiers may change between taps. For compatible Type 2 tags, the reader checks the capability container and reads up to 1,008 bytes of user memory. For Type 4 cards it selects the standard NDEF application and reads up to 1,024 bytes of the NDEF message. It displays hexadecimal bytes and decodes common NDEF text and URI records. Links never open automatically.

Protected content requires authorization. The reader does not authenticate, decrypt content, write to cards or save a scan history. Unsupported cards and cards without public NDEF data can still show discovery details. Card content reading has been tested with simulated responses only.

## Hardware tested and requirements

### Confirmed device

Tag presence and the chime were confirmed by the user on an **HP EliteBook 840 G8** running Linux. The system exposes its reader as **NXP1002:00**, using the `nxp_nci_i2c` driver, as `/sys/class/nfc/nfc0` and an `rfkill` device named `nfc0`. The Linux monitor powers the NFC controller before polling and powers it down on stop only if the monitor powered it up.

### Other Linux laptops

NFC toggle support alone does not guarantee tag monitoring. A compatible laptop needs all of the following:

- A built-in NFC controller supported by the Linux kernel NFC/NCI stack and a working device such as `/sys/class/nfc/nfc0`.
- An `rfkill` NFC entry named `nfc0` for this app's current device selection. Other device names are not automatically selected.
- Kernel NFC generic-netlink events and permission to poll, authorized through the desktop's graphical polkit agent (`pkexec`); do not run the whole GUI as root.
- A Linux audio player (`paplay`, `pw-play`, or `aplay`) for the bundled WAV chime.

Drivers and firmware vary by laptop and distribution. If the kernel does not expose an NFC device or event monitoring is denied, the toggle or tag alerts may remain unavailable; check the app's status message. Other laptop models have not been verified.

### Windows 11

The NFC radio switch can target an identified Windows NFC/Proximity PnP device, but tag-presence monitoring and chimes are currently Linux-only. Windows hardware behavior has not been validated on this laptop in this project.

## Tests

The backend and tag-monitor tests mock device discovery, netlink messages, and commands; they do not change radio state or start real polling:

```bash
python3 -B -m unittest discover -v
```

Python syntax check:

```bash
python3 -B -m py_compile *.py
```

Windows device operations have mock-based tests, but still need validation on a Windows 11 machine with NFC hardware.
