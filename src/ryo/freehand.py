"""Locked synchronization of Microsoft FreeHand config.json, connections, and AGENTS.md."""
from __future__ import annotations

import contextlib
import json
import os
import re
import time
from typing import Any, Iterator

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]

from ryo import systemd
from ryo.config import (
    SVC_FREEHAND,
    find_bin,
    freehand_agents_file,
    freehand_config_file,
    freehand_dir,
    freehand_lock_file,
    freehand_url_file,
    info,
    parse_context_tokens,
    prompts_dir,
    run_cmd,
)

# Mirrors `session.CONNECTION_SETTINGS` in microsoft/FreeHand
CONNECTION_KEYS = (
    "provider",
    "gateway",
    "reasoning_effort",
    "model",
    "api_base",
    "auth",
    "api_key_env",
    "request_extra",
    "context_window",
    "max_output_tokens",
    "image_max_bytes",
    "model_options",
    "service_tier",
)


@contextlib.contextmanager
def config_lock() -> Iterator[None]:
    fdir = freehand_dir()
    fdir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with freehand_lock_file().open("a+") as fh:
        if fcntl:
            fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl:
                fcntl.flock(fh, fcntl.LOCK_UN)


def _sync_active_connection(fh_cfg: dict[str, Any]) -> None:
    cid = fh_cfg.get("active_connection")
    profiles = fh_cfg.get("connections")
    if cid and isinstance(profiles, dict) and isinstance(profiles.get(cid), dict):
        profiles[cid]["config"] = {k: fh_cfg[k] for k in CONNECTION_KEYS if k in fh_cfg}


def apply_qwen4_effort(fh_cfg: dict[str, Any], effort: str) -> None:
    """
    Map Qwen4 reasoning_effort cleanly onto FreeHand's openai-chat wire format:
      - FreeHand's LEVELS uses 'none' (not 'off') to disable reasoning.
      - Qwen4's Jinja chat template strictly accepts: 'off' | 'low' | 'high' | 'xhigh'.
      - `request_extra` is applied last onto the request body by FreeHand, so both layers agree.
    """
    req_extra = fh_cfg.setdefault("request_extra", {})
    if effort in ("off", "none"):
        fh_cfg["reasoning_effort"] = "none"
        req_extra["reasoning_effort"] = "off"
        req_extra["chat_template_kwargs"] = {"enable_thinking": False, "reasoning_effort": "off"}
    else:
        fh_cfg["reasoning_effort"] = effort
        req_extra["reasoning_effort"] = effort
        req_extra["chat_template_kwargs"] = {"enable_thinking": True, "reasoning_effort": effort}


def read_config() -> dict[str, Any]:
    path = freehand_config_file()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def write_config(fh_cfg: dict[str, Any]) -> None:
    _sync_active_connection(fh_cfg)
    path = freehand_config_file()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(fh_cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _hook_cmd(bin_name: str, fallback_mod: str) -> str:
    found = find_bin(bin_name)
    if found:
        return found
    return f"python3 -m {fallback_mod}"


def sync_preset(cfg: dict[str, Any], preset: dict[str, Any], model_id: str | None) -> None:
    with config_lock():
        fh_cfg = read_config()
        fh_cfg["provider"] = "openai-chat"
        fh_cfg["api_base"] = cfg["general"]["magnitude_url"]
        fh_cfg["auth"] = "none"
        if model_id:
            fh_cfg["model"] = model_id

        ctx_tokens = parse_context_tokens(preset.get("context"))
        if ctx_tokens:
            fh_cfg["context_window"] = ctx_tokens

        fh_cfg["bash_timeout_s"] = int(preset.get("bash_timeout_s", 180))
        fh_cfg["progress_updates"] = True
        fh_cfg["web_theme"] = fh_cfg.get("web_theme", "dark")

        req_extra: dict[str, Any] = {
            "temperature": float(preset.get("temperature", 0.35)),
            "top_p": float(preset.get("top_p", 0.90)),
        }
        if preset.get("top_k") is not None:
            req_extra["top_k"] = int(preset["top_k"])
        if preset.get("min_p") is not None and float(preset["min_p"]) > 0:
            req_extra["min_p"] = float(preset["min_p"])
        fh_cfg["request_extra"] = req_extra

        effort = str(preset.get("reasoning_effort", "high"))
        apply_qwen4_effort(fh_cfg, effort)

        reserve = 16384 if (not ctx_tokens or ctx_tokens >= 65536) else max(4096, ctx_tokens // 6)
        fh_cfg["compaction"] = {
            "enabled": bool(preset.get("compaction_enabled", True)),
            "threshold_tokens": int(preset.get("compaction_threshold", 105000)),
            "reserve_tokens": reserve,
            "keep_recent_tokens": int(preset.get("compaction_keep_recent", 24000)),
        }

        fh_cfg["hooks"] = {
            "pre_bash": [{"command": _hook_cmd("ryo-guard", "ryo.guard"), "timeout_s": 5}],
            "post_bash": [{"command": _hook_cmd("ryo-audit", "ryo.audit"), "timeout_s": 5}],
        }

        write_config(fh_cfg)

    profile = preset.get("prompt_profile", "agent")
    src_prompt = prompts_dir() / f"{profile}.md"
    if src_prompt.is_file():
        freehand_agents_file().write_text(src_prompt.read_text(encoding="utf-8"), encoding="utf-8")


def update_context(ctx_tokens: int) -> None:
    with config_lock():
        fh_cfg = read_config()
        fh_cfg["context_window"] = ctx_tokens
        comp = fh_cfg.setdefault("compaction", {"enabled": True})
        comp["threshold_tokens"] = int(ctx_tokens * 0.80)
        comp["keep_recent_tokens"] = max(8192, int(ctx_tokens * 0.18))
        comp["reserve_tokens"] = min(16384, max(4096, int(ctx_tokens * 0.15)))
        write_config(fh_cfg)


def ensure_web_running(cfg: dict[str, Any]) -> str:
    port = int(cfg["general"].get("freehand_port", 8123))
    if not systemd.is_active(SVC_FREEHAND):
        info("Запускаю FreeHand Web...")
        systemd.start(SVC_FREEHAND)

    url_path = freehand_url_file()
    deadline = time.time() + 20.0
    while time.time() < deadline:
        if url_path.is_file() and systemd.port_open("127.0.0.1", port):
            url = url_path.read_text(encoding="utf-8").strip()
            if url:
                return url
        time.sleep(0.25)

    res = run_cmd(["journalctl", "--user", "-u", SVC_FREEHAND, "-n", "40", "--no-pager"])
    m = re.findall(r"https?://(?:127\.0\.0\.1|localhost):\d+/\S*", res.stdout)
    if m:
        return m[-1]
    return f"http://127.0.0.1:{port}/"
