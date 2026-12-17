"""Magnitude inference engine client and resilient NVIDIA GPU telemetry."""
from __future__ import annotations

import json
import os
import re
import shutil
import urllib.error
import urllib.request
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


def download_state(model_ref: str) -> str | None:
    """
    Best-effort download state for *model_ref* from `magnitude models list --json`:
      'downloading' | 'ready' | None (unknown / not found in the list).
    """
    low_ref = model_ref.lower()
    for m in cli_models():
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or m.get("modelId") or m.get("name") or "")
        if not mid or (low_ref not in mid.lower() and mid.lower() not in low_ref):
            continue
        status = str(m.get("status") or m.get("state") or "").lower()
        if any(s in status for s in ("download", "queued", "assess", "pull", "pending")):
            return "downloading"
        for k, v in m.items():
            if "progress" in str(k).lower() and isinstance(v, (int, float)) and v < 100:
                return "downloading"
        return "ready"
    return None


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
