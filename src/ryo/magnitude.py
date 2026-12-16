"""Magnitude inference engine client and NVIDIA GPU telemetry."""
from __future__ import annotations

import json
import os
import shutil
import urllib.error
import urllib.request
from typing import Any

from ryo import systemd
from ryo.config import SVC_MAGNITUDE, err, find_bin, info, magnitude_config_file, run_cmd


def mag_bin() -> str:
    b = find_bin("magnitude")
    if not b:
        err("Команда `magnitude` не найдена. Установи через install.sh или https://magnitude.dev/install.sh")
        raise SystemExit(1)
    return b


def ensure_running(cfg: dict[str, Any]) -> None:
    if not systemd.is_active(SVC_MAGNITUDE):
        info("Запускаю фоновый сервис Magnitude...")
        systemd.start(SVC_MAGNITUDE)
    if not systemd.wait_for_port("127.0.0.1", 10100, timeout_s=25.0):
        err("Magnitude не ответил на порту 10100. Проверь: ryo logs magnitude")
        raise SystemExit(1)


def api_models(cfg: dict[str, Any]) -> list[str]:
    base = cfg["general"]["magnitude_url"].rstrip("/")
    try:
        with urllib.request.urlopen(f"{base}/models", timeout=3.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        items = data.get("data", []) if isinstance(data, dict) else []
        return [str(item["id"]) for item in items if isinstance(item, dict) and item.get("id")]
    except (OSError, ValueError, urllib.error.URLError):
        return []


def cli_models() -> list[dict[str, Any]]:
    res = run_cmd([mag_bin(), "models", "list", "--json"])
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


def is_model_loaded(model_id: str) -> bool:
    for m in cli_models():
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or m.get("modelId") or m.get("name") or "")
        if mid != model_id:
            continue
        status = str(m.get("status") or m.get("state") or "").lower()
        if m.get("loaded") is True or m.get("active") is True or status in ("loaded", "running", "active", "ready"):
            return True
    st = run_cmd([mag_bin(), "status"])
    return st.returncode == 0 and model_id in st.stdout and "loaded" in st.stdout.lower()


def loaded_model_name() -> str | None:
    """Return the currently loaded model ID if one is loaded in Magnitude, else None."""
    for m in cli_models():
        if not isinstance(m, dict):
            continue
        status = str(m.get("status") or m.get("state") or "").lower()
        if m.get("loaded") is True or m.get("active") is True or status in ("loaded", "running", "active", "ready"):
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


def stop_model() -> None:
    if systemd.is_active(SVC_MAGNITUDE) and systemd.port_open("127.0.0.1", 10100):
        run_cmd([mag_bin(), "models", "stop"])


def set_idle_timeout(minutes: int) -> None:
    cfg_path = magnitude_config_file()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    data["modelIdleTimeoutMinutes"] = minutes
    tmp = cfg_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, cfg_path)


def query_nvidia() -> dict[str, Any] | None:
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
    parts = [p.strip() for p in res.stdout.strip().splitlines()[0].split(",")]
    if len(parts) < 5:
        return None
    used_mib = int(float(parts[1]))
    total_mib = int(float(parts[2]))
    return {
        "name": parts[0],
        "vram_used_mib": used_mib,
        "vram_total_mib": total_mib,
        "vram_free_gb": round((total_mib - used_mib) / 1024.0, 2),
        "temp_c": int(float(parts[3])),
        "util_pct": int(float(parts[4])),
        "power_w": parts[5] if len(parts) > 5 else None,
    }
