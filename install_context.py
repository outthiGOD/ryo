"""Install only the pinned Context Mode server bundle, its license, and a local MCP filter."""
from __future__ import annotations

import base64
from contextlib import contextmanager
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parent
LOCK = ROOT / "context-mode.lock.json"
OWNER = "ryo-freehand-only:context-mode:v1"
APP = "context_bridge.py"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def hash_file(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Missing or unexpected file: {path.name}")
    return digest(path.read_bytes())


def lock_data():
    values = json.loads(LOCK.read_text())
    version = values["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", version) or values["url"] != f"https://registry.npmjs.org/context-mode/-/context-mode-{version}.tgz":
        raise ValueError("Invalid Context Mode download lock.")
    if set(values["files"]) != {"server.mjs", "LICENSE", "package.json"}:
        raise ValueError("Invalid Context Mode file lock.")
    return values


def find_node():
    node = shutil.which("node")
    if not node:
        raise ValueError("Context Mode requires Node.js >= 24.15.0 (install it separately).")
    node = str(Path(node).resolve())
    proc = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=15, check=True)
    m = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", proc.stdout.strip())
    if not m or tuple(map(int, m.groups())) < (24, 15, 0):
        raise ValueError("Context Mode requires Node.js >= 24.15.0 (install it separately).")
    return node


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def download(values):
    request = urllib.request.Request(values["url"], headers={"User-Agent": "ryo-freehand-context/1"})
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=45) as response:
        payload = response.read(8 * 1024 * 1024 + 1)
    if (len(payload) > 8 * 1024 * 1024 or digest(payload) != values["sha256"]
            or base64.b64encode(hashlib.sha512(payload).digest()).decode() != values["sha512"]):
        raise ValueError("Context Mode package checksum mismatch.")
    files = {}
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
        for name, expected in values["files"].items():
            matches = [item for item in archive.getmembers() if item.name == "package/" + name]
            if len(matches) != 1 or not matches[0].isfile() or matches[0].size > 8 * 1024 * 1024:
                raise ValueError("Unexpected Context Mode archive member.")
            data = archive.extractfile(matches[0]).read()
            if digest(data) != expected:
                raise ValueError("Context Mode member checksum mismatch.")
            files[name] = data
    return files


@contextmanager
def area(create):
    home = Path.home().resolve(strict=True)
    base = home / ".local/share/ryo-freehand-only"
    target = base / "mcp-context-mode"
    for path in (home / ".local", home / ".local/share", base, target, target / "index"):
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise ValueError(f"Unexpected Context Mode directory: {path.name}")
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
                raise ValueError("Not a managed Context Mode installation.")
        elif create:
            target.mkdir(mode=0o700)
            owned.write_text(OWNER)
        for name in (APP, "server.mjs", "LICENSE", "package.json", ".ready", "settings.json"):
            if (target / name).is_symlink():
                raise ValueError(f"Unexpected Context Mode symbolic link: {name}")
        # A running bridge holds a shared lock on this directory until stdin closes.
        child = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            try:
                fcntl.flock(child, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("Close active Context Mode sessions before changing the installation.") from exc
            yield target
        finally:
            os.close(child)
    finally:
        os.close(fd)


def write(target, data, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as out:
        out.write(data)
    os.chmod(out.name, mode)
    os.replace(out.name, target)


def install_context():
    """Return a dedicated absolute stdio launcher, without starting it or configuring FreeHand."""
    values = lock_data()
    node = find_node()
    bridge = (ROOT / APP).read_bytes()
    expected = {**values["files"], APP: digest(bridge)}
    with area(True) as target:
        manifest = {"files": expected, "node": node, "version": values["version"]}
        raw = json.dumps(manifest, sort_keys=True).encode()
        files = {**expected, "settings.json": digest(raw)}
        for name, wanted in files.items():
            path = target / name
            if path.exists() and hash_file(path) != wanted:
                raise ValueError(f"Modified Context Mode file preserved: {name}")
        ready = target / ".ready"
        if ready.exists() and ready.read_text() != digest(raw):
            raise ValueError("Context Mode lock changed; uninstall previous runtime first.")
        if not ready.exists() or not all((target / name).is_file() for name in files):
            if not all((target / name).is_file() for name in values["files"]):
                for name, data in download(values).items():
                    if not (target / name).exists():
                        write(target / name, data)
            write(target / APP, bridge, 0o700)
            write(target / "settings.json", raw)
            write(ready, digest(raw).encode())
        return str(target / APP)


def uninstall_context():
    """Delete only the owned implementation and its private disposable full-text index."""
    with area(False) as target:
        if target is None:
            return
        allowed = {".owner", ".ready", "index", APP, "server.mjs", "LICENSE", "package.json", "settings.json"}
        if set(p.name for p in target.iterdir()) - allowed:
            raise ValueError("Unexpected files in Context Mode directory; leaving intact.")
        values = lock_data()
        expected = {**values["files"], APP: hash_file(ROOT / APP)}
        for name, wanted in expected.items():
            path = target / name
            if path.exists() and hash_file(path) != wanted:
                raise ValueError(f"Changed Context Mode file preserved: {name}")
        ready = target / ".ready"
        settings = target / "settings.json"
        if (ready.exists() and (not settings.is_file() or hash_file(settings) != ready.read_text())):
            raise ValueError("Changed Context Mode settings preserved.")
        for name in (APP, "server.mjs", "LICENSE", "package.json", "settings.json", ".ready"):
            (target / name).unlink(missing_ok=True)
        if (target / "index").is_dir():
            shutil.rmtree(target / "index")
        (target / ".owner").unlink()
        target.rmdir()
