"""
Systemd daemon wrapper for `freehand web`.

Captures the tokenized local URL into ~/.local/state/ryo/freehand-url (0600)
and translates SIGTERM -> SIGINT so FreeHand exits gracefully through its
KeyboardInterrupt handler (closing active session transcripts cleanly).
"""
from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
from pathlib import Path

from ryo.config import find_bin, freehand_url_file, state_dir

URL_RE = re.compile(r"https?://(?:127\.0\.0\.1|localhost):\d+/\S*")


def save_url(url: str) -> None:
    sdir = state_dir()
    sdir.mkdir(parents=True, exist_ok=True, mode=0o700)
    ufile = freehand_url_file()
    tmp = ufile.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(url.strip() + "\n")
    os.replace(tmp, ufile)
    os.chmod(ufile, 0o600)


def main() -> int:
    port = os.environ.get("RYO_FREEHAND_PORT", "8123")
    workdir = os.environ.get("RYO_FREEHAND_WORKDIR", str(Path.home()))
    freehand_bin = find_bin("freehand")
    if not freehand_bin:
        raise SystemExit("freehand binary not found in PATH or ~/.local/bin")

    from ryo import addons
    addons.ensure_defaults()
    ufile = freehand_url_file()
    ufile.unlink(missing_ok=True)

    proc = subprocess.Popen(
        [freehand_bin, "web", "--no-open", "--port", str(port)],
        cwd=workdir,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )

    stopping = False

    def _graceful_stop(_signum: int, _frame: object) -> None:
        nonlocal stopping
        if proc.poll() is not None:
            return
        if not stopping:
            stopping = True
            proc.send_signal(signal.SIGINT)
        else:
            proc.terminate()

    signal.signal(signal.SIGTERM, _graceful_stop)
    signal.signal(signal.SIGINT, _graceful_stop)

    saved = False
    assert proc.stdout is not None
    try:
        for line in proc.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            if not saved:
                m = URL_RE.search(line)
                if m:
                    save_url(m.group(0))
                    saved = True
    finally:
        try:
            ret = proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            ret = proc.wait()
        ufile.unlink(missing_ok=True)

    if stopping and ret in (0, -signal.SIGINT, -signal.SIGTERM, 130, 143):
        return 0
    return (128 + (-ret)) if ret < 0 else ret


if __name__ == "__main__":
    raise SystemExit(main())
