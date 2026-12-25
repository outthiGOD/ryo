"""Install the pinned FreeHand app and a curated addon manager; never touch providers."""
from __future__ import annotations

import argparse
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
import tempfile

ROOT = Path(__file__).resolve().parent
VERSION = "0.1.6"
PRIOR_ASSETS = ("addons.py", "addons.lock.json", "install_time.py", "mcp-time.lock")
EXPANDED_ASSETS = (*PRIOR_ASSETS, "install_context.py", "context-mode.lock.json", "context_bridge.py", "document_style.py")
ASSETS = (*EXPANDED_ASSETS, "install_markitdown.py", "markitdown-runtime.lock", "markitdown_bridge.py")
MARK = ".ryo-freehand-runtime-v1.json"


def digest(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def plain(file):
    return file.is_file() and not file.is_symlink()


def stop(reason):
    raise ValueError(reason)


def safe_dir(path, create):
    if path.is_symlink():
        stop(f"Refusing a symbolic-link directory: {path}")
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    if path.exists() and not path.is_dir():
        stop(f"Not a directory: {path}")


@contextmanager
def installation(create):
    home = Path.home().resolve(strict=True)
    if home == Path("/"):
        stop("Invalid home directory")
    local = home / ".local"
    share = local / "share"
    bindir = local / "bin"
    for path in (local, share, bindir):
        safe_dir(path, create)
    base = share / "ryo-freehand-only"
    if not share.exists():
        yield base, bindir
        return
    # Serialize installs/uninstalls without leaving a lock on disk.
    fd = os.open(share, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        safe_dir(base, False)
        yield base, bindir
    finally:
        os.close(fd)


def state_at(base):
    marker = base / MARK
    if not plain(marker):
        stop(f"Not a managed install (missing ownership record): {base}")
    state = json.loads(marker.read_text())
    if not isinstance(state, dict) or state.get("owner") != "ryo-freehand-only-v1":
        stop(f"Invalid ownership record in {base}")
    if state.get("external") is not None and not (
        isinstance(state["external"], str) and Path(state["external"]).is_absolute()
    ):
        stop("Invalid recorded FreeHand executable")
    if not isinstance(state.get("assets"), dict) or set(state["assets"]) not in (set(ASSETS), set(EXPANDED_ASSETS), set(PRIOR_ASSETS)):
        stop("Invalid asset manifest")
    return state


def save_state(base, state):
    with tempfile.NamedTemporaryFile(dir=base, mode="w", delete=False) as out:
        json.dump(state, out)
        temporary = out.name
    os.replace(temporary, base / MARK)


def verified_version(executable):
    proc = subprocess.run([str(executable), "--version"], text=True, capture_output=True, timeout=20)
    if proc.returncode or proc.stdout.strip().lower() != f"freehand {VERSION}":
        stop(f"{executable} is not FreeHand {VERSION}; no alternate copy was installed.")


def find_external(bindir):
    name = shutil.which("freehand")
    candidate = Path(name) if name else bindir / "freehand"
    if candidate.is_file() and os.access(candidate, os.X_OK):
        # Keep the user's launcher path so an independent upgrade stays independent.
        candidate = candidate.absolute()
        verified_version(candidate)
        return str(candidate)
    return None


def runtime_python():
    if platform.system() != "Linux" or platform.machine() not in ("x86_64", "aarch64"):
        stop("Managed install supports Linux x86_64/aarch64; alternatively supply FreeHand on PATH.")
    py = sys.executable if sys.version_info[:2] == (3, 12) else shutil.which("python3.12")
    if not py:
        stop("Install Python 3.12 with venv/pip, or provide FreeHand 0.1.6 on PATH.")
    return py


def alias_targets(base, bindir, state):
    exe = Path(state["external"]) if state["external"] else base / "venv/bin/freehand"
    aliases = {bindir / "ryo-freehand": exe, bindir / "ryo-freehand-addons": base / "addons.py"}
    if "document_style.py" in state["assets"]:
        aliases[bindir / "ryo-doc-style"] = base / "document_style.py"
    return aliases


def check_aliases(aliases, existing):
    for alias, target in aliases.items():
        if os.path.lexists(alias) and not (existing and alias.is_symlink() and alias.readlink() == target):
            stop(f"Unmanaged launcher, leaving it untouched: {alias}")


def check_assets(base, state):
    for name in state["assets"]:
        path = base / name
        if os.path.lexists(path) and (not plain(path) or digest(path) != state["assets"][name]):
            stop(f"Modified or unmanaged asset, leaving it untouched: {path}")


def addon_context():
    # A component has one owner: don't uninstall addons from a different active profile.
    home = Path.home()
    return [str(Path(os.environ.get(key) or default).expanduser().resolve()) for key, default in
            (("FREEHAND_HOME", home / ".freehand"), ("XDG_STATE_HOME", home / ".local/state"))]


def check_context(state):
    if state.get("addon_context") != addon_context():
        stop("The active FreeHand profile/state differs from installation; restore FREEHAND_HOME and XDG_STATE_HOME.")


def install(base, bindir):
    if not all(plain(ROOT / n) for n in (*ASSETS, "freehand-runtime.lock")):
        stop("Incomplete checkout: missing addon manager, catalog or runtime lock.")
    existing = base.exists()
    desired = {name: digest(ROOT / name) for name in ASSETS}
    state = state_at(base) if existing else {
        "owner": "ryo-freehand-only-v1", "external": find_external(bindir),
        "assets": desired, "ready": False, "addon_context": addon_context(),
    }
    check_context(state)
    check_assets(base, state)
    if state["assets"] != desired:
        # A previous uninstall may have deliberately retained user files and its
        # marker. Only accept that dormant marker when all owned files and aliases
        # and the old managed venv are gone. Never overwrite an installed version.
        dormant = (not state["ready"]
                   and not any(os.path.lexists(base / name) for name in ASSETS)
                   and not os.path.lexists(base / "venv")
                   and not any(os.path.lexists(alias) for alias in alias_targets(base, bindir, state)))
        if not dormant:
            stop("A different addon catalog is installed. Run ./uninstall.sh first; profiles are retained.")
        state["assets"] = desired
        save_state(base, state)
    aliases = alias_targets(base, bindir, state)
    check_aliases(aliases, existing)
    if state["external"] and existing:
        verified_version(state["external"])
    py = runtime_python() if not state["external"] and not state["ready"] else None
    if not existing:
        base.mkdir(mode=0o700)
        save_state(base, state)  # interruption leaves a recognizable, retryable install
    if not state["external"]:
        env = base / "venv"
        safe_dir(env, False)
        if not state["ready"]:
            subprocess.run([py, "-I", "-m", "venv", str(env)], check=True)
            subprocess.run([str(env / "bin/python"), "-I", "-m", "pip", "--isolated",
                            "--disable-pip-version-check", "install", "--no-input", "--no-cache-dir",
                            "--require-hashes", "--only-binary=:all:", "--index-url", "https://pypi.org/simple",
                            "-r", str(ROOT / "freehand-runtime.lock")], check=True)
        verified_version(env / "bin/freehand")
    for name in ASSETS:
        dst = base / name
        if not dst.exists():
            with tempfile.NamedTemporaryFile(dir=base, delete=False) as out:
                out.write((ROOT / name).read_bytes())
            os.chmod(out.name, 0o700 if name in {"addons.py", "document_style.py"} else 0o600)
            os.replace(out.name, dst)
    subprocess.run([sys.executable, "-I", str(base / "addons.py"), "install"], check=True)
    for alias, target in aliases.items():
        if not os.path.lexists(alias):
            alias.symlink_to(target)
    state["ready"] = True
    save_state(base, state)
    print(f"FreeHand {VERSION} ready: {bindir / 'ryo-freehand'} (web UI: add 'web').")


def uninstall(base, bindir):
    if not base.exists():
        print("No managed runtime installation.")
        return
    state = state_at(base)
    check_assets(base, state)
    check_context(state)
    aliases = alias_targets(base, bindir, state)
    check_aliases(aliases, True)
    env = base / "venv"
    if not state["external"]:
        safe_dir(env, False)
    manager = base / "addons.py"
    if manager.exists() and (base / "addons.lock.json").exists():
        subprocess.run([sys.executable, "-I", str(manager), "uninstall"], check=True)
    elif state["ready"]:
        stop("Missing installed addon manager/catalog. Restore these before uninstalling.")
    for alias in aliases:
        alias.unlink(missing_ok=True)
    for name in state["assets"]:
        (base / name).unlink(missing_ok=True)
    if not state["external"] and env.is_dir():
        shutil.rmtree(env)
    if any(p.name != MARK for p in base.iterdir()):
        # An addon may still be referenced by a user's custom config. Preserve both
        # that data and the ownership record needed to reinstall without collisions.
        state["ready"] = False
        save_state(base, state)
        print(f"Retained other files in {base} and their parent ownership record.")
    else:
        (base / MARK).unlink()
        base.rmdir()
    print("Removed managed runtime and launchers; external FreeHand and user profiles are untouched.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "uninstall"))
    args = parser.parse_args()
    if os.geteuid() == 0:
        stop("Run as a regular user, without sudo.")
    with installation(args.action == "install") as (base, bindir):
        (install if args.action == "install" else uninstall)(base, bindir)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"ryo-freehand: {error}", file=sys.stderr)
        sys.exit(1)
