"""Install a separate, hash-locked document-conversion runtime on explicit MCP enable."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
LOCK = ROOT / "markitdown-runtime.lock"
OWNER = "ryo-freehand-only:markitdown:v1"
APP = "markitdown_bridge.py"


def fingerprint(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Missing or unexpected file: {path.name}")
    return hashlib.sha256(path.read_bytes()).hexdigest()


@contextmanager
def area(create):
    home = Path.home().resolve(strict=True)
    base = home / ".local/share/ryo-freehand-only"
    target = base / "mcp-markitdown"
    for path in (home / ".local", home / ".local/share", base, target, target / "venv"):
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise ValueError(f"Unexpected document runtime directory: {path.name}")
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
                raise ValueError("Not a managed MarkItDown installation.")
        elif create:
            target.mkdir(mode=0o700)
            owned.write_text(OWNER)
        for name in (APP, ".ready"):
            if (target / name).is_symlink():
                raise ValueError(f"Unexpected symbolic link: {name}")
        child = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            try:
                fcntl.flock(child, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("Close active MarkItDown sessions before changing the installation.") from exc
            yield target
        finally:
            os.close(child)
    finally:
        os.close(fd)


def install_markitdown():
    """Return local MCP launcher; no parser runs until a document is explicitly requested."""
    py = sys.executable if sys.version_info[:2] == (3, 12) else shutil.which("python3.12")
    if not py or platform.system() != "Linux" or platform.machine() not in ("x86_64", "aarch64"):
        raise ValueError("MarkItDown requires Python 3.12 with venv on Linux x86_64/aarch64.")
    expected = fingerprint(LOCK) + ":" + fingerprint(ROOT / APP)
    with area(True) as target:
        env = target / "venv"
        ready, launcher = target / ".ready", target / APP
        if launcher.exists() and fingerprint(launcher) != fingerprint(ROOT / APP):
            raise ValueError("Changed MarkItDown launcher preserved.")
        if ready.exists() and ready.read_text() != expected:
            raise ValueError("Document runtime lock changed; uninstall previous runtime first.")
        if not ready.exists():
            subprocess.run([py, "-I", "-m", "venv", str(env)], check=True)
            subprocess.run([str(env / "bin/python"), "-I", "-m", "pip", "--isolated",
                            "--disable-pip-version-check", "install", "--no-input", "--no-cache-dir",
                            "--require-hashes", "--only-binary=:all:", "--index-url", "https://pypi.org/simple",
                            "-r", str(LOCK)], check=True)
            subprocess.run([str(env / "bin/python"), "-I", "-m", "pip", "check"], check=True)
            if not launcher.exists():
                shutil.copyfile(ROOT / APP, launcher)
            launcher.chmod(0o700)
            ready.write_text(expected)
        if not launcher.is_file() or not os.access(launcher, os.X_OK) or not (env / "bin/python").is_file():
            raise ValueError("Incomplete MarkItDown installation.")
        return str(launcher)


def uninstall_markitdown():
    """Only remove the dedicated owned parser environment and its verified launcher."""
    with area(False) as target:
        if target is None:
            return
        if set(p.name for p in target.iterdir()) - {".owner", ".ready", "venv", APP}:
            raise ValueError("Unexpected files in MarkItDown directory; leaving intact.")
        launcher = target / APP
        if launcher.exists() and fingerprint(launcher) != fingerprint(ROOT / APP):
            raise ValueError("Changed MarkItDown launcher preserved.")
        env = target / "venv"
        if env.is_dir():
            shutil.rmtree(env)
        launcher.unlink(missing_ok=True)
        (target / ".ready").unlink(missing_ok=True)
        (target / ".owner").unlink()
        target.rmdir()
