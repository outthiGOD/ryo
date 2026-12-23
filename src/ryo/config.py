"""Paths, TOML presets, persistent state, safe subprocess wrapper, and terminal helpers."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

SVC_MAGNITUDE = "magnitude.service"
SVC_FREEHAND = "ryo-freehand.service"
SVC_COMFYUI = "ryo-comfyui.service"

DEFAULT_GENERAL: dict[str, Any] = {
    "default_preset": "agent",
    "magnitude_url": "http://127.0.0.1:10100/inference/v1",
    "freehand_port": 8123,
    "comfyui_port": 8188,
    "comfyui_dir": "~/.local/share/comfyui",
    "default_vram_reserve": "2G",
    "idle_timeout_minutes": 20,
    "browser_app_mode": True,
}

MIN_CONTEXT_TOKENS = 4096
MAX_CONTEXT_TOKENS = 1_048_576

USE_COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
C_RESET = "\033[0m" if USE_COLOR else ""
C_BOLD = "\033[1m" if USE_COLOR else ""
C_DIM = "\033[2m" if USE_COLOR else ""
C_GREEN = "\033[32m" if USE_COLOR else ""
C_YELLOW = "\033[33m" if USE_COLOR else ""
C_RED = "\033[31m" if USE_COLOR else ""
C_CYAN = "\033[36m" if USE_COLOR else ""


class ConfigError(ValueError):
    """Raised when presets.toml is missing or malformed."""


def config_dir() -> Path:
    return Path.home() / ".config" / "ryo"


def engine_off_marker() -> Path:
    return config_dir() / "engine-off"


def engine_disabled() -> bool:
    return engine_off_marker().is_file()


def require_local_engine() -> None:
    if engine_disabled():
        raise ValueError("Локальные движки отключены (режим FreeHand). Включи: ryo engine use magnitude|basalt")


def presets_file() -> Path:
    return config_dir() / "presets.toml"


def prompts_dir() -> Path:
    return config_dir() / "prompts"


def extra_rules_file() -> Path:
    return config_dir() / "guard-extra.txt"


def temporary_dir() -> Path:
    """Private, project-owned root for disposable downloads/extracted runtime files."""
    root = Path.home() / ".cache" / "ryo" / "tmp"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root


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


def load_config_safe() -> tuple[dict[str, Any], str | None]:
    """Load presets.toml with schema defaults; returns (cfg, error_message_or_none)."""
    path = presets_file()
    base: dict[str, Any] = {"general": dict(DEFAULT_GENERAL), "presets": {}}
    if not path.is_file():
        return base, f"Конфиг не найден: {path}. Запусти install.sh."
    try:
        with path.open("rb") as fh:
            raw = tomllib.load(fh)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        return base, f"Ошибка чтения {path}: {exc}"
    if not isinstance(raw, dict):
        return base, f"Некорректный формат {path}: ожидается TOML-таблица."
    gen = raw.get("general")
    if isinstance(gen, dict):
        base["general"].update(gen)
    presets = raw.get("presets")
    if isinstance(presets, dict):
        for name, preset in presets.items():
            if not isinstance(preset, dict):
                return base, f"Некорректный пресет {name} в {path}: ожидается таблица."
        base["presets"] = presets
    return base, None


def load_config() -> dict[str, Any]:
    cfg, error = load_config_safe()
    if error:
        err(error)
        raise SystemExit(1)
    return cfg


def magnitude_endpoint(cfg: dict[str, Any]) -> tuple[str, int, str]:
    """Parse general.magnitude_url into (host, port, base_url_without_trailing_slash)."""
    general = cfg.get("general") if isinstance(cfg.get("general"), dict) else {}
    raw = str(general.get("magnitude_url") or DEFAULT_GENERAL["magnitude_url"]).rstrip("/")
    parsed = urlsplit(raw)
    host = parsed.hostname or "127.0.0.1"
    if parsed.port is not None:
        port = parsed.port
    else:
        port = 443 if parsed.scheme == "https" else 10100
    return host, port, raw


def load_state() -> dict[str, Any]:
    try:
        data = json.loads(state_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError, OSError):
        return {}


def _write_private(path: Path, data: bytes) -> None:
    """Stage each write separately, without opening a shared or pre-existing temp file."""
    with tempfile.TemporaryDirectory(prefix="ryo-tmp-", dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        staged.touch(mode=0o600)
        staged.write_bytes(data)
        staged.replace(path)


def save_state(state: dict[str, Any]) -> None:
    state_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
    _write_private(state_file(), (json.dumps(state, indent=2, ensure_ascii=False) + "\n").encode())


def parse_context_tokens(raw: str | int | None) -> int | None:
    """
    Convert '128k' -> 131072, '64k' -> 65536, '256k' -> 262144, '1m' -> 1048576.
    Returns None for 'auto' / empty. Raises ValueError for invalid or out-of-range values.
    """
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ValueError(f"Некорректный размер контекста: {raw!r}")
    if isinstance(raw, int):
        tokens = raw
    else:
        s = str(raw).strip().lower()
        if not s or s == "auto":
            return None
        m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([km]?)", s)
        if not m:
            raise ValueError(f"Некорректный размер контекста: {raw!r} (пример: 64k, 128k, 256k, auto)")
        val = float(m.group(1))
        unit = m.group(2)
        if unit == "k":
            tokens = int(val * 1024)
        elif unit == "m":
            tokens = int(val * 1024 * 1024)
        else:
            tokens = int(val)
    if tokens < MIN_CONTEXT_TOKENS or tokens > MAX_CONTEXT_TOKENS:
        raise ValueError(
            f"Размер контекста {tokens} вне допустимого диапазона "
            f"[{MIN_CONTEXT_TOKENS}..{MAX_CONTEXT_TOKENS}] (4k..1m)"
        )
    return tokens


def run_cmd(
    args: list[str],
    *,
    capture: bool = True,
    check: bool = False,
    timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    """Safe subprocess wrapper that never crashes with FileNotFoundError/PermissionError."""
    try:
        return subprocess.run(
            args,
            text=True,
            capture_output=capture,
            check=check,
            timeout=timeout,
        )
    except (FileNotFoundError, PermissionError, OSError) as exc:
        if check:
            raise
        return subprocess.CompletedProcess(args, 127, "", str(exc))
    except subprocess.TimeoutExpired as exc:
        if check:
            raise
        return subprocess.CompletedProcess(args, 124, "", f"timeout: {exc}")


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


def system_resources(path: Path | None = None) -> dict[str, float | None]:
    """Return free disk space (GB) and total/available system RAM (GB) from /proc/meminfo."""
    target = path or Path.home()
    while not target.exists() and target != target.parent:
        target = target.parent
    disk_free_gb: float | None = None
    try:
        disk_free_gb = round(shutil.disk_usage(target).free / (1024**3), 1)
    except OSError:
        pass

    ram_total_gb: float | None = None
    ram_avail_gb: float | None = None
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        try:
            for line in meminfo.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("MemTotal:"):
                    ram_total_gb = round(int(line.split()[1]) / (1024**2), 1)
                elif line.startswith("MemAvailable:"):
                    ram_avail_gb = round(int(line.split()[1]) / (1024**2), 1)
        except (OSError, ValueError, IndexError):
            pass

    return {
        "disk_free_gb": disk_free_gb,
        "ram_total_gb": ram_total_gb,
        "ram_avail_gb": ram_avail_gb,
    }


SECURITY_LEVELS = {"low": "низкий", "medium": "средний", "high": "высокий"}


def security_level() -> str:
    try:
        level = (config_dir() / "security-level").read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return "medium"
    except (OSError, UnicodeError):
        return "high"
    return level if level in SECURITY_LEVELS else "high"


def set_security_level(level: str) -> None:
    if level not in SECURITY_LEVELS:
        raise ValueError(level)
    root = config_dir()
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix="ryo-tmp-", dir=root, delete=False) as tmp:
        path = Path(tmp.name)
        try:
            tmp.write((level + "\n").encode())
            tmp.close()
            path.replace(root / "security-level")
        finally:
            path.unlink(missing_ok=True)
