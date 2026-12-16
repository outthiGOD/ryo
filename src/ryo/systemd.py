"""systemd --user unit management and local TCP port probing."""
from __future__ import annotations

import socket
import time

from ryo.config import err, run_cmd


def is_active(unit: str) -> bool:
    res = run_cmd(["systemctl", "--user", "is-active", unit])
    return res.returncode == 0 and res.stdout.strip() == "active"


def start(unit: str) -> None:
    res = run_cmd(["systemctl", "--user", "start", unit])
    if res.returncode != 0:
        err(f"Не удалось запустить {unit}: {res.stderr.strip()}")
        raise SystemExit(1)


def stop(unit: str) -> None:
    run_cmd(["systemctl", "--user", "stop", unit])


def restart(unit: str) -> None:
    res = run_cmd(["systemctl", "--user", "restart", unit])
    if res.returncode != 0:
        err(f"Не удалось перезапустить {unit}: {res.stderr.strip()}")
        raise SystemExit(1)


def port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_for_port(host: str, port: int, timeout_s: float = 30.0) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if port_open(host, port):
            return True
        time.sleep(0.3)
    return False
