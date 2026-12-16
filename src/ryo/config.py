"""Paths, TOML presets, persistent state, and terminal formatting helpers."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

SVC_MAGNITUDE = "magnitude.service"
SVC_FREEHAND = "ryo-freehand.service"
SVC_COMFYUI = "ryo-comfyui.service"

USE_COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
C_RESET = "\033[0m" if USE_COLOR else ""
C_BOLD = "\033[1m" if USE_COLOR else ""
C_DIM = "\033[2m" if USE_COLOR else ""
C_GREEN = "\033[32m" if USE_COLOR else ""
C_YELLOW = "\033[33m" if USE_COLOR else ""
C_RED = "\033[31m" if USE_COLOR else ""
C_CYAN = "\033[36m" if USE_COLOR else ""


def config_dir() -> Path:
    return Path.home() / ".config" / "ryo"


def presets_file() -> Path:
    return config_dir() / "presets.toml"


def prompts_dir() -> Path:
    return config_dir() / "prompts"


def extra_rules_file() -> Path:
    return config_dir() / "guard-extra.txt"


def state_dir() -> Path:
    return Path.home() / ".local" / "state" / "ryo"


def state_file() -> Path:
    return state_dir() / "state.json"


def freehand_url_file() -> Path:
    return state_dir() / "freehand-url"


def audit_log_file() -> Path:
    return state_dir() / "audit.jsonl"


def freehand_dir() -> Path:
    return Path.home() / ".freehand"


def freehand_config_file() -> Path:
    return freehand_dir() / "config.json"


def freehand_lock_file() -> Path:
    return freehand_dir() / "config.lock"


def freehand_agents_file() -> Path:
    return freehand_dir() / "AGENTS.md"


def magnitude_config_file() -> Path:
    return Path.home() / ".magnitude" / "config.json"


def info(msg: str) -> None:
    print(f"{C_CYAN}▸{C_RESET} {msg}")


def ok(msg: str) -> None:
    print(f"{C_GREEN}✓{C_RESET} {msg}")


def warn(msg: str) -> None:
    print(f"{C_YELLOW}!{C_RESET} {msg}", file=sys.stderr)


def err(msg: str) -> None:
    print(f"{C_RED}✗{C_RESET} {msg}", file=sys.stderr)


def load_config() -> dict[str, Any]:
    path = presets_file()
    if not path.is_file():
        err(f"Конфиг не найден: {path}. Запусти install.sh.")
        raise SystemExit(1)
    with path.open("rb") as fh:
        return tomllib.load(fh)


def load_state() -> dict[str, Any]:
    try:
        return json.loads(state_file().read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def save_state(state: dict[str, Any]) -> None:
    sdir = state_dir()
    sdir.mkdir(parents=True, exist_ok=True, mode=0o700)
    sfile = state_file()
    tmp = sfile.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, sfile)


def parse_context_tokens(raw: str | int | None) -> int | None:
    """Convert '128k' -> 131072, '64k' -> 65536, '256k' -> 262144, '1m' -> 1048576."""
    if raw is None:
        return None
    if isinstance(raw, int):
        return raw if raw > 0 else None
    s = str(raw).strip().lower()
    if not s or s == "auto":
        return None
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([km]?)", s)
    if not m:
        return None
    val = float(m.group(1))
    unit = m.group(2)
    if unit == "k":
        return int(val * 1024)
    if unit == "m":
        return int(val * 1024 * 1024)
    return int(val)


def run_cmd(
    args: list[str],
    *,
    capture: bool = True,
    check: bool = False,
    timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        text=True,
        capture_output=capture,
        check=check,
        timeout=timeout,
    )


def find_bin(name: str, extra: list[Path] | None = None) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for p in (extra or []) + [
        Path.home() / ".local" / "bin" / name,
        Path.home() / ".magnitude" / "bin" / name,
        Path.home() / ".cargo" / "bin" / name,
    ]:
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return None
