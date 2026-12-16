"""Optional desktop notifications via libnotify (`notify-send`) on Ryoku/Wayland."""
from __future__ import annotations

import os
import shutil
import subprocess


def send(title: str, body: str, *, urgency: str = "normal") -> None:
    """Fire-and-forget desktop notification if `notify-send` and a display session are present."""
    if os.environ.get("RYO_NO_NOTIFY") == "1":
        return
    if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY") or os.environ.get("DBUS_SESSION_BUS_ADDRESS")):
        return
    bin_path = shutil.which("notify-send")
    if not bin_path:
        return
    try:
        subprocess.Popen(
            [bin_path, "-a", "ryo", "-u", urgency, title, body[:300]],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        pass
