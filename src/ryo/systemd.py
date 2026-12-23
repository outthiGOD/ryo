"""systemd --user unit management and local TCP/HTTP readiness probing."""
from __future__ import annotations

import shutil
import socket
import time
import urllib.error
import urllib.request

from ryo.config import err, run_cmd


def available() -> bool:
    return shutil.which("systemctl") is not None


def is_active(unit: str) -> bool:
    if not available():
        return False
    res = run_cmd(["systemctl", "--user", "is-active", unit])
    return res.returncode == 0 and res.stdout.strip() == "active"


def start(unit: str) -> None:
    if not available():
        err("`systemctl` не найден — systemd --user недоступен.")
        raise SystemExit(1)
    res = run_cmd(["systemctl", "--user", "start", unit])
    if res.returncode != 0:
        err(f"Не удалось запустить {unit}: {res.stderr.strip()}")
        raise SystemExit(1)


def stop(unit: str) -> None:
    if not available():
        raise ValueError("`systemctl` не найден — systemd --user недоступен.")
    result = run_cmd(["systemctl", "--user", "stop", unit])
    if result.returncode:
        raise ValueError(f"Не удалось остановить {unit}: {result.stderr.strip()}")


def restart(unit: str) -> None:
    if not available():
        err("`systemctl` не найден — systemd --user недоступен.")
        raise SystemExit(1)
    res = run_cmd(["systemctl", "--user", "restart", unit])
    if res.returncode != 0:
        err(f"Не удалось перезапустить {unit}: {res.stderr.strip()}")
        raise SystemExit(1)


def linger_enabled(user: str) -> bool | None:
    if not shutil.which("loginctl"):
        return None
    res = run_cmd(["loginctl", "show-user", user, "-p", "Linger", "--value"])
    if res.returncode != 0:
        return None
    val = res.stdout.strip().lower()
    if val == "yes":
        return True
    if val == "no":
        return False
    return None


def port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def http_ready(url: str, timeout: float = 1.0) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except (OSError, urllib.error.URLError):
        return False


def wait_for_port(host: str, port: int, timeout_s: float = 30.0) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if port_open(host, port):
            return True
        time.sleep(0.3)
    return False


def wait_for_http(urls: list[str], host: str, port: int, timeout_s: float = 30.0) -> bool:
    """Wait until one of *urls* responds HTTP 2xx, falling back to port check if server omits /health."""
    deadline = time.time() + timeout_s
    saw_open_port_since: float | None = None
    while time.time() < deadline:
        for url in urls:
            if http_ready(url, timeout=0.8):
                return True
        if port_open(host, port, timeout=0.3):
            if saw_open_port_since is None:
                saw_open_port_since = time.time()
            elif time.time() - saw_open_port_since >= 2.0:
                return True
        time.sleep(0.3)
    return False
