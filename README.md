<img src="assets/nfc-signal.png" alt="Laptop NFC Switch" width="96" height="96">

# Laptop NFC Switch

Turn a laptop’s NFC radio on or off, hear a chime when a tag is detected, and inspect public card data. The app runs locally in a Tkinter window. Closing it stops monitoring and leaves the radio switch at your chosen setting.

| Feature | Linux | Windows 11 |
| --- | --- | --- |
| Check and switch the NFC radio | `rfkill` device named `nfc0` | PowerShell and `pnputil.exe` |
| Tag detection and chime | Linux NFC kernel events | Unavailable |
| Read public card data | Compatible built-in NFC readers | Unavailable |

Tag detection and sound were confirmed on an HP EliteBook 840 G8 with an NXP1002:00 controller and the `nxp_nci_i2c` driver. Card content and Windows device operations have been tested with simulated responses. The app does not support generic USB PC/SC readers.

## Run the app

### Linux

Use a graphical session with Python 3.11 or newer, Tkinter, `rfkill`, and `pkexec` with a desktop polkit agent. The chime needs one of `paplay`, `pw-play`, or `aplay`. No pip packages are required.

From the project directory, run as your normal user.

```sh
python3 app.py
```

The included [desktop launcher](laptop-nfc-switch.desktop) points at the original laptop’s checkout. If you move the project, update its `Exec`, `TryExec` and `Icon` paths before using it. Keep both executable fields pointed at the [laptop-nfc-switch entry point](laptop-nfc-switch). A generic Python executable can cause process monitors to group unrelated Python programs under Laptop NFC Switch.

### Windows 11

Install Python with Tcl/Tk support. From the project directory, run the following in PowerShell.

```powershell
py app.py
```

If Windows denies a device change, use an administrator session. The app looks for one present Proximity device whose name identifies it as NFC.

## Use the controls

- **Overview** shows the selected hardware, radio state, last check and monitor status. Use the switch at the top to change the radio state. The app checks the same device again after the change.
- **Refresh** or **F5** checks the radio again. On Linux it also restarts an idle monitor’s polling and re-arms the chime. An active card scan continues uninterrupted.
- **Card reader** reads one card on demand. Turn NFC on, wait for **Listening**, click **Read card** and hold one card steady against the reader. A card already in range can be read. The request expires after 20 seconds.
- **Cancel** stops a pending scan. **Clear**, leaving the reader tab, switching NFC off or closing the app discards the displayed results.
- **Help** explains hardware blocks and permissions for the current platform.

### What a scan can show

The reader shows the detected protocol, available identifiers, discovery fields, and accessible content in hexadecimal. It decodes common NDEF text and URI records without opening links. A card identifier may change between taps.

| Card | Read behavior |
| --- | --- |
| Compatible Type 2 tag | Checks the capability container and reads up to 1,008 bytes of user memory |
| Type 4 card | Selects the standard NDEF application and reads up to 1,024 bytes of its message |
| Other supported protocols | Shows discovery details supplied by the kernel |
| Protected or interrupted read | Shows available details and indicates restricted, unavailable or partial results |

The app does not write to cards, attempt authentication, decrypt protected data, upload results or keep a scan history. Ordinary presence alerts omit identifiers and card content.

## How it works

1. **Discover the radio.** A worker runs the platform’s device query at startup, on refresh and around a toggle. Ambiguous results stop the operation. Hardware queries do not run continuously.
2. **Start monitoring.** With Linux NFC enabled, the GUI launches a small helper through polkit. The helper powers up the controller if necessary and asks the kernel to begin discovery.
3. **Wait for events.** The helper waits for either a kernel notice or a control command from the GUI. It activates a detected target and reads content only for a pending scan. It releases the target before starting discovery again.
4. **Update the window.** The GUI receives events through a worker queue. On Linux a local socket wakes Tk when a message arrives. A new detection plays the chime once. The notification clears within three seconds. **Listening** describes the monitor state, not physical card presence.
5. **Re-arm and stop.** A matching removal event or two seconds without detection re-arms the chime. While a card remains in range, repeat discovery pauses for 250 ms between activations. A scan or stop command interrupts the pause. On shutdown the helper stops polling and powers the controller down only if it powered it up.

### Permissions and trust

The radio switch and tag monitor use different Linux permissions. Changing the switch requires access to `/dev/rfkill`. The monitor may require `CAP_NET_ADMIN`. Keep the GUI unprivileged.

Each helper launch makes one `pkexec` request. Enter your password only in the system polkit dialog. The app never receives or stores it. Switching NFC off and on starts a new session and may prompt again. Cancelling skips monitoring. Use **Refresh** to retry.

The launcher checks [nfc_monitor.py](nfc_monitor.py) against [nfc_monitor.sha256](nfc_monitor.sha256) and seals the verified bytes in memory before requesting authorization. The command is `/usr/bin/python3 -I -S /proc/self/fd/2 --monitor`. Descriptor 2 holds the sealed script. Standard input carries controls and standard output carries events. This requires Linux memfd sealing and procfs. No persistent helper installation or sudo rule is needed.

**Only authorize a checkout you trust.** The checksum detects changes to the helper alone. Someone who can replace the launcher or checksum can change what runs. Closing the GUI closes the control pipe. If a password prompt remains open, dismiss it.

## Resource use

The Linux helper blocks while waiting for a card. The GUI builds the reader controls on first use and starts an audio player only for a chime. Timers handle specific actions such as scan expiry and switch animation. Windows checks its worker queue only while a device operation is in progress.

Run the idle benchmark from a Linux graphical session.

```sh
python3 tools/benchmark_idle.py --seconds 60
```

It runs a hidden Tk window and a separate helper with simulated hardware. It reads CPU time and proportional memory (PSS) from `/proc`. PSS divides shared pages among processes. The benchmark excludes startup, actual radio power, physical card traffic, desktop rendering and authorization. It never requests privileges or changes radio settings.

A 60-second simulated idle run on the development laptop produced these combined GUI and helper measurements. CPU percentages use one logical core as the denominator. Memory varies with shared libraries and other running applications.

| Metric | Before (`a69c78b`) | After |
| --- | ---: | ---: |
| CPU time | 485.2 ms | 5.6 ms |
| Average CPU | 0.809% | 0.0093% |
| Proportional memory | 32.94 MiB | 25.06 MiB |

## Project map

| File | Responsibility |
| --- | --- |
| [app.py](app.py) | Window, tabs, worker notifications, scan lifecycle and sound |
| [widgets.py](widgets.py) | Colors, icons, status banners and animated switch |
| [nfc_backend.py](nfc_backend.py) | Linux and Windows discovery, switching and verification |
| [nfc_launcher.py](nfc_launcher.py) | Helper verification, one authorization request and process lifetime |
| [nfc_monitor.py](nfc_monitor.py) | Standalone Linux helper, netlink events, read commands and message validation |
| [card_view.py](card_view.py) | NDEF decoding and display formatting |
| [assets/](assets/) | Application icons and local WAV chime |
| [tools/benchmark_idle.py](tools/benchmark_idle.py) | Repeatable idle CPU and memory measurement |
| `test_*.py` | Device, protocol, authorization, card and GUI regression tests |

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| No Linux device | Run `rfkill list nfc` and check for `/sys/class/nfc/nfc0`. The kernel must expose the reader through its NFC stack. |
| Switch is blocked | Check airplane mode, the hardware switch and firmware settings. For permission errors, check your distribution’s access policy for `/dev/rfkill`. |
| Monitor unavailable | Check `pkexec`, the desktop polkit agent and the helper checksum. Close other NFC applications, then press **F5**. |
| No second chime | Lift the card for two seconds or press **F5**. Check that a supported audio player is installed. |
| Card detected but no message | Keep one card steady and retry. It may have no public NDEF content or require a different reader. |

## Development

Run the tests and syntax check from the project directory. The tests use simulated devices and commands. The Tk test skips when a display is unavailable.

```sh
python3 -B -m unittest discover -v
python3 -m compileall -q -l . tools
```

After intentionally changing the standalone helper, review its diff before regenerating the checksum. Commit both files together.

```sh
git diff -- nfc_monitor.py
sha256sum nfc_monitor.py | cut -d ' ' -f1 > nfc_monitor.sha256
```
