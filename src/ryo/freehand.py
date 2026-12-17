"""Safe, locked synchronization of Microsoft FreeHand config.json, connections, and AGENTS.md."""
from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import shutil
import sys
import time
from pathlib import Path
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
    magnitude_endpoint,
    parse_context_tokens,
    prompts_dir,
    run_cmd,
    warn,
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

AGENTS_BEGIN = "<!-- ryo:begin -->"
AGENTS_END = "<!-- ryo:end -->"


class FreeHandConfigError(ValueError):
    """Raised when ~/.freehand/config.json exists but cannot be parsed as a JSON object."""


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
      - Magnitude translates the top-level `reasoning_effort` into the chat template
        itself and REJECTS requests that also carry `chat_template_kwargs` reasoning
        controls (HTTP 400: "reasoning_effort conflicts with reasoning controls in
        chat_template_kwargs"), so exactly ONE control goes on the wire: the top-level
        `reasoning_effort`, overridden via `request_extra` (applied last).
    """
    req_extra = fh_cfg.setdefault("request_extra", {})
    if not isinstance(req_extra, dict):
        req_extra = {}
        fh_cfg["request_extra"] = req_extra
    # Never duplicate reasoning controls — drop legacy chat_template_kwargs if present
    req_extra.pop("chat_template_kwargs", None)
    if effort in ("off", "none"):
        fh_cfg["reasoning_effort"] = "none"
        req_extra["reasoning_effort"] = "off"
    else:
        fh_cfg["reasoning_effort"] = effort
        req_extra["reasoning_effort"] = effort


def compute_compaction(
    ctx_tokens: int,
    *,
    preset_threshold: int | None = None,
    preset_keep: int | None = None,
    enabled: bool = True,
) -> dict[str, Any]:
    """
    Single canonical compaction formula shared by `sync_preset` and `update_context`.
    Guarantees the FreeHand invariant: `threshold_tokens + reserve_tokens <= ctx_tokens`.
    """
    reserve = min(16384, max(4096, int(ctx_tokens * 0.15)))
    max_effective = max(1024, ctx_tokens - reserve)
    raw_threshold = preset_threshold if preset_threshold is not None else int(ctx_tokens * 0.80)
    threshold = min(raw_threshold, max_effective)
    raw_keep = preset_keep if preset_keep is not None else max(8192, int(ctx_tokens * 0.18))
    keep_recent = min(raw_keep, max(2048, threshold // 2))
    return {
        "enabled": bool(enabled),
        "threshold_tokens": int(threshold),
        "reserve_tokens": int(reserve),
        "keep_recent_tokens": int(keep_recent),
    }


def read_config() -> dict[str, Any]:
    """Read ~/.freehand/config.json strictly. Raises FreeHandConfigError if file is corrupt."""
    path = freehand_config_file()
    if not path.is_file():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise FreeHandConfigError(f"Не удалось прочитать {path}: {exc}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise FreeHandConfigError(
            f"{path} содержит невалидный JSON (строка {exc.lineno}, столбец {exc.colno}: {exc.msg}). "
            "Исправь файл вручную — ryo ничего не перезаписывал."
        ) from exc
    if not isinstance(data, dict):
        raise FreeHandConfigError(
            f"{path} должен содержать JSON-объект ({{...}}), получено {type(data).__name__}. "
            "Исправь файл вручную — ryo ничего не перезаписывал."
        )
    return data


def write_config(fh_cfg: dict[str, Any]) -> None:
    _sync_active_connection(fh_cfg)
    path = freehand_config_file()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_file():
        bak = path.with_suffix(".json.bak")
        try:
            shutil.copy2(path, bak)
            os.chmod(bak, 0o600)
        except OSError:
            pass
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(fh_cfg, indent=2, ensure_ascii=False) + "\n")
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def _hook_cmd(bin_name: str, fallback_mod: str) -> str:
    found = find_bin(bin_name)
    if found:
        return shlex.quote(found)
    # Self-contained fallback that always finds `ryo` even without PYTHONPATH in systemd env
    pkg_src = str(Path(__file__).resolve().parents[1])
    return f"env PYTHONPATH={shlex.quote(pkg_src)} {shlex.quote(sys.executable)} -m {fallback_mod}"


def _is_ryo_hook(entry: Any, marker: str) -> bool:
    if isinstance(entry, str):
        return marker in entry
    if isinstance(entry, dict) and isinstance(entry.get("command"), str):
        return marker in entry["command"]
    return False


def _merge_hook(hooks: dict[str, Any], event: str, marker: str, new_spec: dict[str, Any]) -> None:
    existing = hooks.get(event)
    if isinstance(existing, (str, dict)):
        items = [existing]
    elif isinstance(existing, list):
        items = list(existing)
    else:
        items = []
    # Keep all non-ryo hooks intact; replace or append ryo's own entry idempotently
    kept = [it for it in items if not _is_ryo_hook(it, marker)]
    kept.insert(0, new_spec) if event == "pre_bash" else kept.append(new_spec)
    hooks[event] = kept


def _sync_agents_md(profile_text: str) -> None:
    """Update only the delimited `<!-- ryo:begin --> ... <!-- ryo:end -->` block in AGENTS.md."""
    agents_path = freehand_agents_file()
    agents_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    block = f"{AGENTS_BEGIN}\n{profile_text.strip()}\n{AGENTS_END}"

    if not agents_path.is_file():
        agents_path.write_text(block + "\n", encoding="utf-8")
        return

    current = agents_path.read_text(encoding="utf-8", errors="replace")
    if AGENTS_BEGIN in current and AGENTS_END in current:
        updated = re.sub(
            rf"{re.escape(AGENTS_BEGIN)}.*?{re.escape(AGENTS_END)}",
            lambda _m: block,
            current,
            count=1,
            flags=re.DOTALL,
        )
        agents_path.write_text(updated, encoding="utf-8")
        return

    # Existing user AGENTS.md without markers: create one-time backup and append ryo block cleanly
    backup = agents_path.with_name("AGENTS.md.ryo-backup")
    if not backup.exists() and current.strip():
        try:
            shutil.copy2(agents_path, backup)
        except OSError:
            pass
    sep = "\n\n" if current.strip() else ""
    agents_path.write_text(current.rstrip() + sep + block + "\n", encoding="utf-8")


def remove_ryo_integration() -> None:
    """Cleanly remove ryo hooks from ~/.freehand/config.json and ryo block from AGENTS.md (for uninstall)."""
    with config_lock():
        path = freehand_config_file()
        if path.is_file():
            try:
                fh_cfg = read_config()
            except FreeHandConfigError:
                fh_cfg = {}
            hooks = fh_cfg.get("hooks")
            if isinstance(hooks, dict):
                changed = False
                for ev, marker in (("pre_bash", "ryo-guard"), ("pre_bash", "ryo.guard"), ("post_bash", "ryo-audit"), ("post_bash", "ryo.audit")):
                    val = hooks.get(ev)
                    if isinstance(val, list):
                        filtered = [it for it in val if not _is_ryo_hook(it, marker)]
                        if len(filtered) != len(val):
                            changed = True
                            if filtered:
                                hooks[ev] = filtered
                            else:
                                hooks.pop(ev, None)
                    elif val is not None and _is_ryo_hook(val, marker):
                        hooks.pop(ev, None)
                        changed = True
                if changed:
                    if not hooks:
                        fh_cfg.pop("hooks", None)
                    write_config(fh_cfg)

        agents_path = freehand_agents_file()
        if agents_path.is_file():
            current = agents_path.read_text(encoding="utf-8", errors="replace")
            if AGENTS_BEGIN in current and AGENTS_END in current:
                cleaned = re.sub(
                    rf"\n*{re.escape(AGENTS_BEGIN)}.*?{re.escape(AGENTS_END)}\n*",
                    "\n",
                    current,
                    flags=re.DOTALL,
                ).strip()
                if cleaned:
                    agents_path.write_text(cleaned + "\n", encoding="utf-8")
                else:
                    agents_path.unlink(missing_ok=True)


def is_configured_for_magnitude(cfg: dict[str, Any]) -> bool:
    try:
        fh_cfg = read_config()
    except FreeHandConfigError:
        return False
    _, _, base = magnitude_endpoint(cfg)
    return fh_cfg.get("provider") == "openai-chat" and str(fh_cfg.get("api_base", "")).rstrip("/") == base


def sync_preset(
    cfg: dict[str, Any],
    preset: dict[str, Any],
    model_id: str | None,
    *,
    ctx_override: int | None = None,
) -> dict[str, Any]:
    """
    Merge preset settings into ~/.freehand/config.json safely:
      - Raises FreeHandConfigError if existing config.json is corrupt (never wipes it!)
      - Preserves user hooks (`post_turn`, `on_session_start`, custom `pre_bash`),
        `compaction.model_overrides`, extra `request_extra` keys, and user `AGENTS.md` text
      - Applies `shell_environment_policy` to scrub `*KEY*/*SECRET*/*TOKEN*` by default
    """
    _, _, base = magnitude_endpoint(cfg)
    with config_lock():
        fh_cfg = read_config()
        fh_cfg["provider"] = "openai-chat"
        fh_cfg["api_base"] = base
        fh_cfg["auth"] = "none"
        if model_id:
            fh_cfg["model"] = model_id

        ctx_tokens = ctx_override
        if ctx_tokens is None:
            try:
                ctx_tokens = parse_context_tokens(preset.get("context"))
            except ValueError as exc:
                warn(str(exc))
                ctx_tokens = None
        if ctx_tokens:
            fh_cfg["context_window"] = ctx_tokens

        fh_cfg["bash_timeout_s"] = int(preset.get("bash_timeout_s", 180))
        fh_cfg["progress_updates"] = True
        fh_cfg.setdefault("web_theme", "dark")
        fh_cfg.setdefault("shell_environment_policy", {"ignore_default_excludes": False})

        # Merge request_extra instead of wiping user-added sampling fields
        req_extra = fh_cfg.get("request_extra")
        if not isinstance(req_extra, dict):
            req_extra = {}
        req_extra["temperature"] = float(preset.get("temperature", 0.35))
        req_extra["top_p"] = float(preset.get("top_p", 0.90))
        if preset.get("top_k") is not None:
            req_extra["top_k"] = int(preset["top_k"])
        if preset.get("min_p") is not None:
            if float(preset["min_p"]) > 0:
                req_extra["min_p"] = float(preset["min_p"])
            else:
                req_extra.pop("min_p", None)
        fh_cfg["request_extra"] = req_extra

        effort = str(preset.get("reasoning_effort", "high"))
        apply_qwen4_effort(fh_cfg, effort)

        # Merge compaction preserving `model_overrides` and any extra user keys
        eff_ctx = ctx_tokens or int(fh_cfg.get("context_window") or 131072)
        preset_thresh = int(preset["compaction_threshold"]) if preset.get("compaction_threshold") is not None else None
        preset_keep = int(preset["compaction_keep_recent"]) if preset.get("compaction_keep_recent") is not None else None
        comp_values = compute_compaction(
            eff_ctx,
            preset_threshold=preset_thresh,
            preset_keep=preset_keep,
            enabled=bool(preset.get("compaction_enabled", True)),
        )
        comp = fh_cfg.get("compaction")
        if not isinstance(comp, dict):
            comp = {}
        comp.update(comp_values)
        fh_cfg["compaction"] = comp

        # Merge hooks preserving user hooks (`post_turn`, `on_session_start`, etc.)
        hooks = fh_cfg.get("hooks")
        if not isinstance(hooks, dict):
            hooks = {}
        # Remove any stale ryo.guard / ryo.audit duplicates before inserting current hook command
        for ev, old_m in (("pre_bash", "ryo.guard"), ("post_bash", "ryo.audit")):
            val = hooks.get(ev)
            if isinstance(val, list):
                hooks[ev] = [it for it in val if not _is_ryo_hook(it, old_m)]
        _merge_hook(hooks, "pre_bash", "ryo-guard", {"command": _hook_cmd("ryo-guard", "ryo.guard"), "timeout_s": 5})
        _merge_hook(hooks, "post_bash", "ryo-audit", {"command": _hook_cmd("ryo-audit", "ryo.audit"), "timeout_s": 5})
        fh_cfg["hooks"] = hooks

        write_config(fh_cfg)

        profile = preset.get("prompt_profile", "agent")
        src_prompt = prompts_dir() / f"{profile}.md"
        if src_prompt.is_file():
            _sync_agents_md(src_prompt.read_text(encoding="utf-8"))

        return fh_cfg


def update_context(ctx_tokens: int) -> dict[str, Any]:
    with config_lock():
        fh_cfg = read_config()
        fh_cfg["context_window"] = ctx_tokens
        comp = fh_cfg.get("compaction")
        if not isinstance(comp, dict):
            comp = {}
        comp.update(compute_compaction(ctx_tokens, enabled=bool(comp.get("enabled", True))))
        fh_cfg["compaction"] = comp
        write_config(fh_cfg)
        return fh_cfg


def ensure_web_running(cfg: dict[str, Any]) -> str:
    port = int(cfg.get("general", {}).get("freehand_port", 8123))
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
