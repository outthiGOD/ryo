"""Optional desktop notifications via libnotify (`notify-send`) on Ryoku/Wayland."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path


def send(title: str, body: str, *, urgency: str = "normal") -> None:
    """Fire-and-forget desktop notification; auto-detects user D-Bus socket under systemd."""
    if os.environ.get("RYO_NO_NOTIFY") == "1":
        return
    bin_path = shutil.which("notify-send")
    if not bin_path:
        return

    env = dict(os.environ)
    if not env.get("DBUS_SESSION_BUS_ADDRESS"):
        uid = os.getuid()
        bus = Path(f"/run/user/{uid}/bus")
        if bus.exists():
            env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus}"
    if not (env.get("WAYLAND_DISPLAY") or env.get("DISPLAY") or env.get("DBUS_SESSION_BUS_ADDRESS")):
        return

    try:
        subprocess.Popen(
            [bin_path, "-a", "ryo", "-u", urgency, title, body[:300]],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        pass
