"""Command-line interface for `ryo`."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from ryo import __version__, audit, bench, freehand, guard, magnitude, notify, systemd
from ryo.config import (
    C_BOLD,
    C_DIM,
    C_GREEN,
    C_RED,
    C_RESET,
    SVC_COMFYUI,
    SVC_FREEHAND,
    SVC_MAGNITUDE,
    audit_log_file,
    err,
    extra_rules_file,
    find_bin,
    freehand_config_file,
    freehand_url_file,
    info,
    load_config,
    load_state,
    ok,
    parse_context_tokens,
    presets_file,
    run_cmd,
    save_state,
    warn,
)


def open_url(url: str, *, app_mode: bool = False) -> None:
    if app_mode:
        for browser in ("brave", "chromium", "google-chrome-stable", "google-chrome", "vivaldi-stable"):
            b = shutil.which(browser)
            if b:
                subprocess.Popen(
                    [b, f"--app={url}"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                return
    opener = shutil.which("xdg-open")
    if opener:
        subprocess.Popen(
            [opener, url],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    else:
        print(f"Открой в браузере: {url}")


def pick_item(items: list[str], prompt: str, *, dmenu: bool = False) -> str | None:
    if not items:
        return None
    if len(items) == 1 and not dmenu:
        return items[0]

    if dmenu:
        for launcher, l_args in (
            ("wofi", ["--dmenu", "--prompt", prompt]),
            ("fuzzel", ["--dmenu", "--prompt", f"{prompt}: "]),
            ("rofi", ["-dmenu", "-p", prompt]),
        ):
            b = shutil.which(launcher)
            if b:
                proc = subprocess.run([b, *l_args], input="\n".join(items) + "\n", text=True, capture_output=True)
                return proc.stdout.strip() or None

    fzf = shutil.which("fzf")
    if fzf and sys.stdin.isatty():
        proc = subprocess.run(
            [fzf, "--height=45%", "--reverse", "--prompt", f"{prompt} > "],
            input="\n".join(items) + "\n",
            text=True,
            capture_output=True,
        )
        return proc.stdout.strip() or None

    print(f"\n{C_BOLD}{prompt}:{C_RESET}")
    for idx, item in enumerate(items, 1):
        print(f"  {idx}) {item}")
    try:
        raw = input("Выбери номер (Enter = отмена): ").strip()
    except (EOFError, KeyboardInterrupt):
        return None
    if not raw.isdigit():
        return None
    n = int(raw)
    return items[n - 1] if 1 <= n <= len(items) else None


def stop_comfy_if_running() -> None:
    if systemd.is_active(SVC_COMFYUI):
        info("Останавливаю ComfyUI, чтобы освободить 12 GB VRAM под LLM...")
        systemd.stop(SVC_COMFYUI)
        time.sleep(1.5)


# ---------------------------------------------------------------------------
# Subcommands
# ---------------------------------------------------------------------------

def apply_preset(cfg: dict[str, Any], preset_name: str, *, load_model: bool = True) -> None:
    presets = cfg.get("presets", {})
    if preset_name not in presets:
        err(f"Пресет '{preset_name}' не найден. Доступные: {', '.join(presets.keys())}")
        raise SystemExit(1)

    preset = presets[preset_name]
    stop_comfy_if_running()
    magnitude.ensure_running(cfg)

    vram_reserve = str(preset.get("vram_reserve", cfg["general"].get("default_vram_reserve", "2G")))
    run_cmd([magnitude.mag_bin(), "memory", "set", "--vram-reserve", vram_reserve])

    model_id = magnitude.resolve_model_id(cfg, preset.get("model_match"))
    if model_id:
        ctx = str(preset.get("context", "128k"))
        run_cmd([magnitude.mag_bin(), "models", "context", model_id, ctx])
        drafter = preset.get("drafter")
        if drafter:
            run_cmd([magnitude.mag_bin(), "models", "drafter", model_id, str(drafter)])
        if load_model:
            info(f"Загружаю модель {C_BOLD}{model_id}{C_RESET} (контекст {ctx}, резерв VRAM {vram_reserve})...")
            res = run_cmd([magnitude.mag_bin(), "models", "load", model_id], capture=False)
            if res.returncode != 0:
                warn("`magnitude models load` вернул ненулевой код — проверь `ryo status`.")
    else:
        warn(
            f"Модель по шаблону '{preset.get('model_match')}' не найдена в Magnitude.\n"
            f"Скачай её командой: ryo pull {preset.get('hf_repo')}"
        )

    freehand.sync_preset(cfg, preset, model_id)
    state = load_state()
    state["active_preset"] = preset_name
    if model_id:
        state["active_model"] = model_id
    save_state(state)

    summary = (
        f"Пресет {preset_name} активен "
        f"(effort={preset.get('reasoning_effort')}, temp={preset.get('temperature')}, "
        f"ctx={preset.get('context')}, vram={vram_reserve})"
    )
    ok(summary)
    notify.send("ryo — пресет обновлён", summary)


def cmd_open(cfg: dict[str, Any], args: list[str]) -> int:
    stop_comfy_if_running()
    magnitude.ensure_running(cfg)
    state = load_state()
    preset_name = state.get("active_preset") or cfg["general"].get("default_preset", "agent")
    preset = cfg["presets"].get(preset_name, next(iter(cfg["presets"].values())))

    model_id = state.get("active_model") or magnitude.resolve_model_id(cfg, preset.get("model_match"))
    if model_id and not magnitude.is_model_loaded(model_id):
        info(f"Поднимаю модель {C_BOLD}{model_id}{C_RESET}...")
        run_cmd([magnitude.mag_bin(), "models", "load", model_id], capture=False)

    freehand.sync_preset(cfg, preset, model_id)
    url = freehand.ensure_web_running(cfg)
    app_mode = bool(cfg["general"].get("browser_app_mode", True)) and "--tab" not in args
    ok(f"FreeHand Web готов: {url}")
    if "--no-open" not in args:
        open_url(url, app_mode=app_mode)
    return 0


def cmd_menu(cfg: dict[str, Any], args: list[str]) -> int:
    use_dmenu = "--dmenu" in args or not sys.stdin.isatty()
    actions = [
        "1. Открыть FreeHand Web (чат + агент)",
        "2. Переключить пресет (agent / deep / chat / fast)",
        "3. Выбрать / запустить модель",
        "4. Запустить ComfyUI (с авто-выгрузкой LLM)",
        "5. Выгрузить модель из VRAM (stop)",
        "6. Освободить GPU полностью (off / gaming)",
        "7. Запустить бенчмарк скорости (bench)",
        "8. Показать статус (status)",
    ]
    choice = pick_item(actions, "ryo control", dmenu=use_dmenu)
    if not choice:
        return 0
    if choice.startswith("1."):
        return cmd_open(cfg, [])
    if choice.startswith("2."):
        presets = list(cfg.get("presets", {}).keys())
        p = pick_item(presets, "Выбери пресет", dmenu=use_dmenu)
        if p:
            apply_preset(cfg, p)
        return 0
    if choice.startswith("3."):
        return cmd_start(cfg, ["--dmenu"] if use_dmenu else [])
    if choice.startswith("4."):
        return cmd_comfy(cfg, [])
    if choice.startswith("5."):
        return cmd_stop(cfg, [])
    if choice.startswith("6."):
        return cmd_off(cfg, [])
    if choice.startswith("7."):
        return bench.run_benchmark(cfg)
    if choice.startswith("8."):
        return cmd_status(cfg, [])
    return 0


def cmd_start(cfg: dict[str, Any], args: list[str]) -> int:
    stop_comfy_if_running()
    magnitude.ensure_running(cfg)
    use_dmenu = "--dmenu" in args
    positional = [a for a in args if not a.startswith("-")]

    if positional:
        target = magnitude.resolve_model_id(cfg, positional[0]) or positional[0]
    else:
        ids = magnitude.api_models(cfg)
        if not ids:
            err("В Magnitude нет скачанных моделей. Скачай: ryo pull AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF:AD-IQ3_S")
            return 1
        target = pick_item(ids, "Выбери модель для запуска", dmenu=use_dmenu)
        if not target:
            return 0

    state = load_state()
    preset_name = state.get("active_preset") or cfg["general"].get("default_preset", "agent")
    preset = cfg["presets"].get(preset_name, {})

    vram_reserve = str(preset.get("vram_reserve", cfg["general"].get("default_vram_reserve", "2G")))
    run_cmd([magnitude.mag_bin(), "memory", "set", "--vram-reserve", vram_reserve])
    info(f"Загружаю модель {C_BOLD}{target}{C_RESET}...")
    res = run_cmd([magnitude.mag_bin(), "models", "load", target], capture=False)
    if res.returncode != 0:
        return res.returncode

    freehand.sync_preset(cfg, preset, target)
    state["active_model"] = target
    save_state(state)
    ok(f"Модель активна и прописана в FreeHand: {target}")
    notify.send("ryo — модель загружена", target)
    return 0


def cmd_stop(_cfg: dict[str, Any], _args: list[str]) -> int:
    info("Выгружаю LLM-модель из VRAM...")
    magnitude.stop_model()
    ok("Модель выгружена (сервис Magnitude продолжает ждать в фоне).")
    notify.send("ryo — VRAM освобождена", "LLM-модель выгружена из видеопамяти.")
    return 0


def cmd_pull(cfg: dict[str, Any], args: list[str]) -> int:
    if not args:
        err("Укажи модель с Hugging Face, например:\n  ryo pull AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF:AD-IQ3_S")
        return 1
    magnitude.ensure_running(cfg)
    ref = args[0]
    info(f"Проверяю совместимость {ref} с RTX 5070...")
    run_cmd([magnitude.mag_bin(), "models", "show", ref], capture=False)
    info(f"Скачиваю {ref}...")
    res = run_cmd([magnitude.mag_bin(), "models", "pull", ref], capture=False)
    if res.returncode == 0:
        notify.send("ryo — модель скачана", ref)
    return res.returncode


def cmd_preset(cfg: dict[str, Any], args: list[str]) -> int:
    presets = cfg.get("presets", {})
    state = load_state()
    active = state.get("active_preset") or cfg["general"].get("default_preset", "agent")

    if not args or args[0] == "list":
        print(f"\n{C_BOLD}Доступные пресеты ({presets_file()}):{C_RESET}")
        for name, p in presets.items():
            mark = f"{C_GREEN}●{C_RESET}" if name == active else f"{C_DIM}○{C_RESET}"
            print(
                f"  {mark} {C_BOLD}{name:<10}{C_RESET} "
                f"ctx={p.get('context','?'):<5} effort={p.get('reasoning_effort','?'):<5} "
                f"temp={p.get('temperature','?')}  {C_DIM}— {p.get('description','')}{C_RESET}"
            )
        print()
        return 0

    if args[0] == "edit":
        editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "nano"
        return subprocess.call([editor, str(presets_file())])

    apply_preset(cfg, args[0], load_model="--no-load" not in args)
    return 0


def cmd_set(cfg: dict[str, Any], args: list[str]) -> int:
    if len(args) < 2:
        print(
            "Использование:\n"
            "  ryo set vram <1.5G|2G|4G>            — резерв VRAM на RTX 5070\n"
            "  ryo set ctx <64k|128k|256k|auto>     — контекст активной модели (+ compaction)\n"
            "  ryo set temp <0.0..1.5>              — температура в FreeHand\n"
            "  ryo set effort <off|low|high|xhigh>  — уровень размышления Qwen4\n"
            "  ryo set idle <минуты>                — автовыгрузка модели при простое"
        )
        return 1

    key, val = args[0].lower(), args[1]
    magnitude.ensure_running(cfg)
    state = load_state()
    model_id = state.get("active_model") or magnitude.resolve_model_id(cfg, None)

    if key == "vram":
        res = run_cmd([magnitude.mag_bin(), "memory", "set", "--vram-reserve", val], capture=False)
        if res.returncode == 0:
            ok(f"Резерв VRAM установлен: {val}")
        return res.returncode

    if key in ("ctx", "context"):
        if not model_id:
            err("Нет активной модели.")
            return 1
        res = run_cmd([magnitude.mag_bin(), "models", "context", model_id, val], capture=False)
        if res.returncode != 0:
            return res.returncode
        ctx_tokens = parse_context_tokens(val)
        if ctx_tokens:
            freehand.update_context(ctx_tokens)
        ok(f"Контекст для {model_id} установлен: {val} (FreeHand context_window и compaction синхронизированы)")
        return 0

    if key == "idle":
        try:
            minutes = int(val)
            if minutes < 1:
                raise ValueError
        except ValueError:
            err("Укажи целое число минут >= 1.")
            return 1
        magnitude.set_idle_timeout(minutes)
        systemd.restart(SVC_MAGNITUDE)
        ok(f"Автовыгрузка модели установлена на {minutes} мин (Magnitude перезапущен).")
        return 0

    if key in ("temp", "temperature", "effort"):
        with freehand.config_lock():
            fh_cfg = freehand.read_config()
            if key in ("temp", "temperature"):
                fh_cfg.setdefault("request_extra", {})["temperature"] = float(val)
                ok(f"Температура FreeHand: {val}")
            else:
                if val not in ("off", "none", "low", "high", "xhigh"):
                    err("Для Qwen4 допустимы только: off, low, high, xhigh")
                    return 1
                freehand.apply_qwen4_effort(fh_cfg, val)
                ok(f"reasoning_effort FreeHand: {val}")
            freehand.write_config(fh_cfg)
        return 0

    err(f"Неизвестный параметр: {key}")
    return 1


def cmd_comfy(cfg: dict[str, Any], args: list[str]) -> int:
    port = int(cfg["general"].get("comfyui_port", 8188))
    if args and args[0] == "stop":
        info("Останавливаю ComfyUI...")
        systemd.stop(SVC_COMFYUI)
        ok("ComfyUI остановлен, RTX 5070 полностью свободна.")
        notify.send("ryo — ComfyUI остановлен", "RTX 5070 освобождена.")
        return 0

    comfy_dir = Path(cfg["general"].get("comfyui_dir", "~/.local/share/comfyui")).expanduser()
    if not (comfy_dir / "main.py").is_file():
        err(f"ComfyUI не установлен в {comfy_dir}. Запусти install.sh (без --skip-comfy).")
        return 1

    info("Выгружаю LLM из Magnitude (арбитраж 12 GB VRAM)...")
    magnitude.stop_model()
    time.sleep(1.0)

    if not systemd.is_active(SVC_COMFYUI):
        info("Запускаю ComfyUI...")
        systemd.start(SVC_COMFYUI)

    info(f"Жду готовности ComfyUI на http://127.0.0.1:{port} ...")
    if not systemd.wait_for_port("127.0.0.1", port, timeout_s=45.0):
        err("ComfyUI не успел подняться. Проверь логи: ryo logs comfy")
        return 1

    url = f"http://127.0.0.1:{port}/"
    ok(f"ComfyUI готов: {url}")
    notify.send("ryo — ComfyUI запущен", url)
    if "--no-open" not in args:
        open_url(url, app_mode=False)
    return 0


def cmd_off(_cfg: dict[str, Any], _args: list[str]) -> int:
    info("Освобождаю RTX 5070 (выгружаю LLM + останавливаю ComfyUI)...")
    magnitude.stop_model()
    if systemd.is_active(SVC_COMFYUI):
        systemd.stop(SVC_COMFYUI)
    gpu = magnitude.query_nvidia()
    if gpu:
        msg = f"{gpu['vram_used_mib']}/{gpu['vram_total_mib']} MiB (свободно {gpu['vram_free_gb']:.1f} GB), {gpu['temp_c']}°C"
        ok(f"GPU свободна: {msg}")
        notify.send("ryo — GPU освобождена", msg)
    else:
        ok("Готово.")
    return 0


def cmd_restart(_cfg: dict[str, Any], args: list[str]) -> int:
    target = args[0] if args else "all"
    if target in ("all", "magnitude", "mag"):
        info("Перезапускаю Magnitude...")
        systemd.restart(SVC_MAGNITUDE)
        ok("Magnitude перезапущен.")
    if target in ("all", "freehand", "fh"):
        info("Перезапускаю FreeHand Web...")
        systemd.restart(SVC_FREEHAND)
        ok("FreeHand Web перезапущен.")
    if target not in ("all", "magnitude", "mag", "freehand", "fh"):
        err("Используй: ryo restart [all|magnitude|freehand]")
        return 1
    return 0


def cmd_update(cfg: dict[str, Any], _args: list[str]) -> int:
    info("Обновляю Magnitude...")
    run_cmd([magnitude.mag_bin(), "update"], capture=False)

    fh_bin = find_bin("freehand")
    if fh_bin:
        info("Обновляю Microsoft FreeHand...")
        run_cmd([fh_bin, "update"], capture=False)
        if systemd.is_active(SVC_FREEHAND):
            systemd.restart(SVC_FREEHAND)

    comfy_dir = Path(cfg["general"].get("comfyui_dir", "~/.local/share/comfyui")).expanduser()
    if (comfy_dir / ".git").is_dir():
        info("Обновляю ComfyUI...")
        run_cmd(["git", "-C", str(comfy_dir), "pull", "--ff-only"], capture=False)
        mgr = comfy_dir / "custom_nodes" / "ComfyUI-Manager"
        if (mgr / ".git").is_dir():
            run_cmd(["git", "-C", str(mgr), "pull", "--ff-only"], capture=False)
    ok("Обновление завершено.")
    return 0


def collect_status(cfg: dict[str, Any]) -> dict[str, Any]:
    state = load_state()
    gpu = magnitude.query_nvidia()
    mag_up = systemd.is_active(SVC_MAGNITUDE)
    fh_up = systemd.is_active(SVC_FREEHAND)
    comfy_up = systemd.is_active(SVC_COMFYUI)
    ufile = freehand_url_file()
    fh_url = ufile.read_text(encoding="utf-8").strip() if ufile.is_file() else None
    loaded = magnitude.loaded_model_name() if (mag_up and systemd.port_open("127.0.0.1", 10100)) else None
    models = magnitude.api_models(cfg) if (mag_up and systemd.port_open("127.0.0.1", 10100)) else []
    return {
        "version": __version__,
        "preset": state.get("active_preset", cfg["general"].get("default_preset")),
        "active_model": state.get("active_model"),
        "loaded_model": loaded,
        "available_models": models,
        "gpu": gpu,
        "services": {
            "magnitude": mag_up,
            "freehand": fh_up,
            "comfyui": comfy_up,
        },
        "freehand_url": fh_url,
        "comfyui_url": f"http://127.0.0.1:{cfg['general'].get('comfyui_port', 8188)}" if comfy_up else None,
    }


def cmd_status(cfg: dict[str, Any], args: list[str]) -> int:
    data = collect_status(cfg)

    if "--json" in args:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0

    if "--waybar" in args:
        gpu = data["gpu"]
        vram_txt = f"{gpu['vram_used_mib'] / 1024:.1f}G" if gpu else "?"
        temp_txt = f"{gpu['temp_c']}°C" if gpu else "?"
        if data["services"]["comfyui"]:
            text = f"󰏘 ComfyUI · {vram_txt}"
            css = "comfy"
            mode = "ComfyUI"
        elif data["loaded_model"]:
            short = data["loaded_model"].split("/")[-1].split(":")[0][:18]
            text = f"󰚩 {short} · {vram_txt}"
            css = "llm"
            mode = f"LLM ({data['loaded_model']})"
        elif data["services"]["magnitude"]:
            text = f"󰚩 idle · {vram_txt}"
            css = "idle"
            mode = "Idle (0 MB LLM)"
        else:
            text = "󰚩 off"
            css = "off"
            mode = "Stopped"

        tooltip_lines = [
            f"ryo v{__version__} · {mode}",
            f"Пресет: {data['preset']}",
        ]
        if gpu:
            tooltip_lines.append(
                f"GPU: {gpu['name']} ({gpu['vram_used_mib']}/{gpu['vram_total_mib']} MiB, свободно {gpu['vram_free_gb']:.1f}G, {temp_txt})"
            )
        tooltip_lines.append("ЛКМ: FreeHand · ПКМ: ryo off · СКМ: меню")
        print(json.dumps({"text": text, "tooltip": "\n".join(tooltip_lines), "class": css}, ensure_ascii=False))
        return 0

    gpu = data["gpu"]
    print(f"\n{C_BOLD}══ ryo v{__version__} status (Ryoku Linux) ══{C_RESET}")
    if gpu:
        power = f", {gpu['power_w']}W" if gpu.get("power_w") else ""
        print(
            f"  GPU        : {C_BOLD}{gpu['name']}{C_RESET} — "
            f"{gpu['vram_used_mib']}/{gpu['vram_total_mib']} MiB "
            f"(свободно {C_GREEN}{gpu['vram_free_gb']:.1f} GB{C_RESET}), "
            f"{gpu['temp_c']}°C, load {gpu['util_pct']}%{power}"
        )
    print(f"  Пресет     : {C_BOLD}{data['preset']}{C_RESET}")
    mag_s = C_GREEN + "active" + C_RESET if data["services"]["magnitude"] else C_RED + "stopped" + C_RESET
    fh_s = C_GREEN + "active" + C_RESET if data["services"]["freehand"] else C_RED + "stopped" + C_RESET
    cf_s = C_GREEN + "active" + C_RESET if data["services"]["comfyui"] else C_DIM + "stopped" + C_RESET
    print(f"  Magnitude  : {mag_s}  (127.0.0.1:10100)")
    print(f"  FreeHand   : {fh_s}  ({data['freehand_url'] or '—'})")
    print(f"  ComfyUI    : {cf_s}  (127.0.0.1:{cfg['general'].get('comfyui_port', 8188)})")

    if data["loaded_model"]:
        print(f"  В VRAM     : {C_GREEN}{C_BOLD}{data['loaded_model']}{C_RESET}")
    elif data["services"]["magnitude"]:
        print(f"  В VRAM     : {C_DIM}ничего не загружено (ожидание){C_RESET}")

    if data["available_models"]:
        print(f"\n{C_BOLD}Доступные модели:{C_RESET}")
        for mid in data["available_models"]:
            mark = f"{C_GREEN}●{C_RESET}" if mid == data["loaded_model"] else "○"
            print(f"  {mark} {mid}")
    print()
    return 0


def cmd_audit(_cfg: dict[str, Any], args: list[str]) -> int:
    blocked_only = "--blocked" in args
    limit = 30
    for idx, a in enumerate(args):
        if a in ("-n", "--limit") and idx + 1 < len(args) and args[idx + 1].isdigit():
            limit = int(args[idx + 1])
    return audit.print_audit(limit=limit, blocked_only=blocked_only)


def cmd_guard(_cfg: dict[str, Any], args: list[str]) -> int:
    if len(args) >= 2 and args[0] == "test":
        cmd = " ".join(args[1:])
        reason = guard.check_command(cmd)
        if reason:
            print(f"[BLOCKED] {reason}", file=sys.stderr)
            return 1
        print("[ALLOWED]")
        return 0
    if args and args[0] == "edit":
        editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "nano"
        extra = extra_rules_file()
        extra.parent.mkdir(parents=True, exist_ok=True)
        if not extra.exists():
            extra.write_text("# Дополнительные regex-правила блокировки (по одному на строку)\n", encoding="utf-8")
        return subprocess.call([editor, str(extra)])
    print('Использование:\n  ryo guard test "<команда>"\n  ryo guard edit   # добавить свои regex-правила')
    return 0


def cmd_logs(_cfg: dict[str, Any], args: list[str]) -> int:
    target = args[0] if args else "magnitude"
    if target == "audit":
        path = audit_log_file()
        if not path.is_file():
            info("Журнал аудита пока пуст.")
            return 0
        return subprocess.call(["tail", "-n", "40", "-f", str(path)])
    mapping = {
        "magnitude": SVC_MAGNITUDE,
        "mag": SVC_MAGNITUDE,
        "freehand": SVC_FREEHAND,
        "fh": SVC_FREEHAND,
        "comfy": SVC_COMFYUI,
        "comfyui": SVC_COMFYUI,
    }
    unit = mapping.get(target)
    if not unit:
        err(f"Неизвестный сервис '{target}'. Используй: magnitude | freehand | comfy | audit")
        return 1
    return subprocess.call(["journalctl", "--user", "-u", unit, "-n", "60", "-f"])


def cmd_doctor(cfg: dict[str, Any], args: list[str]) -> int:
    checks: list[dict[str, Any]] = []

    def add(name: str, passed: bool | None, detail: str) -> None:
        checks.append({"check": name, "ok": passed, "detail": detail})

    gpu = magnitude.query_nvidia()
    if gpu:
        add("nvidia", True, f"{gpu['name']} ({gpu['vram_total_mib']} MiB)")
    else:
        add("nvidia", False, "nvidia-smi не отвечает (нужен nvidia-open-dkms + nvidia-utils)")

    m_bin = find_bin("magnitude")
    add("magnitude_cli", bool(m_bin), m_bin or "не найден")

    f_bin = find_bin("freehand")
    add("freehand_cli", bool(f_bin), f_bin or "не найден")

    sudo_ok = run_cmd(["sudo", "-n", "true"]).returncode == 0
    add("sudo_nopasswd", sudo_ok, "активен" if sudo_ok else "не настроен (/etc/sudoers.d/90-ryo)")

    g_ok = guard.check_command("bash -c 'sudo rm -rf /'") is not None and guard.check_command("pacman -Qs nvidia") is None
    add("pre_bash_guard", g_ok, "самопроверка пройдена" if g_ok else "ошибка самопроверки!")

    fh_path = freehand_config_file()
    if fh_path.is_file():
        fh = freehand.read_config()
        wired = fh.get("provider") == "openai-chat" and "10100" in str(fh.get("api_base", ""))
        add("freehand_config", wired, f"model={fh.get('model')}, ctx={fh.get('context_window')}" if wired else "не указывает на Magnitude")
    else:
        add("freehand_config", None, f"{fh_path} ещё не создан")

    comfy_dir = Path(cfg["general"].get("comfyui_dir", "~/.local/share/comfyui")).expanduser()
    c_ok = (comfy_dir / "main.py").is_file() and (comfy_dir / ".venv" / "bin" / "python").is_file()
    add("comfyui", True if c_ok else None, str(comfy_dir) if c_ok else f"не установлен в {comfy_dir}")

    if "--json" in args:
        print(json.dumps({"version": __version__, "checks": checks}, indent=2, ensure_ascii=False))
        return 0 if all(c["ok"] is not False for c in checks) else 1

    print(f"\n{C_BOLD}══ ryo v{__version__} doctor ══{C_RESET}")
    for c in checks:
        if c["ok"] is True:
            ok(f"{c['check']:<16} {c['detail']}")
        elif c["ok"] is None:
            warn(f"{c['check']:<16} {c['detail']}")
        else:
            err(f"{c['check']:<16} {c['detail']}")
    print()
    return 0 if all(c["ok"] is not False for c in checks) else 1


def print_help() -> None:
    print(
        f"""{C_BOLD}ryo v{__version__}{C_RESET} — оркестратор локального AI-стека для Ryoku Linux
(Magnitude + Microsoft FreeHand Web + ComfyUI)

{C_BOLD}Основные команды:{C_RESET}
  ryo                          Открыть FreeHand Web (поднимет модель, если спит)
  ryo menu [--dmenu]           Быстрое меню управления (fzf или wofi/rofi/fuzzel)
  ryo start [модель]           Загрузить модель (без аргумента — выбор)
  ryo stop                     Выгрузить модель из VRAM
  ryo model [модель]           Переключить активную модель
  ryo pull <hf-repo[:quant]>   Скачать GGUF-модель с Hugging Face в Magnitude
  ryo preset [имя|list|edit]   Показать или переключить пресет (agent / deep / chat / fast)
  ryo set <param> <value>      Настройка на лету (vram | ctx | temp | effort | idle)
  ryo comfy [stop]             Запустить/остановить ComfyUI (с авто-выгрузкой LLM)
  ryo off                      Выгрузить всё (LLM + ComfyUI) — 100% свободная GPU
  ryo status [--json|--waybar] Статус GPU, сервисов и моделей (есть вывод для Waybar)
  ryo bench [модель]           Замер скорости (TTFT + tok/s) на твоей RTX 5070
  ryo audit [--blocked] [-n N] История команд агента и срабатываний guard
  ryo guard test "<cmd>"       Проверить команду фильтром безопасности без запуска
  ryo logs [magnitude|freehand|comfy|audit]
  ryo restart [all|mag|fh]     Перезапустить фоновые сервисы
  ryo update                   Обновить Magnitude, FreeHand и ComfyUI
  ryo doctor [--json]          Полная диагностика стека
"""
    )


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args and args[0] in ("-V", "--version"):
        print(f"ryo {__version__}")
        return 0
    if args and args[0] in ("-h", "--help", "help"):
        print_help()
        return 0

    cfg = load_config()
    if not args or args[0] in ("web", "--tab", "--no-open"):
        return cmd_open(cfg, args)

    cmd, rest = args[0], args[1:]
    dispatch = {
        "menu": cmd_menu,
        "start": cmd_start,
        "model": cmd_start,
        "stop": cmd_stop,
        "pull": cmd_pull,
        "preset": cmd_preset,
        "presets": cmd_preset,
        "set": cmd_set,
        "comfy": cmd_comfy,
        "comfyui": cmd_comfy,
        "off": cmd_off,
        "game": cmd_off,
        "restart": cmd_restart,
        "update": cmd_update,
        "status": cmd_status,
        "st": cmd_status,
        "bench": lambda c, r: bench.run_benchmark(c, r[0] if r else None),
        "audit": cmd_audit,
        "guard": cmd_guard,
        "logs": cmd_logs,
        "doctor": cmd_doctor,
    }
    handler = dispatch.get(cmd)
    if not handler:
        err(f"Неизвестная команда: {cmd}")
        print_help()
        return 2
    return handler(cfg, rest)


if __name__ == "__main__":
    raise SystemExit(main())
