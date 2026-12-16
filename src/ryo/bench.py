"""Quick local TTFT & decode speed benchmark against Magnitude's OpenAI-compatible API."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any

from ryo import magnitude
from ryo.config import C_BOLD, C_GREEN, C_RESET, err, info, load_state, ok

BENCH_PROMPT = (
    "Explain in clear technical detail how Linux systemd user units, cgroups v2, "
    "and NVIDIA GPU memory allocation interact on Arch Linux. Be concise (around 180 words)."
)


def run_benchmark(cfg: dict[str, Any], model_hint: str | None = None) -> int:
    magnitude.ensure_running(cfg)
    state = load_state()
    model_id = magnitude.resolve_model_id(cfg, model_hint or state.get("active_model"))
    if not model_id:
        err("Нет доступных моделей в Magnitude. Сначала скачай модель через `ryo pull`.")
        return 1

    base = cfg["general"]["magnitude_url"].rstrip("/")
    url = f"{base}/chat/completions"
    payload = {
        "model": model_id,
        "messages": [{"role": "user", "content": BENCH_PROMPT}],
        "max_tokens": 256,
        "temperature": 0.2,
        "stream": True,
        "stream_options": {"include_usage": True},
        "reasoning_effort": "off",
        "chat_template_kwargs": {"enable_thinking": False, "reasoning_effort": "off"},
    }
    info(f"Бенчмарк модели {C_BOLD}{model_id}{C_RESET} (256 токенов, streaming)...")
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    t0 = time.perf_counter()
    first_token_at: float | None = None
    chunks = 0
    completion_tokens: int | None = None
    prompt_tokens: int | None = None

    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            for raw_line in resp:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except ValueError:
                    continue
                if obj.get("usage"):
                    u = obj["usage"]
                    completion_tokens = u.get("completion_tokens") or completion_tokens
                    prompt_tokens = u.get("prompt_tokens") or prompt_tokens
                choices = obj.get("choices") or []
                if choices:
                    delta = (choices[0] or {}).get("delta") or {}
                    if delta.get("content") or delta.get("reasoning_content"):
                        if first_token_at is None:
                            first_token_at = time.perf_counter()
                        chunks += 1
    except (OSError, urllib.error.URLError) as exc:
        err(f"Ошибка запроса к Magnitude: {exc}")
        return 1

    t1 = time.perf_counter()
    total_s = t1 - t0
    ttft_s = (first_token_at - t0) if first_token_at else total_s
    gen_s = max(0.001, t1 - (first_token_at or t0))
    toks = completion_tokens if completion_tokens else chunks
    tps = toks / gen_s

    gpu = magnitude.query_nvidia()
    ok(f"Результат для {C_BOLD}{model_id}{C_RESET}:")
    print(f"  TTFT (первый токен) : {ttft_s:.2f} s")
    print(f"  Decode скорость     : {C_GREEN}{C_BOLD}{tps:.1f} tok/s{C_RESET} ({toks} tok за {gen_s:.2f} s)")
    if prompt_tokens:
        print(f"  Prompt tokens       : {prompt_tokens}")
    if gpu:
        print(
            f"  RTX 5070 сейчас     : {gpu['vram_used_mib']}/{gpu['vram_total_mib']} MiB "
            f"(свободно {gpu['vram_free_gb']:.1f} GB), {gpu['temp_c']}°C"
        )
    return 0
