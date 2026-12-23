"""Comparable streaming measurements for OpenAI-compatible local engines."""
from __future__ import annotations

import json
import threading
import time
import urllib.request

from ryo import basalt, config, magnitude

BENCH_PROMPT = (
    "Explain in clear technical detail how Linux systemd user units, cgroups v2, "
    "and NVIDIA GPU memory allocation interact on Arch Linux. Be concise (around 180 words)."
)


def measure(base, model_id, effort, limit=256):
    payload = {
        "model": model_id,
        "messages": [{"role": "user", "content": BENCH_PROMPT}],
        "max_tokens": limit, "temperature": 0.2, "stream": True,
        "stream_options": {"include_usage": True}, "reasoning_effort": effort,
    }
    req = urllib.request.Request(f"{base}/chat/completions", data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    first = tokens = None
    finished = False
    start = time.perf_counter()
    with urllib.request.urlopen(req, timeout=180) as resp:
        for raw in resp:
            line = raw.decode("utf-8").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                finished = True
                break
            obj = json.loads(data)
            if not isinstance(obj, dict) or obj.get("error"):
                raise ValueError(f"{model_id}: ошибка в потоке генерации")
            usage = obj.get("usage") or {}
            if isinstance(usage, dict) and isinstance(usage.get("completion_tokens"), int):
                tokens = usage["completion_tokens"]
            for choice in obj.get("choices") or []:
                delta = choice.get("delta") or {}
                if first is None and (delta.get("content") or delta.get("reasoning_content")):
                    first = time.perf_counter()
                if choice.get("finish_reason"):
                    finished = True
    end = time.perf_counter()
    if not finished or first is None:
        raise ValueError(f"{model_id}: поток прерван или ответ пуст")
    speed = (tokens - 1) / (end - first) if tokens and tokens > 1 and end > first else None
    return {"ttft": first - start, "seconds": end - start, "tokens": tokens, "tps": speed}


def sample(base, model_id, effort):
    done = threading.Event()
    points = []

    def monitor():
        while not done.is_set():
            gpu = magnitude.query_nvidia() or {}
            ram = config.system_resources()
            used = None
            if ram["ram_total_gb"] is not None and ram["ram_avail_gb"] is not None:
                used = ram["ram_total_gb"] - ram["ram_avail_gb"]
            points.append((gpu.get("vram_used_mib"), gpu.get("power_w"), used))
            done.wait(0.5)

    worker = threading.Thread(target=monitor, daemon=True)
    worker.start()
    try:
        result = measure(base, model_id, effort)
    finally:
        done.set()
        worker.join(timeout=4)
    power = [p for _, p, _ in points if p is not None]
    result["vram"] = max((v for v, _, _ in points if v is not None), default=None)
    result["ram"] = max((r for _, _, r in points if r is not None), default=None)
    result["watts"] = sum(power) / len(power) if power else None
    result["wh"] = result["watts"] * result["seconds"] / 3600 if power else None
    return result


def table(rows):
    print("Движок       TTFT с    ток/с   VRAM MiB   RAM GiB   GPU Вт    ~Вт·ч   Модель")
    for name, model, data in rows:
        values = []
        for key in ("ttft", "tps", "vram", "ram", "watts", "wh"):
            number = data[key]
            values.append("—" if number is None else f"{number:.3f}" if key == "wh" else f"{number:.2f}")
        print(f"{name:<10}" + "".join(f"{v:>9}" for v in values) + f"   {model}")
    print("Пики памяти всей системы, средняя мощность и оценка энергии GPU. "
          "Без usage скорость не вычисляется.")


def run_benchmark(cfg, model_hint=None):
    config.require_local_engine()
    if basalt.selected():
        if not basalt.ready():
            raise ValueError("Сначала запусти Basalt: ryo start")
        table([("basalt", basalt.MODEL, sample(basalt.BASE, basalt.MODEL, "none"))])
    else:
        magnitude.ensure_running(cfg)
        model_id = magnitude.resolve_model_id(cfg, model_hint or config.load_state().get("active_model"))
        if not model_id:
            raise ValueError("Нет моделей Magnitude. Используй ryo pull.")
        table([("magnitude", model_id, sample(config.magnitude_endpoint(cfg)[2], model_id, "off"))])
    return 0
