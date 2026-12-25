"""Private, wheel-only runtime for the optional time MCP. No service is started here."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
from contextlib import contextmanager

LOCK = Path(__file__).resolve().with_name("mcp-time.lock")
OWNER = "ryo-freehand-only:mcp-time:v1"
APP = "mcp-server-time"


@contextmanager
def _area(create):
    home = Path.home().resolve(strict=True)
    base = home / ".local/share/ryo-freehand-only"
    target = base / "mcp-time"
    for path in (home / ".local", home / ".local/share", base, target, target / "venv"):
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise ValueError(f"Refusing an unexpected time MCP directory: {path}")
    if not create and not target.exists():
        yield None
        return
    marker = base / ".ryo-freehand-runtime-v1.json"
    if marker.is_symlink() or not marker.is_file() or json.loads(marker.read_text()).get("owner") != "ryo-freehand-only-v1":
        raise ValueError("Install the FreeHand-only runtime with ./install.sh first.")
    fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        owned = target / ".owner"
        if target.exists():
            if owned.is_symlink() or not owned.is_file() or owned.read_text() != OWNER:
                raise ValueError(f"Not a managed time MCP installation: {target}")
        elif create:
            target.mkdir(mode=0o700)
            owned.write_text(OWNER)
        for name in (".ready", "venv"):
            if (target / name).is_symlink():
                raise ValueError(f"Refusing symlink: {target / name}")
        yield target
    finally:
        os.close(fd)


def install_time():
    """Return absolute stdio executable; do not launch or write FreeHand config."""
    py = sys.executable if sys.version_info[:2] == (3, 12) else shutil.which("python3.12")
    if not py or platform.system() != "Linux" or platform.machine() not in ("x86_64", "aarch64"):
        raise ValueError("Time MCP requires CPython 3.12 with venv on Linux x86_64/aarch64.")
    if LOCK.is_symlink() or not LOCK.is_file():
        raise ValueError("Missing or invalid mcp-time.lock.")
    lock_hash = hashlib.sha256(LOCK.read_bytes()).hexdigest()
    with _area(True) as target:
        env = target / "venv"
        executable = env / "bin" / APP
        ready = target / ".ready"
        if ready.exists() and ready.read_text() != lock_hash:
            raise ValueError("Time MCP runtime lock has changed. Disable the previous runtime first.")
        if not ready.exists():
            subprocess.run([py, "-I", "-m", "venv", str(env)], check=True)
            subprocess.run([str(env / "bin/python"), "-I", "-m", "pip", "--isolated",
                            "--disable-pip-version-check", "install", "--no-input", "--no-cache-dir",
                            "--require-hashes", "--only-binary=:all:", "--index-url", "https://pypi.org/simple",
                            "-r", str(LOCK)], check=True)
        if executable.is_symlink() or not executable.is_file() or not os.access(executable, os.X_OK):
            raise ValueError("The time MCP executable was not installed.")
        if not ready.exists():
            ready.write_text(lock_hash)
        return str(executable)


def uninstall_time():
    """Remove only the marked dedicated environment; never delete a foreign directory."""
    with _area(False) as target:
        if target is None:
            return
        env = target / "venv"
        unknown = set(p.name for p in target.iterdir()) - {".owner", ".ready", "venv"}
        if unknown:
            raise ValueError("Time MCP directory contains additional files; leaving it untouched.")
        if env.is_dir():
            shutil.rmtree(env)
        (target / ".ready").unlink(missing_ok=True)
        (target / ".owner").unlink()
        target.rmdir()
