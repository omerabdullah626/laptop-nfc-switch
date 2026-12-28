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
2. **Start monitoring.** Before each launch, the app verifies that the installed file is regular, that it and its parent directories are root-owned, free of symlinks and protected from group and other writes, and that its SHA-256 matches the local source. Unsafe paths or failed checks stop the launch. A matching installation skips the install prompt. The app requests authorization for `/usr/bin/python3 -I -S /usr/local/libexec/laptop-nfc-switch/nfc_monitor.py --monitor`. The helper powers up `nfc0` before polling, then powers it down on stop only if it powered it up. It accepts only `--monitor` and sends only `found`, `lost`, or `error` JSON events.

**Only approve expected prompts from a checkout you trust.** The local checksum detects changes to the helper alone. Anyone who can modify the checkout can also replace the checksum or the launcher. Review helper changes before updating the checksum. The app never asks root Python to run a project path and needs no permanent sudo rule or Python capabilities.

Cancel either prompt to skip monitoring. Click **Refresh** to retry. Closing the app or turning NFC off prevents a pending installation from starting a monitor. A graphical prompt may remain open, so dismiss it to avoid authorizing a pending action. An already authorized installation can finish.

### Windows 11

Install Python 3 with Tkinter and run:

```powershell
py app.py
```

Windows may require **Run as administrator** to enable or disable the NFC device. The PnP device must be present and identified as an NFC/Proximity device. Tag-presence alerts currently use Linux's NFC kernel events; on Windows the radio switch works, but tag alerts report unavailable.

## Tag alerts

While the app is open and NFC is on, Linux monitors `nfc0`, re-arms polling after each detection, and plays the bundled chime once per continuous tag presence—not repeatedly while a tag is held in range. It treats 2 seconds without another detection as tag removal, so the next presentation can chime again. After 3 seconds, the found timestamp clears; if the tag is still in range, the UI says **Waiting for removal** rather than implying it is ready. Once removal is detected, it returns to **Listening**.

The monitor receives NFC discovery metadata from the kernel and uses only the device/target indices and protocol needed to manage presence. It does not send APDUs, read card files or application payload, or save/display a UID. The kernel's raw discovery response may include other target attributes, which the app discards. Closing the app or switching NFC off stops monitoring.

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
python3 -B -m unittest -v test_nfc_backend test_nfc_monitor test_app_notifications
```

Python syntax check:

```bash
python3 -B -m py_compile app.py nfc_backend.py nfc_monitor.py test_nfc_backend.py test_nfc_monitor.py test_app_notifications.py
```

Windows device operations have mock-based tests, but still need validation on a Windows 11 machine with NFC hardware.
