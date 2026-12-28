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
2. **Start monitoring.** Before each launch, the app verifies that the installed file is regular, that it and its parent directories are root-owned, free of symlinks and protected from group and other writes, and that its SHA-256 matches the local source. Unsafe paths or failed checks stop the launch. A matching installation skips the install prompt. The app requests authorization for `/usr/bin/python3 -I -S /usr/local/libexec/laptop-nfc-switch/nfc_monitor.py --monitor`. The helper accepts only `--monitor` and sends only `found`, `lost`, or `error` JSON events.

**Only approve expected prompts from a checkout you trust.** The local checksum detects changes to the helper alone. Anyone who can modify the checkout can also replace the checksum or the launcher. Review helper changes before updating the checksum. The app never asks root Python to run a project path and needs no permanent sudo rule or Python capabilities.

Cancel either prompt to skip monitoring. Click **Refresh** to retry. Closing the app or turning NFC off prevents a pending installation from starting a monitor. A graphical prompt may remain open, so dismiss it to avoid authorizing a pending action. An already authorized installation can finish.

### Windows 11

Install Python 3 with Tkinter and run:

```powershell
py app.py
```

Windows may require **Run as administrator** to enable or disable the NFC device. The PnP device must be present and identified as an NFC/Proximity device. Tag-presence alerts currently use Linux's NFC kernel events; on Windows the radio switch works, but tag alerts report unavailable.

## Tag alerts

While the app is open and NFC is on, Linux starts a presence-only monitor for `nfc0`. It plays the bundled chime when the kernel reports a tag found and shows a tag-lost status when it leaves range. The app does not read, store, or display tag contents or identifiers. Closing the app or switching NFC off stops monitoring. A compatible tag and the Linux NFC event interface are needed to verify the physical alert; mock tests do not simulate actual hardware.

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
