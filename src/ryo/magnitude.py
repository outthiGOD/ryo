"""Magnitude inference engine client and resilient NVIDIA GPU telemetry."""
from __future__ import annotations

import json
import os
import re
import shutil
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from ryo import systemd
from ryo.config import (
    SVC_MAGNITUDE,
    err,
    find_bin,
    info,
    magnitude_config_file,
    magnitude_endpoint,
    run_cmd,
)

NUM_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


def mag_bin() -> str:
    b = find_bin("magnitude")
    if not b:
        err("Команда `magnitude` не найдена. Установи через install.sh или https://magnitude.dev/install.sh")
        raise SystemExit(1)
    return b


def ensure_running(cfg: dict[str, Any]) -> None:
    host, port, base = magnitude_endpoint(cfg)
    if host in ("127.0.0.1", "localhost") and not systemd.is_active(SVC_MAGNITUDE):
        if systemd.available():
            info("Запускаю фоновый сервис Magnitude...")
            systemd.start(SVC_MAGNITUDE)
    health_urls = [f"http://{host}:{port}/health", f"{base}/models"]
    if not systemd.wait_for_http(health_urls, host, port, timeout_s=25.0):
        err(f"Magnitude не ответил на {host}:{port}. Проверь: ryo logs magnitude")
        raise SystemExit(1)


def is_reachable(cfg: dict[str, Any]) -> bool:
    host, port, base = magnitude_endpoint(cfg)
    return systemd.http_ready(f"http://{host}:{port}/health", timeout=0.6) or systemd.http_ready(
        f"{base}/models", timeout=0.6
    ) or systemd.port_open(host, port, timeout=0.4)


def api_models(cfg: dict[str, Any]) -> list[str]:
    _, _, base = magnitude_endpoint(cfg)
    try:
        with urllib.request.urlopen(f"{base}/models", timeout=3.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        items = data.get("data", []) if isinstance(data, dict) else []
        return [str(item["id"]) for item in items if isinstance(item, dict) and item.get("id")]
    except (OSError, ValueError, urllib.error.URLError):
        return []


def cli_models() -> list[dict[str, Any]]:
    b = find_bin("magnitude")
    if not b:
        return []
    res = run_cmd([b, "models", "list", "--json"])
    if res.returncode != 0 or not res.stdout.strip():
        return []
    try:
        parsed = json.loads(res.stdout)
        if isinstance(parsed, list):
            return parsed
        if isinstance(parsed, dict):
            for key in ("models", "data", "items"):
                if isinstance(parsed.get(key), list):
                    return parsed[key]
    except ValueError:
        pass
    return []


def _entry_is_loaded(entry: dict[str, Any]) -> bool:
    if entry.get("loaded") is True or entry.get("active") is True:
        return True
    status = str(entry.get("status") or entry.get("state") or "").strip().lower()
    return status in ("loaded", "running", "active", "ready")


def is_model_loaded(model_id: str) -> bool:
    models = cli_models()
    if models:
        for m in models:
            if not isinstance(m, dict):
                continue
            mid = str(m.get("id") or m.get("modelId") or m.get("name") or "")
            if mid == model_id:
                return _entry_is_loaded(m)
        return False

    b = find_bin("magnitude")
    if not b:
        return False
    st = run_cmd([b, "status"])
    if st.returncode != 0:
        return False
    for line in st.stdout.splitlines():
        if model_id not in line:
            continue
        low = line.lower()
        if any(neg in low for neg in ("unloaded", "no models loaded", "stopped", "idle")):
            return False
        if re.search(r"\b(?:loaded|running|active)\b", low):
            return True
    return False


def loaded_model_name() -> str | None:
    """Return the currently loaded model ID if one is loaded in Magnitude, else None."""
    for m in cli_models():
        if isinstance(m, dict) and _entry_is_loaded(m):
            mid = m.get("id") or m.get("modelId") or m.get("name")
            if mid:
                return str(mid)
    return None


def resolve_model_id(cfg: dict[str, Any], hint: str | None) -> str | None:
    a_ids = api_models(cfg)
    c_ids = [
        str(m.get("id") or m.get("modelId") or m.get("name"))
        for m in cli_models()
        if isinstance(m, dict) and (m.get("id") or m.get("modelId") or m.get("name"))
    ]
    all_ids = list(dict.fromkeys(a_ids + c_ids))
    if not all_ids:
        return None
    if not hint:
        return all_ids[0]
    if hint in all_ids:
        return hint
    low = hint.lower()
    for mid in all_ids:
        if low in mid.lower():
            return mid
    return None


def stop_model(cfg: dict[str, Any] | None = None) -> None:
    b = find_bin("magnitude")
    if not b:
        return
    reachable = is_reachable(cfg) if cfg else systemd.port_open("127.0.0.1", 10100)
    if reachable:
        run_cmd([b, "models", "stop"])


def magnitude_models_dir() -> Path:
    """Model storage folder: modelsDirectory from ~/.magnitude/config.json, else ~/.magnitude/models."""
    try:
        data = json.loads(magnitude_config_file().read_text(encoding="utf-8"))
        raw = data.get("modelsDirectory") if isinstance(data, dict) else None
        if isinstance(raw, str) and raw.strip():
            return Path(raw).expanduser()
    except (OSError, ValueError):
        pass
    return Path.home() / ".magnitude" / "models"


_SHARD_RE = re.compile(r"-0000\d+-of-0000\d+")


def _ref_segments(model_ref: str) -> list[str]:
    """
    Meaningful name segments of a model reference (owner / repo / :quant / filename),
    normalized for fuzzy matching against Magnitude model ids and disk filenames.
    Example: 'AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF:AD-IQ3_S'
      -> ['atomicchat', 'qwen4-35b-a3b-uncensored-gguf', 'ad-iq3_s']
    """
    segs: list[str] = []
    for raw in re.split(r"[/ :]", model_ref):
        s = _SHARD_RE.sub("", raw).strip()
        if s.lower().endswith(".gguf"):
            s = s[:-5]
        if len(s) >= 4 and s.lower() not in ("hf", "gguf"):
            segs.append(s.lower())
    return segs


def _entry_matches(model_ref: str, mid: str) -> bool:
    mid_low = mid.lower()
    return any(seg in mid_low for seg in _ref_segments(model_ref))


def _search_tokens(model_ref: str) -> list[str]:
    """Distinctive filename tokens for on-disk matching, longest/most specific first."""
    name = model_ref.split("/")[-1].split(":")[0]
    name = _SHARD_RE.sub("", name)
    if name.lower().endswith(".gguf"):
        name = name[:-5]
    tokens: list[str] = []
    if name:
        tokens.append(name)
        stripped = re.sub(r"[-_]?gguf$", "", name, flags=re.IGNORECASE)
        if stripped and stripped != name:
            tokens.append(stripped)
    # Drop tokens that are too generic to match safely
    return [t for t in tokens if len(t) >= 6]


def _disk_downloaded_bytes(model_ref: str) -> int | None:
    """Sum on-disk bytes of files matching this model (best effort; None when nothing matches)."""
    tokens = _search_tokens(model_ref)
    root = magnitude_models_dir()
    if not tokens or not root.is_dir():
        return None
    total = 0
    found = False
    try:
        for p in root.rglob("*"):
            if not p.is_file():
                continue
            lname = p.name.lower()
            if any(t.lower() in lname for t in tokens):
                try:
                    total += p.stat().st_size
                    found = True
                except OSError:
                    continue
    except OSError:
        return None
    return total if found else None


def _collect_num_fields(obj: Any, key_terms: tuple[str, ...]) -> list[float]:
    """Collect numeric values whose key names contain any of *key_terms* (recursive, fuzzy schema)."""
    found: list[float] = []
    stack: list[Any] = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            for k, v in cur.items():
                kl = str(k).lower()
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    if any(t in kl for t in key_terms):
                        found.append(float(v))
                elif isinstance(v, (dict, list)):
                    stack.append(v)
        elif isinstance(cur, list):
            stack.extend(cur)
    return found


def download_progress(model_ref: str) -> dict[str, Any]:
    """
    Best-effort download progress for *model_ref*, merging CLI JSON state with on-disk bytes:
      {"state": "downloading"|"ready"|"unknown", "downloaded": bytes|None,
       "total": bytes|None, "percent": float|None}
    """
    entry: dict[str, Any] | None = None
    for m in cli_models():
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or m.get("modelId") or m.get("name") or "")
        if mid and _entry_matches(model_ref, mid):
            entry = m
            break

    downloaded = _disk_downloaded_bytes(model_ref)
    total: float | None = None
    percent: float | None = None
    state = "unknown"

    if entry is not None:
        status = str(entry.get("status") or entry.get("state") or "").lower()
        downloading = any(s in status for s in ("download", "queued", "assess", "pull", "pending"))
        percs = [v for v in _collect_num_fields(entry, ("progress", "percent")) if 0.0 <= v <= 100.0]
        sizes = [v for v in _collect_num_fields(entry, ("size", "bytes", "total", "length")) if v > 1_000_000]
        if percs:
            percent = max(percs)
        if sizes:
            total = max(sizes)
        if not downloading:
            if percent is not None and percent < 99.9:
                downloading = True
            elif total and downloaded is not None and downloaded < total * 0.995:
                downloading = True
        state = "downloading" if downloading else "ready"
    # No entry in `models list`: disk bytes alone cannot prove an active download -> "unknown"

    if percent is None and total and downloaded is not None and total > 0:
        percent = min(100.0, 100.0 * downloaded / total)
    return {"state": state, "downloaded": downloaded, "total": total, "percent": percent}


def download_state(model_ref: str) -> str | None:
    """Thin wrapper over download_progress: 'downloading' | 'ready' | None (unknown)."""
    st = download_progress(model_ref)["state"]
    return None if st == "unknown" else st


def models_inventory() -> list[dict[str, Any]]:
    """
    Installed models with on-disk sizes and load state (single disk scan):
      [{"id", "loaded", "state": loaded|downloading|ready|unknown, "downloaded": bytes, "total": bytes|None}]
    """
    root = magnitude_models_dir()
    disk_files: list[tuple[str, int]] = []
    if root.is_dir():
        try:
            for p in root.rglob("*"):
                if p.is_file():
                    try:
                        disk_files.append((p.name.lower(), p.stat().st_size))
                    except OSError:
                        continue
        except OSError:
            pass

    inv: list[dict[str, Any]] = []
    for m in cli_models():
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or m.get("modelId") or m.get("name") or "")
        if not mid:
            continue
        segs = _ref_segments(mid)
        downloaded = sum(sz for name, sz in disk_files if any(s in name for s in segs))
        sizes = [v for v in _collect_num_fields(m, ("size", "bytes", "total", "length")) if v > 1_000_000]
        total = max(sizes) if sizes else None
        status = str(m.get("status") or m.get("state") or "").lower()
        loaded = _entry_is_loaded(m)
        if loaded:
            state = "loaded"
        elif any(s in status for s in ("download", "queued", "assess", "pull", "pending")):
            state = "downloading"
        elif downloaded and total and downloaded < total * 0.995:
            state = "downloading"
        elif downloaded or total:
            state = "ready"
        else:
            state = "unknown"
        inv.append(
            {
                "id": mid,
                "loaded": loaded,
                "state": state,
                "downloaded": downloaded or None,
                "total": total,
            }
        )
    return inv


def set_idle_timeout(minutes: int) -> None:
    cfg_path = magnitude_config_file()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {}
    except (ValueError, OSError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data["modelIdleTimeoutMinutes"] = minutes
    tmp = cfg_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, cfg_path)


def _parse_num(raw: str) -> float | None:
    s = raw.strip()
    if NUM_RE.match(s):
        return float(s)
    return None


def query_nvidia() -> dict[str, Any] | None:
    """Query GPU metrics safely; handles `[N/A]` / `[Not Supported]` without crashing."""
    if not shutil.which("nvidia-smi"):
        return None
    res = run_cmd(
        [
            "nvidia-smi",
            "--query-gpu=name,memory.used,memory.total,temperature.gpu,utilization.gpu,power.draw",
            "--format=csv,noheader,nounits",
        ]
    )
    if res.returncode != 0 or not res.stdout.strip():
        return None
    lines = [ln.strip() for ln in res.stdout.strip().splitlines() if ln.strip()]
    if not lines:
        return None
    # Prefer a discrete NVIDIA RTX/GeForce/Quadro/Tesla line if multiple GPUs are listed
    chosen = lines[0]
    for ln in lines:
        if any(tag in ln for tag in ("RTX", "GeForce", "Quadro", "Tesla", "A100", "H100")):
            chosen = ln
            break
    parts = [p.strip() for p in chosen.split(",")]
    if len(parts) < 5:
        return None

    used_f = _parse_num(parts[1])
    total_f = _parse_num(parts[2])
    temp_f = _parse_num(parts[3])
    util_f = _parse_num(parts[4])
    power_f = _parse_num(parts[5]) if len(parts) > 5 else None

    vram_free_gb = (
        round((total_f - used_f) / 1024.0, 2) if (used_f is not None and total_f is not None) else None
    )
    return {
        "name": parts[0],
        "vram_used_mib": int(used_f) if used_f is not None else None,
        "vram_total_mib": int(total_f) if total_f is not None else None,
        "vram_free_gb": vram_free_gb,
        "temp_c": int(temp_f) if temp_f is not None else None,
        "util_pct": int(util_f) if util_f is not None else None,
        "power_w": round(power_f, 1) if power_f is not None else None,
    }
