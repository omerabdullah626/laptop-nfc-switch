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

Linux tag polling can additionally require `CAP_NET_ADMIN`. With NFC on, the desktop app uses `pkexec` and your desktop’s graphical polkit agent to request administrator authorization for the `nfc0` monitor. The window runs as your normal user. No terminal, permanent policy change, or Python file capabilities are needed. If you cancel, click **Refresh** to retry. If you close the app during authorization, the dialog may remain open. Dismiss it to cancel.

Only approve a prompt you expect from a trusted copy of the app. The helper runs `/usr/bin/python3 -I -S` on the local `nfc_monitor.py` as root. Python isolation does not protect against changes to that file or its containing directory. The helper sends only `found`, `lost`, or `error` JSON events to the app.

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
