"""Command-line interface for `ryo`."""
from __future__ import annotations

import getpass
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from ryo.config import SECURITY_LEVELS, security_level, set_security_level
from ryo import __version__, audit, basalt, bench, engine, freehand, guard, magnitude, maintenance, notify, panel, systemd
from ryo.config import (
    C_BOLD,
    C_DIM,
    C_GREEN,
    C_RED,
    C_RESET,
    C_YELLOW,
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
    load_config_safe,
    load_state,
    magnitude_endpoint,
    ok,
    parse_context_tokens,
    presets_file,
    run_cmd,
    save_state,
    system_resources,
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


class NoInteractiveUIError(RuntimeError):
    """Raised when `--dmenu` is requested without a GUI launcher and without an interactive TTY."""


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
        if not sys.stdin.isatty():
            raise NoInteractiveUIError(
                "Не найден GUI-лаунчер (wofi / fuzzel / rofi) и нет интерактивного терминала (TTY). "
                "Установи, например: sudo pacman -S wofi"
            )

    fzf = shutil.which("fzf")
    if fzf and sys.stdin.isatty():
        proc = subprocess.run(
            [fzf, "--height=45%", "--reverse", "--prompt", f"{prompt} > "],
            input="\n".join(items) + "\n",
            text=True,
            capture_output=True,
        )
        return proc.stdout.strip() or None

    if not sys.stdin.isatty():
        raise NoInteractiveUIError("Интерактивный ввод недоступен (stdin не является TTY).")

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


def _format_gpu_short(gpu: dict[str, Any] | None) -> tuple[str, str]:
    if not gpu:
        return "?", "?"
    vram_s = f"{gpu['vram_used_mib'] / 1024:.1f}G" if gpu.get("vram_used_mib") is not None else "?"
    temp_s = f"{gpu['temp_c']}°C" if gpu.get("temp_c") is not None else "?"
    return vram_s, temp_s


# ---------------------------------------------------------------------------
# Subcommands
# ---------------------------------------------------------------------------

def _magnitude_setting(args: list[str]) -> None:
    result = run_cmd(args)
    if result.returncode:
        detail = (result.stderr or result.stdout or "").strip()[-300:]
        raise ValueError(f"Ошибка настройки Magnitude ({' '.join(args[1:3])}): {detail}")


def _preset_vram(binary: str, reserve: str) -> None:
    """CPU-only Magnitude installations reject VRAM limits even for a runnable model."""
    result = run_cmd([binary, "memory", "show", "--json"], timeout=8)
    if result.returncode == 0:
        try:
            data = json.loads(result.stdout or "{}")
        except ValueError:
            data = {}
        pools = data.get("pools") if isinstance(data, dict) else None
        if isinstance(pools, list) and pools and all(isinstance(p, dict) and p.get("kind") == "System" for p in pools):
            info("Magnitude использует системную память. Резерв VRAM пропущен.")
            return
    _magnitude_setting([binary, "memory", "set", "--vram-reserve", reserve])


def magnitude_load_model(model_id: str, ctx: str, drafter: str | None = None) -> str | None:
    """
    Apply context/drafter and load *model_id*.
    If the model is still downloading, wait with a live progress bar (Ctrl-C skips the wait).
    Returns None on success, or a human-readable problem description on failure.
    """
    mbin = magnitude.mag_bin()
    try:
        _magnitude_setting([mbin, "models", "context", model_id, ctx])
        if drafter:
            _magnitude_setting([mbin, "models", "drafter", model_id, str(drafter)])
    except ValueError as exc:
        return str(exc)

    prog = magnitude.download_progress(model_id)
    if prog["state"] == "downloading":
        info("Модель ещё скачивается — жду завершения (Ctrl-C, чтобы открыть FreeHand без ожидания)...")
        if not await_download_with_bar(model_id):
            return (
                f"Не удалось подтвердить завершение загрузки ({model_id}). "
                "Прогресс: `ryo status` или `magnitude models list`."
            )

    info(f"Загружаю модель {C_BOLD}{model_id}{C_RESET} (контекст {ctx})...")
    res = run_cmd([mbin, "models", "load", model_id])
    output = (res.stdout or "") + (res.stderr or "")
    if res.returncode == 0:
        return None
    low = output.lower()
    if "not finished downloading" in low or ("download" in low and "progress" in low):
        return (
            f"Модель ещё скачивается в фоне ({model_id}). Magnitude продолжит загрузку сам; "
            "когда она завершится, диалог заработает без дополнительных действий. "
            "Прогресс: `ryo status` или `magnitude models list`."
        )
    return f"`magnitude models load` завершился с ошибкой: {output.strip()[-300:] or 'нет вывода'}"


def _fmt_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} TB"


def _fmt_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60:02d}s"
    return f"{seconds // 3600}h {(seconds % 3600) // 60:02d}m"


def await_download_with_bar(model_ref: str, *, timeout_s: float | None = None, poll_s: float = 1.0) -> bool:
    """
    Block while *model_ref* downloads, rendering a live progress bar.
    Returns True when the model is ready, False on unknown state, timeout or Ctrl-C.
    Ctrl-C never raises: the caller decides what to do next (e.g. open FreeHand without the model).
    """
    tty = sys.stdout.isatty()
    bar_w = 26
    start = time.time()
    deadline = (start + timeout_s) if timeout_s else None
    last_tick = start
    last_bytes: float | None = None
    speed = 0.0
    last_plain_print = 0.0

    def _clear_line() -> None:
        if tty:
            sys.stdout.write("\r" + " " * 120 + "\r")
            sys.stdout.flush()

    try:
        while True:
            prog = magnitude.download_progress(model_ref)
            state = prog["state"]
            if state == "ready":
                _clear_line()
                return True
            if state != "downloading":
                _clear_line()
                return False

            now = time.time()
            dl = prog.get("downloaded")
            if last_bytes is None:
                last_bytes = dl or 0
            if dl is None:
                dl = last_bytes
            if now - last_tick >= 2.0 and dl > last_bytes:
                speed = (dl - last_bytes) / (now - last_tick)
                last_tick = now
                last_bytes = dl

            total = prog.get("total")
            pct = prog.get("percent")
            parts: list[str] = []
            if pct is not None and total:
                filled = int(bar_w * pct / 100.0)
                bar = "#" * filled + "-" * (bar_w - filled)
                parts.append(f"[{bar}] {pct:5.1f}%  {_fmt_bytes(dl)}/{_fmt_bytes(total)}")
                if speed > 0 and pct < 100:
                    eta = (total - dl) / speed
                    parts.append(f"{_fmt_bytes(speed)}/s ETA {_fmt_duration(eta)}")
            else:
                filled = int((now / 0.6) % bar_w) if tty else bar_w // 2
                bar = "#" * filled + "-" * (bar_w - filled)
                parts.append(f"[{bar}] {_fmt_bytes(dl)} загружено" + (f" · {_fmt_bytes(speed)}/s" if speed > 0 else ""))
            line = "  " + "  ".join(parts)

            if tty:
                sys.stdout.write("\r" + line[:120].ljust(120))
                sys.stdout.flush()
            elif now - last_plain_print >= 20.0:
                print(line)
                last_plain_print = now

            if deadline and now >= deadline:
                _clear_line()
                return False
            time.sleep(poll_s)
    except KeyboardInterrupt:
        _clear_line()
        return False


def apply_preset(cfg: dict[str, Any], preset_name: str, *, load_model: bool = True) -> None:
    presets = cfg.get("presets") if isinstance(cfg.get("presets"), dict) else {}
    if preset_name not in presets:
        err(f"Пресет '{preset_name}' не найден. Доступные: {', '.join(presets.keys())}")
        raise SystemExit(1)

    preset = presets[preset_name]
    if basalt.selected():
        if load_model:
            engine.switch(cfg, "basalt")
        freehand.sync_preset(cfg, preset, basalt.MODEL)
        state = load_state()
        state["active_preset"] = preset_name
        save_state(state)
        ok(f"Пресет {preset_name} применён к Basalt, контекст {basalt.CONTEXT}.")
        return
    stop_comfy_if_running()
    magnitude.ensure_running(cfg)

    general = cfg.get("general") if isinstance(cfg.get("general"), dict) else {}
    vram_reserve = str(preset.get("vram_reserve", general.get("default_vram_reserve", "2G")))
    _preset_vram(magnitude.mag_bin(), vram_reserve)

    model_id = magnitude.resolve_model_id(cfg, preset.get("model_match"))
    ctx = str(preset.get("context", "128k"))
    if model_id:
        if load_model:
            problem = magnitude_load_model(model_id, ctx, preset.get("drafter"))
            if problem:
                raise ValueError(problem)
        else:
            _magnitude_setting([magnitude.mag_bin(), "models", "context", model_id, ctx])
            if preset.get("drafter"):
                _magnitude_setting([magnitude.mag_bin(), "models", "drafter", model_id, str(preset["drafter"])])
    else:
        warn(
            f"Модель по шаблону '{preset.get('model_match')}' не найдена в Magnitude.\n"
            f"Скачай её командой: ryo pull {preset.get('hf_repo')}"
        )

    try:
        fh_cfg = freehand.sync_preset(cfg, preset, model_id)
    except freehand.FreeHandConfigError as exc:
        err(str(exc))
        raise SystemExit(1)

    state = load_state()
    state["active_preset"] = preset_name
    if model_id:
        state["active_model"] = model_id
    save_state(state)

    comp_th = (fh_cfg.get("compaction") or {}).get("threshold_tokens")
    summary = (
        f"Пресет {preset_name} активен "
        f"(effort={preset.get('reasoning_effort')}, temp={preset.get('temperature')}, "
        f"ctx={ctx}, compaction={comp_th}, vram={vram_reserve})"
    )
    ok(summary)
    info("Изменения применятся к новым беседам в FreeHand Web (открытые сессии сохраняют свой снимок настроек).")
    notify.send("ryo — пресет обновлён", summary)


def cmd_open(cfg: dict[str, Any], args: list[str]) -> int:
    no_model = "--no-model" in args
    general = cfg.get("general", {})
    if not no_model and basalt.selected():
        if not systemd.is_active(basalt.UNIT) or not basalt.ready():
            engine.switch(cfg, "basalt")
    elif not no_model:
        stop_comfy_if_running()
        magnitude.ensure_running(cfg)
        state = load_state()
        presets = cfg.get("presets") if isinstance(cfg.get("presets"), dict) else {}
        preset_name = state.get("active_preset") or general.get("default_preset", "agent")
        preset = presets.get(preset_name) or (next(iter(presets.values())) if presets else {})

        model_id = state.get("active_model") or magnitude.resolve_model_id(cfg, preset.get("model_match"))
        if model_id and not magnitude.is_model_loaded(model_id):
            problem = magnitude_load_model(model_id, str(preset.get("context", "128k")), preset.get("drafter"))
            if problem:
                warn(problem)

        # Preserve settings changed in FreeHand UI; only sync automatically on first setup
        if not freehand.is_configured_for_magnitude(cfg) and preset:
            try:
                freehand.sync_preset(cfg, preset, model_id)
            except freehand.FreeHandConfigError as exc:
                err(str(exc))
                return 1

    url = freehand.ensure_web_running(cfg)
    app_mode = bool(general.get("browser_app_mode", True)) and "--tab" not in args
    if no_model:
        ok(f"FreeHand Web готов (без автозагрузки модели): {url}")
    else:
        ok(f"FreeHand Web готов: {url}")
    if "--no-open" not in args:
        open_url(url, app_mode=app_mode)
    return 0


def cmd_freehand(cfg: dict[str, Any], args: list[str]) -> int:
    """
    Управление FreeHand Web независимо от модели и ComfyUI:
      ryo freehand open     — открыть веб-интерфейс (без загрузки модели, ComfyUI не трогаем)
      ryo freehand start    — поднять сервис и открыть (то же без автозагрузки модели)
      ryo freehand stop     — закрыть только FreeHand (модель в VRAM остаётся)
      ryo freehand restart  — перезапустить сервис
      ryo freehand use [local|chatgpt|имя] — какое подключение дефолтное для новых бесед
      ryo freehand status   — показать статус и список подключений
    """
    general = cfg.get("general") if isinstance(cfg.get("general"), dict) else {}
    action = args[0] if args else "open"
    if action == "addons":
        from . import addons
        return addons.command(args[1:])
    if action == "security":
        if len(args) > 2 or (len(args) == 2 and args[1] not in SECURITY_LEVELS):
            err("Используй: ryo fh security [low|medium|high]")
            return 1
        if len(args) == 2:
            try:
                set_security_level(args[1])
            except OSError as exc:
                err(f"Не удалось сохранить уровень защиты: {exc}")
                return 1
        level = security_level()
        print(f"Защита FreeHand (ryo-guard): {SECURITY_LEVELS[level]} ({level})")
        return 0
    rest = [a for a in args[1:] if not a.startswith("-")]
    flags = {a for a in args[1:] if a.startswith("-")}
    use_dmenu = "--dmenu" in flags or not sys.stdin.isatty()

    if action == "stop":
        if systemd.is_active(SVC_FREEHAND):
            info("Останавливаю FreeHand Web (модель в VRAM остаётся загруженной)...")
            systemd.stop(SVC_FREEHAND)
            ok("FreeHand Web остановлен.")
            notify.send("ryo — FreeHand остановлен", "Модель в VRAM не тронута.")
        else:
            info("FreeHand Web уже остановлен.")
        return 0

    if action == "restart":
        info("Перезапускаю FreeHand Web...")
        systemd.restart(SVC_FREEHAND)
        ok("FreeHand Web перезапущен.")
        return 0

    if action == "use":
        sel = rest[0] if rest else None
        if not sel:
            conns = freehand.list_connections()
            if not conns:
                err("Нет сохранённых подключений FreeHand.")
                return 1
            labels = [
                f"{c['name']}  ·  {c['provider']}" + ("  ·  текущее" if c["active"] else "")
                for c in conns
            ]
            choice = pick_item(labels, "Дефолтное подключение", dmenu=use_dmenu)
            if not choice:
                return 0
            sel = conns[labels.index(choice)]["id"]
        if sel in ("basalt", "magnitude"):
            engine.switch(cfg, sel)
            sel = "local"
        ok_flag, msg = freehand.use_connection(str(sel))
        if ok_flag:
            ok(f"Дефолтное подключение для новых бесед: {msg}")
            notify.send("ryo — подключение изменено", f"Новые беседы: {msg}")
            return 0
        err(msg)
        return 1

    if action == "status":
        conns = freehand.list_connections()
        if conns:
            print(f"\n{C_BOLD}Подключения FreeHand:{C_RESET}")
            for c in conns:
                mark = f"{C_GREEN}●{C_RESET}" if c["active"] else "○"
                model_s = f"  {C_DIM}{c['model']}{C_RESET}" if c["model"] else ""
                print(f"  {mark} {c['name']}  ({c['provider']}){model_s}")
            print()
        return cmd_status(cfg, [])

    if action in ("open", "start"):
        # Не трогаем ComfyUI и не грузим модель — FreeHand запускается независимо
        url = freehand.ensure_web_running(cfg)
        ok(f"FreeHand Web готов (без автозагрузки модели): {url}")
        if "--no-open" not in flags:
            app_mode = bool(general.get("browser_app_mode", True)) and "--tab" not in flags
            open_url(url, app_mode=app_mode)
        return 0

    err(f"Неизвестное действие: ryo freehand {action}. Доступные: open | start | stop | restart | use | status | security | addons")
    return 1


def _confirm(question: str, *, dmenu: bool = False) -> bool:
    """Yes/no confirmation that works both in a TTY and in dmenu/GUI mode."""
    if dmenu and not sys.stdin.isatty():
        try:
            ans = pick_item(["Да, подтверждаю", "Нет, отмена"], question, dmenu=True)
        except NoInteractiveUIError:
            return False
        return ans == "Да, подтверждаю"
    try:
        raw = input(f"{question} [y/N]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    return raw in ("y", "yes", "д", "да")


def cmd_models(cfg: dict[str, Any], args: list[str]) -> int:
    """
    Управление установленными моделями:
      ryo models [list]        — список моделей с размерами на диске и статусом
      ryo models rm [id]       — удалить модель (с подтверждением; --yes без вопроса)
      ryo models pull <ref>    — скачать модель (как ryo pull)
      ryo models info [id]     — подробности по модели (magnitude models show)
      ryo models load [id]     — загрузить модель в VRAM (как ryo start)
    """
    action = args[0] if args else "list"
    positional = [a for a in args[1:] if not a.startswith("-")]
    flags = {a for a in args if a.startswith("-")}
    use_dmenu = "--dmenu" in flags
    yes = "--yes" in flags or "-y" in flags

    if basalt.selected() and action not in ("search",):
        if action in ("list", "ls", "l", "info", "show"):
            return engine.status([])
        if action in ("load", "start"):
            return cmd_start(cfg, positional)
        if action in ("pull", "add"):
            return cmd_pull(cfg, positional)
        if action == "verify":
            path = basalt.pack_path()
            basalt.check_pack(path)
            for tier, (_, _, digest) in basalt.PACKS.items():
                if path.name == basalt.filename(tier):
                    if not basalt.check_hash(path, digest):
                        raise ValueError("Ошибка SHA-256")
                    ok("SHA-256 совпадает.")
                    return 0
            ok("Проверен только заголовок внешнего пакета.")
            return 0
        raise ValueError("Управление GGUF доступно после ryo engine use magnitude")
    if action == "search":
        return panel.search(" ".join(positional))
    if action == "verify":
        issues = maintenance.verify_models(magnitude.magnitude_models_dir())
        for issue in issues:
            warn(issue)
        if not issues:
            ok("Заголовки GGUF и номера частей проверены.")
        return int(bool(issues))
    if action in ("list", "ls", "l"):
        inv = magnitude.models_inventory()
        if not inv:
            info("В Magnitude пока нет моделей. Скачай: ryo pull AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF:AD-IQ3_S")
            return 0
        print(f"\n{C_BOLD}══ Установленные модели ({magnitude.magnitude_models_dir()}) ══{C_RESET}")
        for item in inv:
            mark = f"{C_GREEN}●{C_RESET}" if item["loaded"] else "○"
            dl = item.get("downloaded")
            total = item.get("total")
            if dl and total:
                size_s = f"{_fmt_bytes(dl)}/{_fmt_bytes(total)}"
            elif total:
                size_s = _fmt_bytes(total)
            elif dl:
                size_s = _fmt_bytes(dl)
            else:
                size_s = "—"
            state_txt = {
                "loaded": f"{C_GREEN}загружена{C_RESET}",
                "downloading": f"{C_YELLOW}скачивается{C_RESET}",
                "ready": "готова",
                "unknown": f"{C_DIM}неизвестно{C_RESET}",
            }.get(item["state"], item["state"])
            print(f"  {mark} {item['id']}")
            print(f"    {C_DIM}{size_s:>18}  ·  {state_txt}{C_RESET}")
        print(f"\n{C_DIM}Удаление: ryo models rm  ·  Инфо: ryo models info{C_RESET}\n")
        return 0

    if action in ("pull", "add"):
        return cmd_pull(cfg, positional)

    if action == "load":
        return cmd_start(cfg, (positional or []) + (["--dmenu"] if use_dmenu else []))

    if action in ("info", "show"):
        magnitude.ensure_running(cfg)
        inv = magnitude.models_inventory()
        ids = [i["id"] for i in inv]
        target = positional[0] if positional else None
        if not target:
            try:
                target = pick_item(ids, "Модель для просмотра", dmenu=use_dmenu)
            except NoInteractiveUIError as exc:
                err(str(exc))
                return 1
        if not target:
            return 0
        res = run_cmd([magnitude.mag_bin(), "models", "show", target], capture=False)
        return res.returncode

    if action in ("rm", "remove", "delete", "del"):
        magnitude.ensure_running(cfg)
        inv = magnitude.models_inventory()
        ids = [i["id"] for i in inv]
        if not ids:
            info("Нет моделей для удаления.")
            return 0
        target = positional[0] if positional else None
        if not target:
            try:
                target = pick_item(ids, "Какую модель удалить?", dmenu=use_dmenu)
            except NoInteractiveUIError as exc:
                err(str(exc))
                return 1
        if not target:
            return 0

        # Точное совпадение или разрешение неоднозначности
        match = next((i for i in inv if i["id"] == target), None)
        if match is None:
            matches = [i for i in inv if target.lower() in i["id"].lower()]
            if len(matches) > 1:
                err(f"Несколько моделей соответствуют «{target}». Укажи точный ID из ryo models list.")
                return 1
            match = matches[0] if matches else None
        if match is None:
            err(f"Модель не найдена: {target}")
            return 1
        target = match["id"]

        dl = match.get("downloaded")
        total = match.get("total")
        freed = total or dl
        freed_s = f" (~{_fmt_bytes(freed)} на диске)" if freed else ""
        if match["loaded"]:
            warn("Эта модель сейчас загружена в VRAM — она будет выгружена перед удалением.")
        if not yes and not _confirm(f"Удалить модель {target}{freed_s}?", dmenu=use_dmenu):
            info("Отменено.")
            return 0

        if match["loaded"]:
            magnitude.stop_model(cfg)
        info(f"Удаляю {target}...")
        res = run_cmd([magnitude.mag_bin(), "models", "rm", target])
        out = ((res.stdout or "") + (res.stderr or "")).strip()
        if res.returncode == 0:
            ok(f"Модель удалена{freed_s}." if freed_s else "Модель удалена.")
            notify.send("ryo — модель удалена", f"{target}{freed_s}")
            return 0
        err(f"Не удалось удалить модель: {out[-300:] or 'нет вывода'}")
        return res.returncode

    err(f"Неизвестное действие: ryo models {action}. Доступные: list | rm | pull | info | load")
    return 1


def launch_menu(flags: list[str]) -> int:
    if (any(arg not in ("--plain", "--dmenu", "--tab") for arg in flags)
            or {"--plain", "--dmenu"}.issubset(flags)):
        raise ValueError("ryo menu [--plain|--dmenu] [--tab]")
    interactive = (sys.stdin.isatty() and sys.stdout.isatty()
                   and os.environ.get("TERM", "dumb") != "dumb"
                   and (sys.stdout.encoding or "").lower().replace("-", "") == "utf8")
    if interactive and not {"--plain", "--dmenu"}.intersection(flags):
        try:
            import curses
            from . import tui
        except ImportError:
            pass
        else:
            try:
                curses.setupterm()
            except curses.error:
                pass
            else:
                return curses.wrapper(tui.run, flags)
    return _cmd_menu_guarded(load_config(), flags)


def cmd_menu(cfg: dict[str, Any], args: list[str]) -> int:
    """Интерактивное меню управления стеком (fzf в терминале или wofi/fuzzel/rofi по хоткею)."""
    use_dmenu = "--dmenu" in args or not sys.stdin.isatty()
    general = cfg.get("general") if isinstance(cfg.get("general"), dict) else {}
    presets = cfg.get("presets") if isinstance(cfg.get("presets"), dict) else {}
    state = load_state()
    active_preset = state.get("active_preset") or general.get("default_preset", "agent")

    def safe_pick(items: list[str], prompt: str) -> str | None:
        return pick_item(items, prompt, dmenu=use_dmenu)

    def run_model_list() -> int:
        rc = cmd_models(cfg, ["list"])
        if use_dmenu and not sys.stdin.isatty() and not basalt.selected():
            inv = magnitude.models_inventory()
            top = inv[0]["id"] if inv else "нет моделей"
            notify.send("ryo — модели", f"Установлено: {len(inv)}. Первая: {top}")
        return rc

    root = [
        ("engine", f"Движок: {engine.current()} → установить или переключить"),
        ("open", "▶  Открыть FreeHand Web + загрузить модель"),
        ("open_no_model", "▷  Открыть FreeHand без модели"),
        ("models", f"󰋊  Модели (загрузить / скачать / удалить)  [{'basalt' if basalt.selected() else len(magnitude.models_inventory()) or '—'}]"),
        ("preset", f"󰒅  Пресет: {active_preset} → сменить"),
        ("freehand", "󰊻  FreeHand (stop / restart)"),
        ("comfy", "󰏘  ComfyUI (запуск / остановка)"),
        ("off", "󰈐  Освободить GPU полностью (выгрузить всё)"),
        ("bench", "⏱  Бенчмарк скорости (TTFT + tok/s)"),
        ("diag", "󰋼  Диагностика и журналы (status / doctor / audit / logs)"),
        ("update", "󰚰  Обновить стек (Magnitude + FreeHand + ComfyUI)"),
    ]
    choice = safe_pick([label for _, label in root], "ryo control")
    if not choice:
        return 0
    action = next((key for key, label in root if label == choice), None)

    if action == "engine":
        setups = {f"Установить и запустить {name.title()} с моделью": name for name in ("magnitude", "basalt")}
        chosen = safe_pick(["magnitude", "basalt", *setups], "Локальный движок")
        if chosen in setups:
            if not _confirm("Скачать движок и модель (~30 ГБ), остановить другой движок и ComfyUI?", dmenu=use_dmenu):
                return 0
            return engine.command(cfg, ["setup", setups[chosen]])
        return engine.switch(cfg, chosen) if chosen else 0
    if action == "open":
        return cmd_open(cfg, [])
    if action == "open_no_model":
        return cmd_open(cfg, ["--no-model"])

    if action == "models":
        sub = [
            ("list", "Показать модели и размеры на диске"),
            ("load", "Загрузить модель в VRAM"),
            ("pull", "Скачать модель с Hugging Face"),
            ("rm", "Удалить модель"),
            ("info", "Информация о модели"),
        ]
        if basalt.selected():
            sub = [entry for entry in sub if entry[0] in ("list", "load", "info")]
        s = safe_pick([label for _, label in sub], "Модели")
        if not s:
            return 0
        sub_action = next((key for key, label in sub if label == s), None)
        if sub_action == "list":
            return run_model_list()
        if sub_action == "load":
            return cmd_start(cfg, ["--dmenu"] if use_dmenu else [])
        if sub_action == "rm":
            return cmd_models(cfg, ["rm"] + (["--dmenu"] if use_dmenu else []))
        if sub_action == "info":
            return cmd_models(cfg, ["info"] + (["--dmenu"] if use_dmenu else []))
        if sub_action == "pull":
            hf_repos: list[str] = []
            for p in presets.values():
                ref = p.get("hf_repo") if isinstance(p, dict) else None
                if ref and ref not in hf_repos:
                    hf_repos.append(str(ref))
            hf_repos.append("Другая модель (ввести адрес)...")
            ref_choice = safe_pick(hf_repos, "Что скачать?")
            if not ref_choice:
                return 0
            if ref_choice.startswith("Другая"):
                if sys.stdin.isatty():
                    try:
                        ref_choice = input("Адрес модели (owner/repo[:QUANT]): ").strip()
                    except (EOFError, KeyboardInterrupt):
                        return 0
                else:
                    err("Для ввода произвольного адреса запусти в терминале: ryo pull <owner/repo[:QUANT]>")
                    return 1
                if not ref_choice:
                    return 0
            return cmd_pull(cfg, [ref_choice])
        return 0

    if action == "preset":
        labels = []
        keys: list[str] = []
        for name, p in presets.items():
            mark = "●" if name == active_preset else "○"
            keys.append(name)
            labels.append(
                f"{mark} {name}  ·  ctx={p.get('context', '?')}  effort={p.get('reasoning_effort', '?')}  "
                f"temp={p.get('temperature', '?')}  — {p.get('description', '')}"
            )
        s = safe_pick(labels, "Пресеты")
        if s:
            idx = labels.index(s)
            apply_preset(cfg, keys[idx])
        return 0

    if action == "freehand":
        s = safe_pick(
            ["Открыть FreeHand (без модели)", "Остановить FreeHand (модель остаётся)", "Перезапустить FreeHand"],
            "FreeHand",
        )
        if not s:
            return 0
        if s.startswith("Открыть"):
            return cmd_freehand(cfg, ["open"] + (["--tab"] if "--tab" in args else []))
        if s.startswith("Остановить"):
            return cmd_freehand(cfg, ["stop"])
        return cmd_freehand(cfg, ["restart"])

    if action == "comfy":
        comfy_up = systemd.is_active(SVC_COMFYUI)
        labels = ["Остановить ComfyUI"] if comfy_up else ["Запустить ComfyUI (выгрузит LLM)"]
        s = safe_pick(labels, "ComfyUI")
        if not s:
            return 0
        return cmd_comfy(cfg, ["stop"] if comfy_up else [])

    if action == "off":
        return cmd_off(cfg, [])
    if action == "bench":
        return bench.run_benchmark(cfg)

    if action == "diag":
        s = safe_pick(
            [
                "Статус (GPU / VRAM / сервисы)",
                "Doctor (полная диагностика)",
                "Аудит: заблокированные команды guard",
                "Логи Magnitude",
                "Логи FreeHand",
                "Логи ComfyUI",
            ],
            "Диагностика",
        )
        if not s:
            return 0
        if s.startswith("Статус"):
            return cmd_status(cfg, [])
        if s.startswith("Doctor"):
            _, cfg_error = load_config_safe()
            return cmd_doctor(cfg, cfg_error, [])
        if s.startswith("Аудит"):
            return cmd_audit(cfg, ["--blocked"])
        if "Magnitude" in s:
            return cmd_logs(cfg, ["magnitude"])
        if "FreeHand" in s:
            return cmd_logs(cfg, ["freehand"])
        return cmd_logs(cfg, ["comfy"])

    if action == "update":
        return cmd_update(cfg, [])
    return 0


def _cmd_menu_guarded(cfg: dict[str, Any], args: list[str]) -> int:
    """cmd_menu wrapper: UI-unavailable errors exit 1 cleanly (no traceback, with a notification)."""
    try:
        return cmd_menu(cfg, args)
    except NoInteractiveUIError as exc:
        err(str(exc))
        notify.send("ryo menu — ошибка", str(exc), urgency="critical")
        return 1


def cmd_start(cfg: dict[str, Any], args: list[str]) -> int:
    if basalt.selected():
        if any(arg not in (basalt.MODEL, "--dmenu") for arg in args):
            raise ValueError("Для другого пакета: ryo engine configure basalt FILE")
        return engine.switch(cfg, "basalt")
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
        try:
            target = pick_item(ids, "Выбери модель для запуска", dmenu=use_dmenu)
        except NoInteractiveUIError as exc:
            err(str(exc))
            return 1
        if not target:
            return 0

    state = load_state()
    general = cfg.get("general") if isinstance(cfg.get("general"), dict) else {}
    presets = cfg.get("presets") if isinstance(cfg.get("presets"), dict) else {}
    preset_name = state.get("active_preset") or general.get("default_preset", "agent")
    preset = presets.get(preset_name, {})

    vram_reserve = str(preset.get("vram_reserve", general.get("default_vram_reserve", "2G")))
    ctx = str(preset.get("context", "128k"))
    _preset_vram(magnitude.mag_bin(), vram_reserve)

    problem = magnitude_load_model(target, ctx, preset.get("drafter"))
    if problem:
        err(problem)
        return 1

    try:
        freehand.sync_preset(cfg, preset, target)
    except freehand.FreeHandConfigError as exc:
        err(str(exc))
        return 1

    state["active_model"] = target
    save_state(state)
    ok(f"Модель активна и прописана в FreeHand: {target} (контекст {ctx})")
    info("Изменения применятся к новым беседам в FreeHand Web.")
    notify.send("ryo — модель загружена", f"{target} ({ctx})")
    return 0


def cmd_stop(cfg: dict[str, Any], _args: list[str]) -> int:
    info("Выгружаю LLM-модель из VRAM...")
    engine.unload(cfg)
    ok("Basalt остановлен." if basalt.selected() else "Модель выгружена (сервис Magnitude продолжает ждать в фоне).")
    notify.send("ryo — VRAM освобождена", "LLM-модель выгружена из видеопамяти.")
    return 0


def cmd_pull(cfg: dict[str, Any], args: list[str]) -> int:
    if basalt.selected():
        raise ValueError("Для Basalt: ryo engine pull basalt. Для GGUF: ryo engine use magnitude.")
    if not args:
        err("Укажи модель с Hugging Face, например:\n  ryo pull AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF:AD-IQ3_S")
        return 1
    res_info = system_resources(Path.home() / ".magnitude")
    if res_info["disk_free_gb"] is not None and res_info["disk_free_gb"] < 35.0:
        warn(
            f"На диске осталось {res_info['disk_free_gb']} GB свободного места — "
            "для Qwen4-35B (AD-IQ3_S ~31.1 GB) рекомендуется минимум 38–40 GB."
        )
    magnitude.ensure_running(cfg)
    ref = args[0]
    info(f"Проверяю совместимость {ref} с RTX 5070...")
    run_cmd([magnitude.mag_bin(), "models", "show", ref], capture=False)
    info(f"Скачиваю {ref}...")
    res = run_cmd([magnitude.mag_bin(), "models", "pull", ref], capture=False)
    if res.returncode != 0:
        return res.returncode
    info("Magnitude качает модель — жду завершения (Ctrl-C продолжит загрузку в фоне):")
    try:
        if await_download_with_bar(ref, timeout_s=2 * 60 * 60):
            ok(f"Модель полностью скачана: {ref}")
            notify.send("ryo — модель скачана", ref)
        else:
            warn("Завершение загрузки не подтверждено. Прогресс: `ryo status`.")
    except KeyboardInterrupt:
        print()
        warn("Ожидание прервано — Magnitude продолжает скачивание в фоне. Прогресс: `ryo status`.")
    return 0


def cmd_preset(cfg: dict[str, Any], args: list[str]) -> int:
    presets = cfg.get("presets") if isinstance(cfg.get("presets"), dict) else {}
    general = cfg.get("general") if isinstance(cfg.get("general"), dict) else {}
    state = load_state()
    active = state.get("active_preset") or general.get("default_preset", "agent")

    if not args or args[0] == "list":
        print(f"\n{C_BOLD}Доступные пресеты ({presets_file()}):{C_RESET}")
        for name, p in presets.items():
            mark = f"{C_GREEN}●{C_RESET}" if name == active else f"{C_DIM}○{C_RESET}"
            try:
                ctx_tok = parse_context_tokens(p.get("context")) or 131072
            except ValueError:
                ctx_tok = 131072
            eff_comp = freehand.compute_compaction(
                ctx_tok,
                preset_threshold=int(p["compaction_threshold"]) if p.get("compaction_threshold") is not None else None,
                preset_keep=int(p["compaction_keep_recent"]) if p.get("compaction_keep_recent") is not None else None,
                enabled=bool(p.get("compaction_enabled", True)),
            )
            print(
                f"  {mark} {C_BOLD}{name:<10}{C_RESET} "
                f"ctx={str(p.get('context', '?')):<5} effort={str(p.get('reasoning_effort', '?')):<5} "
                f"temp={p.get('temperature', '?')} comp@{eff_comp['threshold_tokens']} "
                f"{C_DIM}— {p.get('description', '')}{C_RESET}"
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
            "  ryo set temp <0.0..2.0>              — температура в FreeHand\n"
            "  ryo set effort <off|low|high|xhigh>  — уровень размышления Qwen4\n"
            "  ryo set idle <минуты>                — автовыгрузка модели при простое"
        )
        return 1

    key, val = args[0].lower(), args[1]

    if basalt.selected() and key in ("vram", "ctx", "context", "idle"):
        raise ValueError("Это настройка Magnitude. Конфигурация Basalt: ~/.config/ryo/basalt.json")
    if key == "vram":
        if not re.fullmatch(r"(?:auto|\d+(?:\.\d+)?[GMKgmк]?)", val):
            err(f"Некорректное значение VRAM: {val!r} (пример: 1.5G, 2G, 4G, auto)")
            return 1
        magnitude.ensure_running(cfg)
        res = run_cmd([magnitude.mag_bin(), "memory", "set", "--vram-reserve", val], capture=False)
        if res.returncode == 0:
            ok(f"Резерв VRAM установлен: {val}")
        return res.returncode

    if key in ("ctx", "context"):
        try:
            ctx_tokens = parse_context_tokens(val)
        except ValueError as exc:
            err(str(exc))
            return 1

        magnitude.ensure_running(cfg)
        state = load_state()
        model_id = state.get("active_model") or magnitude.resolve_model_id(cfg, None)
        if not model_id:
            err("Нет активной модели.")
            return 1

        res = run_cmd([magnitude.mag_bin(), "models", "context", model_id, val], capture=False)
        if res.returncode != 0:
            return res.returncode

        if ctx_tokens is not None:
            try:
                fh_cfg = freehand.update_context(ctx_tokens)
            except freehand.FreeHandConfigError as exc:
                err(str(exc))
                return 1
            comp_th = (fh_cfg.get("compaction") or {}).get("threshold_tokens")
            ok(f"Контекст для {model_id}: {val} ({ctx_tokens} tok; FreeHand compaction@{comp_th})")
        else:
            ok(f"Контекст для {model_id} в Magnitude установлен в auto (FreeHand context_window оставлен без изменений).")
        info("Изменения применятся к новым беседам в FreeHand Web.")
        return 0

    if key == "idle":
        try:
            minutes = int(val)
            if not (1 <= minutes <= 65535):
                raise ValueError
        except ValueError:
            err("Укажи целое число минут от 1 до 65535.")
            return 1
        magnitude.set_idle_timeout(minutes)
        if systemd.is_active(SVC_MAGNITUDE):
            systemd.restart(SVC_MAGNITUDE)
            ok(f"Автовыгрузка модели: {minutes} мин (Magnitude перезапущен).")
        else:
            ok(f"Автовыгрузка модели сохранена ({minutes} мин; применится при запуске Magnitude).")
        return 0

    if key in ("temp", "temperature"):
        try:
            t = float(val)
        except ValueError:
            err(f"Некорректная температура: {val!r}. Укажи число от 0.0 до 2.0 (например: 0.35).")
            return 1
        if not (0.0 <= t <= 2.0):
            err(f"Температура {t} вне допустимого диапазона 0.0..2.0.")
            return 1
        try:
            with freehand.config_lock():
                fh_cfg = freehand.read_config()
                _c0, _ = load_config_safe()
                _base = freehand.local_base(_c0)
                target, cid, applied = freehand.connection_target(fh_cfg, _base)
                req_extra = target.setdefault("request_extra", {})
                if not isinstance(req_extra, dict):
                    req_extra = {}
                    target["request_extra"] = req_extra
                req_extra["temperature"] = t
                freehand.finish_connection_update(fh_cfg, cid, applied)
                freehand.write_config(fh_cfg)
        except freehand.FreeHandConfigError as exc:
            err(str(exc))
            return 1
        ok(f"Температура FreeHand: {t} (применится к новым беседам)")
        return 0

    if key == "effort":
        if val not in ("off", "none", "low", "high", "xhigh"):
            err("Для Qwen4 допустимы только: off, low, high, xhigh")
            return 1
        try:
            with freehand.config_lock():
                fh_cfg = freehand.read_config()
                _c0, _ = load_config_safe()
                _base = freehand.local_base(_c0)
                target, cid, applied = freehand.connection_target(fh_cfg, _base)
                freehand.apply_qwen4_effort(target, val)
                if basalt.selected() and val in ("off", "none"):
                    target["request_extra"]["reasoning_effort"] = "none"
                freehand.finish_connection_update(fh_cfg, cid, applied)
                freehand.write_config(fh_cfg)
        except freehand.FreeHandConfigError as exc:
            err(str(exc))
            return 1
        ok(f"reasoning_effort FreeHand: {val} (применится к новым беседам)")
        return 0

    err(f"Неизвестный параметр: {key}")
    return 1


def cmd_comfy(cfg: dict[str, Any], args: list[str]) -> int:
    general = cfg.get("general") if isinstance(cfg.get("general"), dict) else {}
    port = int(general.get("comfyui_port", 8188))
    if args and args[0] == "stop":
        info("Останавливаю ComfyUI...")
        systemd.stop(SVC_COMFYUI)
        ok("ComfyUI остановлен, RTX 5070 полностью свободна.")
        notify.send("ryo — ComfyUI остановлен", "RTX 5070 освобождена.")
        return 0

    comfy_dir = Path(str(general.get("comfyui_dir", "~/.local/share/comfyui"))).expanduser()
    if not (comfy_dir / "main.py").is_file():
        err(f"ComfyUI не установлен в {comfy_dir}. Запусти install.sh (без --skip-comfy).")
        return 1

    info("Освобождаю VRAM под ComfyUI...")
    engine.unload(cfg)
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


def cmd_off(cfg: dict[str, Any], _args: list[str]) -> int:
    info("Освобождаю RTX 5070 (выгружаю LLM + останавливаю ComfyUI)...")
    engine.unload(cfg)
    if systemd.is_active(SVC_COMFYUI):
        systemd.stop(SVC_COMFYUI)
    gpu = magnitude.query_nvidia()
    if gpu and gpu["vram_used_mib"] is not None and gpu["vram_total_mib"] is not None:
        temp_s = f", {gpu['temp_c']}°C" if gpu["temp_c"] is not None else ""
        msg = f"{gpu['vram_used_mib']}/{gpu['vram_total_mib']} MiB (свободно {gpu['vram_free_gb']:.1f} GB){temp_s}"
        ok(f"GPU свободна: {msg}")
        notify.send("ryo — GPU освобождена", msg)
    else:
        ok("Готово.")
    return 0


def cmd_restart(_cfg: dict[str, Any], args: list[str]) -> int:
    target = args[0] if args else "all"
    if target == "basalt" or (target == "all" and basalt.selected()):
        if not basalt.selected():
            raise ValueError("Сначала выполни ryo engine use basalt")
        engine.switch(_cfg, "basalt", restart=True)
    elif target in ("all", "magnitude", "mag"):
        if basalt.selected():
            raise ValueError("Сначала выполни ryo engine use magnitude")
        info("Перезапускаю Magnitude...")
        systemd.restart(SVC_MAGNITUDE)
        ok("Magnitude перезапущен.")
    if target in ("all", "freehand", "fh"):
        info("Перезапускаю FreeHand Web...")
        systemd.restart(SVC_FREEHAND)
        ok("FreeHand Web перезапущен.")
    if target not in ("all", "magnitude", "mag", "basalt", "freehand", "fh"):
        err("Используй: ryo restart [all|magnitude|basalt|freehand]")
        return 1
    return 0


def cmd_update(cfg: dict[str, Any], _args: list[str]) -> int:
    if _args in (["self"], ["rollback"]):
        from . import updater
        return updater.update(rollback=_args == ["rollback"])
    general = cfg.get("general") if isinstance(cfg.get("general"), dict) else {}
    if _args:
        raise ValueError("ryo update [self|rollback]")
    jobs = [[magnitude.mag_bin(), "update"]]
    fh_bin = find_bin("freehand")
    if fh_bin:
        jobs.append([fh_bin, "update"])
    comfy = Path(str(general.get("comfyui_dir", "~/.local/share/comfyui"))).expanduser()
    for folder in (comfy, comfy / "custom_nodes" / "ComfyUI-Manager"):
        if (folder / ".git").is_dir():
            jobs.append(["git", "-C", str(folder), "pull", "--ff-only"])
    copy_id = maintenance.snapshot()
    info(f"Копия настроек: {copy_id}")
    for job in jobs:
        info("Обновление: " + " ".join(job))
        result = run_cmd(job, capture=False)
        if result.returncode:
            err(f"Обновление прервано. Восстановление настроек: ryo backup restore {copy_id} --yes")
            return result.returncode
        if job[0] == fh_bin and systemd.is_active(SVC_FREEHAND):
            systemd.restart(SVC_FREEHAND)
    ok("Обновление завершено.")
    return 0


def collect_status(cfg: dict[str, Any]) -> dict[str, Any]:
    general = cfg.get("general") if isinstance(cfg.get("general"), dict) else {}
    state = load_state()
    gpu = magnitude.query_nvidia()
    host, port, _ = magnitude_endpoint(cfg)
    mag_svc = systemd.is_active(SVC_MAGNITUDE)
    mag_up = mag_svc or magnitude.is_reachable(cfg)
    fh_up = systemd.is_active(SVC_FREEHAND)
    comfy_up = systemd.is_active(SVC_COMFYUI)
    ufile = freehand_url_file()
    fh_url = ufile.read_text(encoding="utf-8").strip() if ufile.is_file() else None
    basalt_up = systemd.is_active(basalt.UNIT)
    if basalt.selected():
        loaded = basalt.MODEL if basalt_up and basalt.ready() else None
        models = [basalt.MODEL] if basalt.settings().exists() else []
    else:
        loaded = magnitude.loaded_model_name() if mag_up else None
        models = magnitude.api_models(cfg) if mag_up else []
    comfy_port = int(general.get("comfyui_port", 8188))
    return {
        "version": __version__,
        "preset": state.get("active_preset", general.get("default_preset", "agent")),
        "engine": engine.current(),
        "active_model": basalt.MODEL if basalt.selected() else state.get("active_model"),
        "loaded_model": loaded,
        "available_models": models,
        "gpu": gpu,
        "magnitude_endpoint": f"{host}:{port}",
        "services": {
            "magnitude": mag_up,
            "basalt": basalt_up,
            "freehand": fh_up,
            "comfyui": comfy_up,
        },
        "freehand_url": fh_url,
        "security_level": security_level(),
        "comfyui_url": f"http://127.0.0.1:{comfy_port}" if comfy_up else None,
        "comfyui_port": comfy_port,
    }


def cmd_status(cfg: dict[str, Any], args: list[str]) -> int:
    data = collect_status(cfg)

    if "--json" in args:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0

    if "--waybar" in args:
        gpu = data["gpu"]
        vram_txt, temp_txt = _format_gpu_short(gpu)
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
            f"ryo v{__version__} · {data.get('engine', 'magnitude')} · {mode}",
            f"Пресет: {data['preset']}",
        ]
        if gpu:
            if gpu.get("vram_used_mib") is not None and gpu.get("vram_total_mib") is not None:
                vram_detail = f"{gpu['vram_used_mib']}/{gpu['vram_total_mib']} MiB, свободно {gpu['vram_free_gb']:.1f}G"
            else:
                vram_detail = "VRAM N/A"
            tooltip_lines.append(f"GPU: {gpu['name']} ({vram_detail}, {temp_txt})")
        tooltip_lines.append("ЛКМ: FreeHand · ПКМ: ryo off · СКМ: меню")
        print(json.dumps({"text": text, "tooltip": "\n".join(tooltip_lines), "class": css}, ensure_ascii=False))
        return 0

    gpu = data["gpu"]
    print(f"\n{C_BOLD}══ ryo v{__version__} status (Ryoku Linux) ══{C_RESET}")
    if gpu:
        vram_part = (
            f"{gpu['vram_used_mib']}/{gpu['vram_total_mib']} MiB "
            f"(свободно {C_GREEN}{gpu['vram_free_gb']:.1f} GB{C_RESET})"
            if gpu.get("vram_used_mib") is not None and gpu.get("vram_total_mib") is not None
            else "VRAM N/A"
        )
        temp_part = f", {gpu['temp_c']}°C" if gpu.get("temp_c") is not None else ""
        util_part = f", load {gpu['util_pct']}%" if gpu.get("util_pct") is not None else ""
        power_part = f", {gpu['power_w']}W" if gpu.get("power_w") is not None else ""
        print(f"  GPU        : {C_BOLD}{gpu['name']}{C_RESET} — {vram_part}{temp_part}{util_part}{power_part}")
    print(f"  Пресет     : {C_BOLD}{data['preset']}{C_RESET}")
    mag_s = C_GREEN + "active" + C_RESET if data["services"]["magnitude"] else C_RED + "stopped" + C_RESET
    fh_s = C_GREEN + "active" + C_RESET if data["services"]["freehand"] else C_RED + "stopped" + C_RESET
    cf_s = C_GREEN + "active" + C_RESET if data["services"]["comfyui"] else C_DIM + "stopped" + C_RESET
    print(f"  Движок     : {data['engine']}")
    print(f"  Basalt     : {'active' if data['services']['basalt'] else 'stopped'}  ({basalt.BASE})")
    print(f"  Magnitude  : {mag_s}  ({data['magnitude_endpoint']})")
    print(f"  ryo-guard  : {SECURITY_LEVELS[data['security_level']]}")
    print(f"  FreeHand   : {fh_s}  ({data['freehand_url'] or '—'})")
    print(f"  ComfyUI    : {cf_s}  (127.0.0.1:{data['comfyui_port']})")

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
    blocked_only = False
    limit = 30
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--blocked":
            blocked_only = True
            i += 1
        elif a in ("-n", "--limit"):
            if i + 1 >= len(args):
                err(f"Флаг {a} требует положительное целое число.")
                return 1
            raw_n = args[i + 1]
            try:
                limit = int(raw_n)
            except ValueError:
                err(f"Некорректное значение {a}: {raw_n!r} (ожидается целое число >= 1).")
                return 1
            if limit <= 0:
                err(f"Значение {a} должно быть >= 1 (получено {limit}).")
                return 1
            i += 2
        elif a.startswith(("-n=", "--limit=")):
            raw_n = a.split("=", 1)[1]
            try:
                limit = int(raw_n)
            except ValueError:
                err(f"Некорректное значение: {a!r} (ожидается целое число >= 1).")
                return 1
            if limit <= 0:
                err(f"Значение лимита должно быть >= 1 (получено {limit}).")
                return 1
            i += 1
        else:
            err(f"Неизвестный аргумент для `ryo audit`: {a}")
            return 1
    return audit.print_audit(limit=limit, blocked_only=blocked_only)


def _validate_extra_rules_file(path: Path) -> list[str]:
    bad: list[str] = []
    if not path.is_file():
        return bad
    for lineno, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        try:
            re.compile(s)
        except re.error as exc:
            bad.append(f"строка {lineno}: `{s}` — {exc}")
    return bad


def cmd_guard(_cfg: dict[str, Any], args: list[str]) -> int:
    if len(args) >= 2 and args[0] == "test":
        cmd = " ".join(args[1:])
        reason = guard.check_command(cmd)
        if reason:
            print(f"[BLOCKED] {reason}", file=sys.stderr)
            return 1
        print("[CONFIRM]" if guard.needs_confirmation(cmd) else "[ALLOWED]")
        return 0
    if args and args[0] == "edit":
        editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "nano"
        extra = extra_rules_file()
        extra.parent.mkdir(parents=True, exist_ok=True)
        if not extra.exists():
            extra.write_text("# Дополнительные regex-правила блокировки (по одному на строку)\n", encoding="utf-8")
        rc = subprocess.call([editor, str(extra)])
        bad = _validate_extra_rules_file(extra)
        if bad:
            warn("Найдены некорректные regex-правила (будут проигнорированы guard'ом):")
            for item in bad:
                warn(f"  {item}")
            return 1
        ok("Все пользовательские правила валидны.")
        return rc
    print('Использование:\n  ryo guard test "<команда>"\n  ryo guard edit   # добавить и проверить свои regex-правила')
    return 0


def cmd_logs(_cfg: dict[str, Any], args: list[str]) -> int:
    target = args[0] if args else "magnitude"
    if target == "audit":
        path = audit_log_file()
        if not path.is_file():
            info("Журнал аудита пока пуст.")
            return 0
        if not shutil.which("tail"):
            err("`tail` не найден в PATH.")
            return 1
        return subprocess.call(["tail", "-n", "40", "-f", str(path)])
    mapping = {
        "magnitude": SVC_MAGNITUDE,
        "mag": SVC_MAGNITUDE,
        "basalt": basalt.UNIT,
        "freehand": SVC_FREEHAND,
        "fh": SVC_FREEHAND,
        "comfy": SVC_COMFYUI,
        "comfyui": SVC_COMFYUI,
    }
    unit = mapping.get(target)
    if not unit:
        err(f"Неизвестный сервис '{target}'. Используй: magnitude | basalt | freehand | comfy | audit")
        return 1
    if not shutil.which("journalctl"):
        err("`journalctl` не найден в PATH.")
        return 1
    return subprocess.call(["journalctl", "--user", "-u", unit, "-n", "60", "-f"])


def cmd_doctor(cfg: dict[str, Any], cfg_error: str | None, args: list[str]) -> int:
    checks: list[dict[str, Any]] = []

    def add(name: str, passed: bool | None, detail: str) -> None:
        checks.append({"check": name, "ok": passed, "detail": detail})

    if "--deep" in args:
        maintenance.deep_checks(cfg, add)
    add("presets_file", cfg_error is None, str(presets_file()) if cfg_error is None else cfg_error)

    gpu = magnitude.query_nvidia()
    if gpu:
        vram_txt = f"{gpu['vram_total_mib']} MiB" if gpu.get("vram_total_mib") is not None else "VRAM N/A"
        add("nvidia", True, f"{gpu['name']} ({vram_txt})")
    else:
        add("nvidia", False, "nvidia-smi не отвечает (нужен nvidia-open-dkms + nvidia-utils)")

    res_info = system_resources(Path.home() / ".magnitude")
    disk_gb = res_info["disk_free_gb"]
    if disk_gb is not None:
        add("disk_free", True if disk_gb >= 38.0 else None, f"{disk_gb} GB свободно (для Qwen4 AD-IQ3_S нужно >= 38 GB)")
    ram_tot = res_info["ram_total_gb"]
    ram_av = res_info["ram_avail_gb"]
    if ram_tot is not None:
        add("system_ram", True if ram_tot >= 30.0 else None, f"всего {ram_tot} GB, доступно {ram_av} GB")

    if basalt.selected() or basalt.binary().is_file():
        hw = basalt.hardware()
        add("basalt_gpu", hw.get("capability") == "12.0" and hw.get("driver", 0) >= 580,
            f"{hw} · требуется Blackwell sm_120, R580+, cuBLAS 13")
        add("basalt_cli", basalt.binary().is_file(), str(basalt.binary()))
        try:
            basalt.check_pack(basalt.pack_path())
            add("basalt_pack", True, str(basalt.pack_path()))
        except (ValueError, OSError) as exc:
            add("basalt_pack", False if basalt.selected() else None, str(exc))
    m_bin = find_bin("magnitude")
    add("magnitude_cli", bool(m_bin), m_bin or "не найден")

    f_bin = find_bin("freehand")
    add("freehand_cli", bool(f_bin), f_bin or "не найден")

    linger = systemd.linger_enabled(getpass.getuser())
    if linger is not None:
        add("systemd_linger", True if linger else None, "включён" if linger else "выключен (`loginctl enable-linger`)")

    sudoers_file = Path("/etc/sudoers.d/90-ryo")
    sudoers_exists = False
    try:
        sudoers_exists = sudoers_file.is_file()
    except OSError:
        sudoers_exists = False
    if sudoers_exists:
        add("sudo_policy", True, f"настроен ({sudoers_file})")
    else:
        sudo_ok = run_cmd(["sudo", "-n", "true"]).returncode == 0
        detail = "NOPASSWD активен" if sudo_ok else "90-ryo не найден (или нет прав на чтение /etc/sudoers.d)"
        add("sudo_policy", True if sudo_ok else None, detail)

    strict = security_level() == "high"
    g_ok = (
        guard.check_command("bash -c 'sudo rm -rf /'") is not None
        and guard.check_command("/usr/sbin/mkfs.ext4 /dev/nvme0n1p2") is not None
        and guard.check_command("echo x >> /etc/sudoers") is not None
        and (guard.check_command("git commit -m 'fix mkfs detection'") is not None) == strict
        and (guard.check_command("pacman -Qs nvidia") is not None) == strict
        and guard.check_command("pwd") is None
    )
    add("pre_bash_guard", g_ok, "самопроверка пройдена" if g_ok else "ошибка самопроверки!")

    fh_path = freehand_config_file()
    if fh_path.is_file():
        try:
            fh = freehand.read_config()
            expected_base = freehand.local_base(cfg)
            wired = fh.get("provider") == "openai-chat" and str(fh.get("api_base", "")).rstrip("/") == expected_base
            add(
                "freehand_config",
                wired,
                f"model={fh.get('model')}, ctx={fh.get('context_window')}" if wired else f"api_base != {expected_base}",
            )
        except freehand.FreeHandConfigError as exc:
            add("freehand_config", False, str(exc))
    else:
        add("freehand_config", None, f"{fh_path} ещё не создан")

    general = cfg.get("general") if isinstance(cfg.get("general"), dict) else {}
    comfy_dir = Path(str(general.get("comfyui_dir", "~/.local/share/comfyui"))).expanduser()
    comfy_py = comfy_dir / ".venv" / "bin" / "python"
    if (comfy_dir / "main.py").is_file() and comfy_py.is_file():
        probe = run_cmd(
            [str(comfy_py), "-c", "import torch; print(torch.version.cuda or 'cpu', torch.cuda.is_available())"],
            timeout=10,
        )
        detail = probe.stdout.strip() if probe.returncode == 0 else "torch не импортируется"
        cuda_ok = probe.returncode == 0 and "True" in detail
        add("comfyui", True if cuda_ok else None, f"{comfy_dir} (torch: {detail})")
    else:
        add("comfyui", None, f"не установлен в {comfy_dir}")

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
(Magnitude / Basalt + Microsoft FreeHand Web + ComfyUI)

{C_BOLD}Основные команды:{C_RESET}
  ryo engine list|status|recommend [--json]
  ryo engine setup basalt|magnitude     Установить движок, скачать модель и запустить
  ryo engine install basalt|magnitude   Установить без загрузки модели
  ryo engine pull basalt [auto|6|8|12|16|24]  Скачать Qwen4 STQ
  ryo engine configure basalt FILE  Указать свой пакет Qwen4 .basalt
  ryo engine use basalt|magnitude   Переключить локальный движок
  ryo engine benchmark [ID]    Сравнить движки на одном запросе
  ryo dashboard [--once]       Панель ресурсов и сервисов
  ryo settings                 Настройки модели и защиты
  ryo mode [режим]             eco, balanced, coding, deep, gaming, image
  ryo models search <запрос>   Поиск GGUF на Hugging Face
  ryo models verify            Заголовки и части GGUF
  ryo backup create|list|restore ID --yes  Копии настроек
  ryo doctor --deep [--json]   Расширенная диагностика
  ryo                          Открыть FreeHand Web + загрузить модель (если спит)
  ryo --no-model               Открыть FreeHand Web без автозагрузки модели
  ryo apis <query> [--https] [--no-auth]  Локальный поиск API
  ryo fh addons [list|sync|install|remove] [имя]  Навыки и MCP FreeHand
  ryo fh addons check [--online]  Проверить навыки и MCP, с --online также Context7
  ryo freehand security [low|medium|high]  Показать или сменить уровень защиты
  ryo freehand [open|start|stop|restart|use|status]
                               Управление FreeHand отдельно от модели
                               (open/start — без загрузки модели; stop — закрыть только FreeHand;
                               use local|chatgpt — дефолтное подключение для новых бесед)
  ryo menu                     Консольное меню с поиском и показателями системы
  ryo menu --plain | --dmenu   Простой список или графический лаунчер
  ryo models [list|rm|pull|info|load]
                               Управление моделями: список с размерами, удаление
                               (ryo models rm [id] [--yes]), скачивание, инфо
  ryo start [модель]           Загрузить модель (с контекстом пресета)
  ryo stop                     Выгрузить только модель из VRAM (FreeHand остаётся работать)
  ryo model [модель]           Переключить активную модель
  ryo pull <hf-repo[:quant]>   Скачать GGUF-модель с Hugging Face в Magnitude
  ryo preset [имя|list|edit]   Показать или переключить пресет (agent / deep / chat / fast)
  ryo set <param> <value>      Настройка на лету (vram | ctx | temp | effort | idle)
  ryo comfy [stop]             Запустить/остановить ComfyUI (с авто-выгрузкой LLM)
  ryo off                      Выгрузить всё (LLM + ComfyUI) — 100% свободная GPU
  ryo status [--json|--waybar] Статус GPU, сервисов и моделей (вывод для Waybar)
  ryo bench [модель]           Замер скорости (TTFT + tok/s) на RTX 5070
  ryo audit [--blocked] [-n N] История команд агента и срабатываний guard
  ryo guard [test "<cmd>"|edit] Проверка/редактирование фильтра безопасности
  ryo logs [magnitude|basalt|freehand|comfy|audit]
  ryo restart [all|mag|basalt|fh]     Перезапустить фоновые сервисы
  ryo update self|rollback     Обновить ryo из main или вернуть предыдущую версию
  ryo update                   Обновить Magnitude, FreeHand и ComfyUI
  ryo doctor [--json]          Полная диагностика стека (работает даже без presets.toml)
"""
    )


def _main_impl(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args and args[0] in ("-V", "--version"):
        print(f"ryo {__version__}")
        return 0
    if args and args[0] in ("-h", "--help", "help"):
        print_help()
        return 0

    if args and args[0] == "engine":
        cfg, cfg_error = load_config_safe()
        if cfg_error and args[1:2] in (["use"], ["benchmark"], ["setup"]):
            raise ValueError(cfg_error)
        return engine.command(cfg, args[1:])
    if args and args[0] == "apis":
        from . import catalog
        return catalog.search(args[1:])

    # `doctor` and `status` and `guard` work even when presets.toml is missing or broken
    if len(args) >= 2 and args[0] in ("freehand", "fh") and args[1] in ("security", "addons"):
        return cmd_freehand({}, args[1:])
    if args and args[0] == "doctor":
        cfg, cfg_error = load_config_safe()
        return cmd_doctor(cfg, cfg_error, args[1:])
    if args and args[0] in ("status", "st"):
        cfg, _ = load_config_safe()
        return cmd_status(cfg, args[1:])
    if args and args[0] == "guard":
        cfg, _ = load_config_safe()
        return cmd_guard(cfg, args[1:])
    if args and args[0] == "audit":
        cfg, _ = load_config_safe()
        return cmd_audit(cfg, args[1:])

    if args and args[0] == "update" and args[1:] in (["self"], ["rollback"]):
        if args[1] == "rollback" and basalt.selected():
            raise ValueError("Перед откатом переключись на Magnitude: ryo engine use magnitude")
        return cmd_update({}, args[1:])
    if args and args[0] == "backup":
        with freehand.config_lock():
            return maintenance.backup(args[1:])
    if args and args[0] == "dashboard":
        return panel.dashboard(load_config_safe()[0], args[1:])
    if args and args[0] == "menu":
        return launch_menu(args[1:])
    cfg = load_config()
    if not args or args[0] in ("web", "--tab", "--no-open", "--no-model"):
        return cmd_open(cfg, args)

    cmd, rest = args[0], args[1:]
    dispatch = {
        "mode": panel.mode,
        "settings": panel.settings,
        "freehand": cmd_freehand,
        "fh": cmd_freehand,
        "models": cmd_models,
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
        "bench": lambda c, r: bench.run_benchmark(c, r[0] if r else None),
        "logs": cmd_logs,
    }
    handler = dispatch.get(cmd)
    if not handler:
        err(f"Неизвестная команда: {cmd}")
        print_help()
        return 2
    return handler(cfg, rest)


def main(argv: list[str] | None = None) -> int:
    """Console entrypoint: Ctrl-C anywhere exits cleanly (130) without a traceback."""
    try:
        args = sys.argv[1:] if argv is None else argv
        result = _main_impl(args)
        if args and args[0] in {"engine", "backup", "mode", "settings", "update", "set", "preset", "models", "pull"}:
            maintenance.log_event(args[0], result)
        return result
    except (OSError, ValueError, EOFError, subprocess.CalledProcessError) as exc:
        err(str(exc))
        return 1
    except KeyboardInterrupt:
        print()
        warn("Прервано пользователем (Ctrl-C). Фоновые задачи — например, скачивание модели в Magnitude — продолжаются.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
