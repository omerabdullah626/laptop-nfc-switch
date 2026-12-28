"""Measure idle Linux CPU time and memory without polkit, NFC or radio changes."""

from pathlib import Path
import select
import socket
import struct
import sys
import time


ROOT = Path(__file__).resolve().parents[1]


def idle_gui():
    import app

    class IdleMonitor:
        def __init__(self, on_event, **kwargs):
            self.emit = on_event

        def start(self):
            self.emit("ready")

        def stop(self):
            pass

    app.get_status = lambda: dict(available=True, enabled=True, platform="Linux",
                                  message="NFC is enabled.")
    app.PkexecTagMonitor = IdleMonitor
    window = app.NfcSettingsApp()
    window.withdraw()
    window.after(500, lambda: print("ready", flush=True))
    window.mainloop()


def idle_helper():
    import nfc_monitor as monitor

    # Use an idle datagram socket for real OS waits. Stub all NFC setup.
    local, peer = socket.socketpair(type=socket.SOCK_DGRAM)

    class IdleSocket:
        def __getattr__(self, key):
            return getattr(local, key)

        def bind(self, address):
            pass

        def setsockopt(self, *args):
            pass

    def request(self, family, command, attrs, *args, **kwargs):
        if command == monitor.GET_DEVICE:
            return (monitor._attr(monitor.DEVICE_INDEX, bytes(4))
                    + monitor._attr(monitor.DEVICE_NAME, b"nfc0\0")
                    + monitor._attr(monitor.PROTOCOLS, struct.pack("=I", 4)))

    with local, peer:
        monitor.socket.socket = lambda *args: IdleSocket()
        monitor._Netlink.discover = lambda self: 1
        monitor._Netlink.request = request
        monitor.run_helper()


def sample(process):
    base = Path("/proc") / str(process.pid)
    cpu_ns = sum(int(path.read_text().split()[0])
                 for path in base.glob("task/*/schedstat"))
    memory = (base / "smaps_rollup").read_text().splitlines()
    pss_kib = next(int(line.split()[1]) for line in memory if line.startswith("Pss:"))
    return cpu_ns, pss_kib


def benchmark(seconds):
    import subprocess

    workers = {}
    try:
        for name in ("gui", "helper"):
            workers[name] = subprocess.Popen(
                [sys.executable, "-I", "-S", __file__, "--worker", name],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        for name, process in workers.items():
            if (not select.select([process.stdout], [], [], 10)[0]
                    or b"ready" not in process.stdout.readline()):
                raise RuntimeError(f"{name} failed to start")
        time.sleep(1)
        start = {name: sample(process)[0] for name, process in workers.items()}
        time.sleep(seconds)
        for name, process in workers.items():
            cpu_ns, pss = sample(process)
            ms = (cpu_ns - start[name]) / 1_000_000
            print(f"{name:6}  {ms:9.3f} ms CPU  {ms / (seconds * 10):.6f}% of one core"
                  f"  {pss / 1024:.2f} MiB PSS")
    finally:
        for process in workers.values():
            process.terminate()
            process.wait()
            process.stdin.close()
            process.stdout.close()


if __name__ == "__main__":
    if sys.argv[1:] in (["--worker", "gui"], ["--worker", "helper"]):
        sys.path.insert(0, str(ROOT))
        (idle_gui if sys.argv[2] == "gui" else idle_helper)()
    else:
        import argparse

        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--seconds", type=int, default=60)
        args = parser.parse_args()
        if sys.platform != "linux" or args.seconds < 1:
            parser.error("Use Linux and a positive sample duration.")
        benchmark(args.seconds)
