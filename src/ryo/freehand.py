"""Safe, locked synchronization of Microsoft FreeHand config.json, connections, and AGENTS.md."""
from __future__ import annotations

import contextlib
import json
import re
import shlex
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]

from ryo import basalt, systemd
from ryo.config import (
    MIN_CONTEXT_TOKENS,
    SVC_FREEHAND,
    _write_private,
    engine_disabled,
    find_bin,
    freehand_agents_file,
    freehand_config_file,
    freehand_dir,
    freehand_lock_file,
    freehand_url_file,
    info,
    load_config_safe,
    magnitude_endpoint,
    parse_context_tokens,
    prompts_dir,
    require_local_engine,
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
RYO_CONNECTION_NAME = "ryo · Magnitude (local)"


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


def _is_ryo_connection(conf: Any, ryo_base: str, *, legacy: bool = False) -> bool:
    """Managed local connection, never an authenticated cloud profile.

    An omitted api_base is FreeHand's default provider endpoint, not evidence
    of Magnitude. Only recognizable, unauthenticated legacy profiles qualify.
    """
    if not isinstance(conf, dict) or conf.get("provider") != "openai-chat":
        return False
    if conf.get("auth") not in (None, "", "none") or conf.get("api_key_env") or conf.get("gateway"):
        return False
    base = str(conf.get("api_base") or "").rstrip("/")
    return bool(base and base == ryo_base.rstrip("/")) or (legacy and not base and ryo_base != basalt.BASE)


def _profile_is_ryo(cid: str, profile: Any, base: str) -> bool:
    if not isinstance(profile, dict):
        return False
    name = str(profile.get("name") or "")
    # Recognize the original Magnitude profile, as well as ryo-generated IDs.
    legacy = name in ("Magnitude", RYO_CONNECTION_NAME) or bool(re.fullmatch(r"ryo-magnitude(?:-\d+)?", str(cid)))
    return _is_ryo_connection(profile.get("config"), base, legacy=legacy)


def _has_connection(conf: dict[str, Any]) -> bool:
    return any(conf.get(key) for key in ("provider", "model", "api_base", "auth", "api_key_env", "gateway"))


def _ensure_ryo_profile(fh_cfg: dict[str, Any], ryo_base: str) -> str:
    """Find or create the profile for the selected local endpoint."""
    profiles = fh_cfg.get("connections")
    if not isinstance(profiles, dict):
        profiles = {}
        fh_cfg["connections"] = profiles
    for cid, p in profiles.items():
        if _profile_is_ryo(cid, p, ryo_base):
            return str(cid)
    prefix = "ryo-basalt" if ryo_base == basalt.BASE else "ryo-magnitude"
    cid = prefix
    n = 1
    while cid in profiles:
        n += 1
        cid = f"{prefix}-{n}"
    profiles[cid] = {"name": "ryo · Basalt (local)" if ryo_base == basalt.BASE else RYO_CONNECTION_NAME, "config": {}}
    return cid


def local_base(cfg):
    require_local_engine()
    return basalt.BASE if basalt.selected() else magnitude_endpoint(cfg)[2]


def switch_engine(cfg, model):
    """Select the new local profile only when the current default is local."""
    base = local_base(cfg)
    with config_lock():
        data = read_config()
        cid = _ensure_ryo_profile(data, base)
        profiles = data["connections"]
        active = data.get("active_connection")
        previous = profiles.get(active, {})
        local_bases = (basalt.BASE, magnitude_endpoint(cfg)[2])
        is_local = any(_profile_is_ryo(active, previous, url) for url in local_bases)
        if not active:
            is_local = not _has_connection(data) or any(_is_ryo_connection(data, url) for url in local_bases)
        elif _has_connection(data) and not any(_is_ryo_connection(data, url) for url in local_bases):
            # Inconsistent flat/profile snapshots are not permission to change
            # an external active connection. Permit the recognized legacy profile
            # only when the flat fields are also explicitly unauthenticated.
            legacy_flat = any(_profile_is_ryo(active, previous, url) and _is_ryo_connection(data, url, legacy=True) for url in local_bases)
            is_local = is_local and legacy_flat
        target = profiles[cid]["config"]
        target.update(provider="openai-chat", api_base=base, auth="none")
        if model:
            target["model"] = model
        else:
            target.pop("model", None)
        if base == basalt.BASE:
            target["context_window"] = basalt.CONTEXT
        if is_local:
            for key in CONNECTION_KEYS:
                data.pop(key, None)
            data.update({k: target[k] for k in CONNECTION_KEYS if k in target})
            data["active_connection"] = cid
            _resize_compaction(data)
        else:
            info("Сохранено внешнее подключение FreeHand. Для локального выполни ryo fh use local.")
        write_config(data)


def _resize_compaction(data):
    ctx = data.get("context_window")
    if isinstance(ctx, int) and ctx >= MIN_CONTEXT_TOKENS:
        compaction = data.setdefault("compaction", {})
        if isinstance(compaction, dict):
            compaction.update(compute_compaction(ctx, enabled=compaction.get("enabled", True)))


def connection_target(fh_cfg: dict[str, Any], ryo_base: str) -> tuple[dict[str, Any], str, bool]:
    """
    Where connection-level settings must go:
      - (flat-config, profile_id, True) when the active connection is ours (or none yet):
        flat keys are the active connection's snapshot in FreeHand.
      - (profile-config, profile_id, False) when another connection (e.g. ChatGPT sign-in)
        is the active default: we update ONLY our own profile and never touch theirs.
    """
    cid = _ensure_ryo_profile(fh_cfg, ryo_base)
    profiles = fh_cfg["connections"]
    active = fh_cfg.get("active_connection")
    active_profile = profiles.get(active, {}) if isinstance(active, str) else {}
    foreign_active = bool(active) and active != cid and not _profile_is_ryo(active, active_profile, ryo_base)
    if not active:
        foreign_active = _has_connection(fh_cfg) and not _is_ryo_connection(fh_cfg, ryo_base)
    elif _has_connection(fh_cfg) and not _is_ryo_connection(fh_cfg, ryo_base):
        foreign_active = not (_profile_is_ryo(active, active_profile, ryo_base) and _is_ryo_connection(fh_cfg, ryo_base, legacy=True))
    if foreign_active:
        conf = profiles[cid].get("config")
        if not isinstance(conf, dict):
            conf = {}
            profiles[cid]["config"] = conf
    else:
        conf = fh_cfg
    conf.setdefault("provider", "openai-chat")
    conf.setdefault("api_base", ryo_base)
    conf.setdefault("auth", "none")
    return conf, cid, not foreign_active


def finish_connection_update(fh_cfg: dict[str, Any], cid: str, applied_to_flat: bool) -> None:
    """After mutating the target dict: activate/mirror our profile when flat was updated."""
    profiles = fh_cfg["connections"]
    if applied_to_flat:
        fh_cfg["active_connection"] = cid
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
    reserve = min(16384, max(4096, int(ctx_tokens * 0.15)), ctx_tokens - 2048)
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
    profiles = data.get("connections", {})
    active = data.get("active_connection")
    if active is not None and not isinstance(active, str):
        raise FreeHandConfigError("Некорректный идентификатор активного подключения FreeHand")
    if not isinstance(profiles, dict) or any(
        not isinstance(p, dict) or not isinstance(p.get("config", {}), dict) for p in profiles.values()
    ):
        raise FreeHandConfigError("Некорректный список подключений FreeHand")
    return data


def write_config(fh_cfg: dict[str, Any]) -> None:
    path = freehand_config_file()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_file():
        bak = path.with_suffix(".json.bak")
        try:
            _write_private(bak, path.read_bytes())
        except OSError:
            pass
    _write_private(path, (json.dumps(fh_cfg, indent=2, ensure_ascii=False) + "\n").encode())


def _hook_cmd(bin_name: str, fallback_mod: str) -> str:
    found = find_bin(bin_name)
    if found:
        return shlex.quote(found)
    # Self-contained fallback that always finds `ryo` even without PYTHONPATH in systemd env
    pkg_src = str(Path(__file__).resolve().parents[1])
    return f"env PYTHONPATH={shlex.quote(pkg_src)} {shlex.quote(sys.executable)} -P -m {fallback_mod}"


def _is_ryo_hook(entry: Any, marker: str) -> bool:
    command = entry.get("command") if isinstance(entry, dict) else entry
    try:
        parts = shlex.split(command) if isinstance(command, str) else []
    except ValueError:
        return False
    if len(parts) == 1:
        return Path(parts[0]).name == marker
    if len(parts) >= 2 and parts[0] == "env" and parts[1].startswith("PYTHONPATH="):
        parts = parts[2:]
    return (len(parts) >= 3 and parts[-2:] == ["-m", marker]
            and parts[1:-2] in ([], ["-P"])
            and bool(re.fullmatch(r"python(?:3(?:\.\d+)?)?", Path(parts[0]).name)))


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


def _valid_agents_block(text: str) -> bool:
    return (text.count(AGENTS_BEGIN) == text.count(AGENTS_END) == 1
            and text.index(AGENTS_BEGIN) < text.index(AGENTS_END))


def _sync_agents_md(profile_text: str) -> None:
    """Update only the delimited `<!-- ryo:begin --> ... <!-- ryo:end -->` block in AGENTS.md."""
    agents_path = freehand_agents_file()
    agents_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    block = f"{AGENTS_BEGIN}\n{profile_text.strip()}\n{AGENTS_END}"

    if not agents_path.is_file():
        agents_path.write_text(block + "\n", encoding="utf-8")
        return

    current = agents_path.read_bytes().decode("utf-8", "surrogateescape")
    if AGENTS_BEGIN in current or AGENTS_END in current:
        if not _valid_agents_block(current):
            warn(f"Неоднозначные границы блока ryo в {agents_path}. Файл оставлен без изменений.")
            return
        updated = re.sub(
            rf"{re.escape(AGENTS_BEGIN)}.*?{re.escape(AGENTS_END)}",
            lambda _m: block,
            current,
            count=1,
            flags=re.DOTALL,
        )
        agents_path.write_bytes(updated.encode("utf-8", "surrogateescape"))
        return

    # Existing user AGENTS.md without markers: create one-time backup and append ryo block cleanly
    backup = agents_path.with_name("AGENTS.md.ryo-backup")
    if not backup.exists() and current.strip():
        try:
            shutil.copy2(agents_path, backup)
        except OSError:
            pass
    sep = "\n" if current else ""
    agents_path.write_bytes((current + sep + block + "\n").encode("utf-8", "surrogateescape"))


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
            current = agents_path.read_bytes().decode("utf-8", "surrogateescape")
            if _valid_agents_block(current):
                # Only remove the separator and final newline added by _sync_agents_md.
                cleaned = re.sub(
                    rf"(?:(?<!\r)\n)?{re.escape(AGENTS_BEGIN)}.*?{re.escape(AGENTS_END)}(?:\r?\n\Z)?",
                    "",
                    current,
                    flags=re.DOTALL,
                )
                if cleaned:
                    agents_path.write_bytes(cleaned.encode("utf-8", "surrogateescape"))
                else:
                    agents_path.unlink(missing_ok=True)


def is_configured_for_magnitude(cfg: dict[str, Any]) -> bool:
    if engine_disabled():
        return False
    try:
        fh_cfg = read_config()
    except FreeHandConfigError:
        return False
    base = local_base(cfg)
    return (fh_cfg.get("provider") == "openai-chat"
            and str(fh_cfg.get("api_base", "")).rstrip("/") == base
            and bool(fh_cfg.get("model") or fh_cfg.get("hooks")))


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
    base = local_base(cfg)
    with config_lock():
        fh_cfg = read_config()
        target, cid, applied = connection_target(fh_cfg, base)

        target["provider"] = "openai-chat"
        target["api_base"] = base
        target["auth"] = "none"
        if model_id:
            target["model"] = model_id

        ctx_tokens = basalt.CONTEXT if base == basalt.BASE else ctx_override
        if ctx_tokens is None:
            try:
                ctx_tokens = parse_context_tokens(preset.get("context"))
            except ValueError as exc:
                warn(str(exc))
                ctx_tokens = None
        if ctx_tokens:
            target["context_window"] = ctx_tokens

        # Non-connection keys are user settings in FreeHand — always flat
        fh_cfg["bash_timeout_s"] = int(preset.get("bash_timeout_s", 180))
        fh_cfg["progress_updates"] = True
        fh_cfg.setdefault("web_theme", "dark")
        fh_cfg.setdefault("shell_environment_policy", {"ignore_default_excludes": False})

        # Merge request_extra instead of wiping user-added sampling fields
        req_extra = target.get("request_extra")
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
        target["request_extra"] = req_extra

        effort = str(preset.get("reasoning_effort", "high"))
        apply_qwen4_effort(target, effort)
        if base == basalt.BASE and effort in ("none", "off"):
            req_extra["reasoning_effort"] = "none"
        finish_connection_update(fh_cfg, cid, applied)

        # Merge compaction preserving `model_overrides` and any extra user keys
        eff_ctx = ctx_tokens or int(target.get("context_window") or 131072)
        preset_thresh = int(preset["compaction_threshold"]) if preset.get("compaction_threshold") is not None else None
        preset_keep = int(preset["compaction_keep_recent"]) if preset.get("compaction_keep_recent") is not None else None
        comp_values = compute_compaction(
            eff_ctx,
            preset_threshold=preset_thresh,
            preset_keep=preset_keep,
            enabled=bool(preset.get("compaction_enabled", True)),
        )
        if applied:
            comp = fh_cfg.get("compaction")
            if not isinstance(comp, dict):
                comp = {}
            comp.update(comp_values)
            fh_cfg["compaction"] = comp
        else:
            # Compaction is a global active-session setting, not a local-profile
            # setting. Keep the external user's existing values untouched.
            fh_cfg.setdefault("compaction", {})

        # Merge hooks preserving user hooks (`post_turn`, `on_session_start`, etc.)
        hooks = fh_cfg.get("hooks")
        if not isinstance(hooks, dict):
            hooks = {}
        # Remove any stale ryo.guard / ryo.audit duplicates before inserting current hook command
        for ev, old_m in (("pre_bash", "ryo.guard"), ("post_bash", "ryo.audit")):
            val = hooks.get(ev)
            if isinstance(val, list):
                hooks[ev] = [it for it in val if not _is_ryo_hook(it, old_m)]
            elif _is_ryo_hook(val, old_m):
                hooks.pop(ev)
        _merge_hook(hooks, "pre_bash", "ryo-guard", {"command": _hook_cmd("ryo-guard", "ryo.guard"), "timeout_s": 45})
        _merge_hook(hooks, "post_bash", "ryo-audit", {"command": _hook_cmd("ryo-audit", "ryo.audit"), "timeout_s": 5})
        fh_cfg["hooks"] = hooks

        write_config(fh_cfg)

        profile = preset.get("prompt_profile", "agent")
        src_prompt = prompts_dir() / f"{profile}.md"
        if src_prompt.is_file():
            _sync_agents_md(src_prompt.read_text(encoding="utf-8"))

        if not applied:
            info(
                "Локальный профиль ryo обновлён, но дефолтным подключением остаётся другое "
                "(например, ChatGPT) — оно не тронуто. Переключиться на локальную модель: "
                "`ryo freehand use local`."
            )
        return fh_cfg


def update_context(ctx_tokens: int) -> dict[str, Any]:
    cfg0, _ = load_config_safe()
    base = local_base(cfg0)
    with config_lock():
        fh_cfg = read_config()
        target, cid, applied = connection_target(fh_cfg, base)
        target["context_window"] = ctx_tokens
        finish_connection_update(fh_cfg, cid, applied)
        if applied:
            comp = fh_cfg.get("compaction")
            if not isinstance(comp, dict):
                comp = {}
            comp.update(compute_compaction(ctx_tokens, enabled=bool(comp.get("enabled", True))))
            fh_cfg["compaction"] = comp
        write_config(fh_cfg)
        return fh_cfg


def list_connections() -> list[dict[str, Any]]:
    """Saved FreeHand connections: [{id, name, provider, model, active}]."""
    try:
        fh_cfg = read_config()
    except FreeHandConfigError:
        return []
    profiles = fh_cfg.get("connections")
    if not isinstance(profiles, dict):
        return []
    active = fh_cfg.get("active_connection")
    cfg0, _ = load_config_safe()
    local_bases = (basalt.BASE, magnitude_endpoint(cfg0)[2])
    out: list[dict[str, Any]] = []
    for cid, p in profiles.items():
        conf = p.get("config") if isinstance(p, dict) else None
        conf = conf if isinstance(conf, dict) else {}
        out.append(
            {
                "id": str(cid),
                "name": str(p.get("name") or cid) if isinstance(p, dict) else str(cid),
                "provider": str(conf.get("provider") or "?"),
                "auth": str(conf.get("auth") or ""),
                "model": str(conf.get("model") or ""),
                "active": cid == active,
                "local": any(_profile_is_ryo(cid, p, url) for url in local_bases),
            }
        )
    return out


def use_connection(selector: str) -> tuple[bool, str]:
    """
    Make a saved connection the default for NEW conversations (mirrors FreeHand's activate):
      'local' / 'ryo' -> selected local profile; 'chatgpt' / 'gpt' -> ChatGPT sign-in profile;
      otherwise match by name/id substring.
    """
    cfg0, _ = load_config_safe()
    off = engine_disabled()
    base = None if off else local_base(cfg0)
    sel = selector.strip().lower()
    local_aliases = ("local", "ryo", "qwen", "basalt", "magnitude")
    subscription_aliases = ("chatgpt", "gpt", "openai")
    if off and sel in local_aliases:
        return False, "Локальные движки отключены. Включи: ryo engine use magnitude|basalt"
    with config_lock():
        fh_cfg = read_config()
        profiles = fh_cfg.get("connections")
        if not isinstance(profiles, dict) or not profiles:
            return False, "Нет сохранённых подключений FreeHand."

        def _match(cid: str, p: Any) -> bool:
            conf = p.get("config") if isinstance(p, dict) else None
            conf = conf if isinstance(conf, dict) else {}
            name = str(p.get("name") or cid) if isinstance(p, dict) else str(cid)
            if sel in ("local", "ryo", "qwen"):
                return _profile_is_ryo(cid, p, base)
            if sel in ("basalt", "magnitude"):
                return _profile_is_ryo(cid, p, basalt.BASE if sel == "basalt" else magnitude_endpoint(cfg0)[2])
            if sel in subscription_aliases:
                # Provider/openai-responses alone may mean pay-per-token API.
                return conf.get("auth") == "chatgpt"
            return bool(sel) and (sel in name.lower() or sel in str(cid).lower())

        if selector.startswith("id:"):
            exact = selector[3:]
            matches = [(exact, profiles[exact])] if exact in profiles else []
        elif selector in profiles and sel not in (*local_aliases, *subscription_aliases):
            matches = [(selector, profiles[selector])]
        else:
            matches = [(str(cid), p) for cid, p in profiles.items() if _match(cid, p)]
        if not matches:
            avail = ", ".join(f"{p.get('name') or cid} (id:{cid})" for cid, p in profiles.items() if isinstance(p, dict))
            if sel in subscription_aliases:
                return False, f"Нет подключения с auth=chatgpt. Выбери конкретный профиль: {avail or '—'}"
            return False, f"Подключение '{selector}' не найдено. Доступные: {avail or '—'}"
        if len(matches) != 1:
            choices = ", ".join(f"{p.get('name') or cid} (id:{cid})" for cid, p in matches if isinstance(p, dict))
            return False, f"Несколько подключений соответствуют '{selector}'. Укажи точный идентификатор: {choices}"
        cid, prof = matches[0]
        if off and any(_profile_is_ryo(cid, prof, url) for url in (basalt.BASE, magnitude_endpoint(cfg0)[2])):
            return False, "Локальные движки отключены. Включи: ryo engine use magnitude|basalt"
        conf = prof.get("config") if isinstance(prof, dict) else {}
        conf = conf if isinstance(conf, dict) else {}
        # Mirror FreeHand's activate(): flat keys become the chosen connection's snapshot
        for k in CONNECTION_KEYS:
            fh_cfg.pop(k, None)
        fh_cfg.update({k: conf[k] for k in CONNECTION_KEYS if k in conf})
        fh_cfg["active_connection"] = cid
        _resize_compaction(fh_cfg)
        write_config(fh_cfg)
        name = str(prof.get("name") or cid) if isinstance(prof, dict) else str(cid)
        return True, name


def _parse_web_url(url: str):
    """Accept only an explicit loopback HTTP(S) address from our wrapper."""
    try:
        parsed = urlsplit(url)
        if (parsed.scheme not in ("http", "https") or parsed.hostname not in ("127.0.0.1", "localhost")
                or parsed.port is None or parsed.username is not None or parsed.password is not None
                or any(c.isspace() for c in url)):
            return None
        return parsed
    except ValueError:
        return None


def web_url(*, public_only=False):
    path = freehand_url_file()
    if path.is_symlink() or not path.is_file():
        return None
    try:
        url = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return None
    parsed = _parse_web_url(url)
    if parsed is None:
        return None
    if public_only:
        # Never put a session token in shared status or diagnostic output.
        return f"{parsed.scheme}://{parsed.hostname}:{parsed.port}/"
    return url


def ensure_web_running(cfg: dict[str, Any]) -> str:
    from . import addons
    addons.ensure_defaults()
    port = int(cfg.get("general", {}).get("freehand_port", 8123))
    if not systemd.is_active(SVC_FREEHAND):
        info("Запускаю FreeHand Web...")
        systemd.start(SVC_FREEHAND)

    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        url = web_url()
        if url and _parse_web_url(url).port == port and systemd.is_active(SVC_FREEHAND) and systemd.port_open("127.0.0.1", port):
            return url
        time.sleep(0.25)

    if not systemd.is_active(SVC_FREEHAND) or not systemd.port_open("127.0.0.1", port):
        raise ValueError(f"FreeHand не запустился на порту {port}. Проверь ryo logs freehand.")
    raise ValueError("FreeHand слушает порт, но актуальная ссылка не получена. Выполни ryo fh restart и повтори запуск.")
