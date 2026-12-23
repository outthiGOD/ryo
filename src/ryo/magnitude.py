"""Magnitude inference engine client and resilient NVIDIA GPU telemetry."""
from __future__ import annotations

import json
import re
import shutil
import stat
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from ryo import systemd
from ryo.config import (
    SVC_MAGNITUDE,
    _write_private,
    err,
    find_bin,
    info,
    magnitude_config_file,
    magnitude_endpoint,
    require_local_engine,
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
    require_local_engine()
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
        if not isinstance(items, list):
            return []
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


def residency(entry):
    acquisition = entry.get("acquisitionState")
    state = acquisition.get("residencyState") if isinstance(acquisition, dict) else None
    tag = state.get("_tag") if isinstance(state, dict) else None
    # Ready inside residencyState means the model is already in memory.
    return "Loaded" if tag == "Ready" else tag


def model_residency(model_id):
    for entry in cli_models():
        if isinstance(entry, dict) and (entry.get("modelId") or entry.get("id")) == model_id:
            return residency(entry)
    return None


def _entry_is_loaded(entry: dict[str, Any]) -> bool:
    if stage := residency(entry):
        return stage == "Loaded"
    if entry.get("loaded") is True or entry.get("active") is True:
        return True
    status = str(entry.get("status") or entry.get("state") or "").strip().lower()
    if status == "ready" and (entry.get("loaded") is False or entry.get("active") is False):
        return False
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
    if a_ids and not hint:
        return a_ids[0]
    if hint in a_ids:
        return hint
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
    if _HF_RE.fullmatch(hint):
        matches = [mid for mid in all_ids if _entry_matches(hint, mid)]
        if len(matches) > 1:
            raise ValueError(f"Несколько файлов соответствуют {hint}. Укажи точный ID из ryo models list.")
        return matches[0] if matches else None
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
        result = run_cmd([b, "models", "stop"])
        if result.returncode:
            detail = (result.stderr or result.stdout or "").strip()
            raise ValueError(f"Не удалось выгрузить модель Magnitude: {detail}")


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


_SHARD_RE = re.compile(r"-\d{5}-of-\d{5}(?=\.|$)")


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


_HF_RE = re.compile(r"([\w.-]+/[\w.-]+)(?::([\w.-]+))?")


def _entry_matches(model_ref: str, mid: str) -> bool:
    mid_low = mid.lower()
    ref = model_ref.lower()
    if ref == mid_low:
        return True
    if ref.startswith(("hf:", "local:")):
        return False
    if match := _HF_RE.fullmatch(ref):
        repo, quant = match.groups()
        if not mid_low.startswith(f"hf:{repo}/"):
            return False
        filename = mid_low.rsplit("/", 1)[-1]
        return not quant or bool(re.search(rf"(?:^|[.-]){re.escape(quant)}(?:[.-]|$)", filename))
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


_DONE_RE = re.compile(r"\b(?:completed?|ready|done|finished|available|loaded|cached|up to date)\b")
_BUSY_RE = re.compile(r"\b(?:downloading|queued|assess(?:ing)?|pulling|pending|in[ -]progress|fetching)\b")
_UNREADY_RE = re.compile(
    r"\b(?:unavailable|failed|cancelled|canceled|not (?:ready|available|downloaded|complete))\b"
)

_UNIT_MULT = {
    "b": 1.0,
    "kb": 1024.0,
    "mb": 1024.0**2,
    "gb": 1024.0**3,
    "tb": 1024.0**4,
    "kib": 1024.0,
    "mib": 1024.0**2,
    "gib": 1024.0**3,
    "tib": 1024.0**4,
}
_PAIR_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(B|KB|MB|GB|TB|KiB|MiB|GiB|TiB)\s*/\s*(\d+(?:\.\d+)?)\s*(B|KB|MB|GB|TB|KiB|MiB|GiB|TiB)",
    re.IGNORECASE,
)
_PCT_RE = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*%")


def _state_from_signals(status: str, percent: float | None = None) -> str | None:
    """
    Resolve download state from explicit signals ONLY (status text, then percent field).
    Never from on-disk size math: a model's companion files (vision projector, drafter)
    have different filenames and would keep the ratio below 100% forever.
    Active transfers take precedence over completion messages for individual files.
    """
    s = (status or "").lower()
    if _BUSY_RE.search(s):
        return "downloading"
    if _UNREADY_RE.search(s):
        return "unknown"
    if percent is not None and percent < 100.0:
        return "downloading"
    if re.search(r"\bincomplete\b", s):
        return "unknown"
    if _DONE_RE.search(s):
        return "ready"
    return None


def _show_progress(model_ref: str) -> dict[str, Any]:
    """
    Parse live progress from `magnitude models show <ref>` (the CLI's own progress command):
      {"downloaded": bytes|None, "total": bytes|None, "percent": float|None, "state": str|None}
    Sums 'X / Y unit' pairs across files (shards + projector + drafter) and takes max percent.
    """
    b = find_bin("magnitude")
    if not b:
        return {}
    res = run_cmd([b, "models", "show", model_ref], timeout=15)
    text = ((res.stdout or "") + (res.stderr or "")).strip()
    if res.returncode != 0 or not text:
        return {}
    out: dict[str, Any] = {}
    pairs = _PAIR_RE.findall(text)
    pcts = [float(p) for p in _PCT_RE.findall(text) if float(p) <= 100.0]
    if pairs:
        dl = sum(float(a) * _UNIT_MULT.get(u.lower(), 1.0) for a, u, _b, _u2 in pairs)
        total = sum(float(bb) * _UNIT_MULT.get(u2.lower(), 1.0) for _a, _u, bb, u2 in pairs)
        if total > 0:
            out["downloaded"] = dl
            out["total"] = total
            out["percent"] = min(100.0, 100.0 * dl / total)
    elif pcts:
        out["percent"] = max(pcts)
    # For the state signal the *minimum* file percent matters: one unfinished file = not done
    st = _state_from_signals(text, min(pcts) if pcts else out.get("percent"))
    if st:
        out["state"] = st
    return out


def acquisition_progress(entry):
    """Magnitude CLI 0.3.50 reports background transfers separately from model readiness."""
    acquisition = entry.get("acquisitionState")
    if not isinstance(acquisition, dict):
        return None
    if acquisition.get("_tag") == "Installed":
        install = acquisition.get("installation")
        size = install.get("installedBytes") if isinstance(install, dict) else None
        return {"state": "ready", "downloaded": size, "total": size, "percent": 100.0}
    if acquisition.get("_tag") != "Installing":
        return None
    progress = acquisition.get("progress")
    if not isinstance(progress, dict):
        progress = {}
    done, total = progress.get("completedBytes"), progress.get("totalBytes")
    done = done if isinstance(done, int) and done >= 0 else None
    total = total if isinstance(total, int) and total > 0 else None
    percent = min(100.0, 100.0 * done / total) if done is not None and total else None
    return {"state": "downloading", "downloaded": done, "total": total, "percent": percent}


def download_progress(model_ref: str) -> dict[str, Any]:
    """
    Best-effort download progress for *model_ref*:
      {"state": "downloading"|"ready"|"unknown", "downloaded": bytes|None,
       "total": bytes|None, "percent": float|None}
    Priority for state: `models show` text -> `models list` status -> percent field.
    Disk bytes are display-only and NEVER decide the state (companion files break ratios).
    """
    entry: dict[str, Any] | None = None
    for m in cli_models():
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or m.get("modelId") or m.get("name") or "")
        if mid and _entry_matches(model_ref, mid):
            entry = m
            break

    if entry is not None and (transfer := acquisition_progress(entry)):
        return transfer
    show = _show_progress(model_ref)

    percent: float | None = show.get("percent")
    if percent is None and entry is not None:
        percs = [v for v in _collect_num_fields(entry, ("progress", "percent")) if 0.0 <= v <= 100.0]
        if percs:
            percent = max(percs)

    total: float | None = show.get("total")
    if total is None and entry is not None:
        sizes = [v for v in _collect_num_fields(entry, ("size", "bytes", "total", "length")) if v > 1_000_000]
        if sizes:
            total = max(sizes)

    downloaded: float | None = show.get("downloaded")
    if downloaded is None:
        downloaded = _disk_downloaded_bytes(model_ref)

    status = str(entry.get("status") or entry.get("state") or "") if entry is not None else ""
    state = show.get("state") or _state_from_signals(status, percent)
    if state is None:
        # A catalog row or a partial file is not proof of installation. Older
        # releases may instead confirm readiness with an exact status/load flag.
        ready = entry is not None and (
            entry.get("loaded") is True or entry.get("active") is True
            or status.strip().lower() in {"installed", "downloaded", "running", "active"}
        )
        state = "ready" if ready else "unknown"

    if percent is None and total and downloaded is not None and total > 0:
        percent = min(100.0, 100.0 * downloaded / total)
    return {"state": state, "downloaded": downloaded, "total": total, "percent": percent}


def download_state(model_ref: str) -> str | None:
    """Thin wrapper over download_progress: 'downloading' | 'ready' | None (unknown)."""
    st = download_progress(model_ref)["state"]
    return None if st == "unknown" else st


def _inventory_disk_sizes(by_segment: dict[str, set[str]]) -> dict[str, int]:
    """Match filename substrings against all fallback models in one traversal."""
    if not by_segment:
        return {}
    lengths = sorted({len(segment) for segment in by_segment})
    sizes: dict[str, int] = {}
    try:
        for path in magnitude_models_dir().rglob("*"):
            name = path.name.lower()
            # A file may match several segments of one model, or several models.
            matches: set[str] = set()
            for width in lengths:
                if width > len(name):
                    break
                for start in range(len(name) - width + 1):
                    if ids := by_segment.get(name[start:start + width]):
                        matches.update(ids)
            if not matches:
                continue
            try:
                details = path.stat()
            except OSError:
                continue
            if stat.S_ISREG(details.st_mode):
                for mid in matches:
                    sizes[mid] = sizes.get(mid, 0) + details.st_size
    except OSError:
        pass
    return sizes


def models_inventory() -> list[dict[str, Any]]:
    """
    Installed models with on-disk sizes and load state (single disk scan):
      [{"id", "loaded", "state": loaded|downloading|ready|unknown, "downloaded": bytes, "total": bytes|None}]
    """
    entries = []
    by_segment: dict[str, set[str]] = {}
    for m in cli_models():
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or m.get("modelId") or m.get("name") or "")
        if not mid:
            continue
        transfer = acquisition_progress(m)
        entries.append((m, mid, transfer))
        if not transfer:
            for segment in _ref_segments(mid):
                by_segment.setdefault(segment, set()).add(mid)

    disk_sizes = _inventory_disk_sizes(by_segment)
    inv: list[dict[str, Any]] = []
    for m, mid, transfer in entries:
        if transfer:
            loaded = _entry_is_loaded(m)
            inv.append({"id": mid, "loaded": loaded, "state": "loaded" if loaded else transfer["state"],
                        "downloaded": transfer["downloaded"], "total": transfer["total"]})
            continue
        downloaded = disk_sizes.get(mid)
        sizes = [v for v in _collect_num_fields(m, ("size", "bytes", "total", "length")) if v > 1_000_000]
        total = max(sizes) if sizes else None
        status = str(m.get("status") or m.get("state") or "").lower()
        loaded = _entry_is_loaded(m)
        percs = [v for v in _collect_num_fields(m, ("progress", "percent")) if 0.0 <= v <= 100.0]
        sig = _state_from_signals(status, max(percs) if percs else None)
        if loaded:
            state = "loaded"
        elif sig:
            state = sig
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
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    except ValueError as exc:
        raise ValueError(f"Некорректный JSON в {cfg_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{cfg_path} должен содержать JSON-объект.")
    data["modelIdleTimeoutMinutes"] = minutes
    _write_private(cfg_path, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode())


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
        ], timeout=3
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
