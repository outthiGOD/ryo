"""Switch the local engine only after validating the target. Keep remote connections intact."""
from __future__ import annotations

import fcntl
import json
import subprocess
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import basalt, bench, config, freehand, magnitude, systemd

MAG = config.SVC_MAGNITUDE
BASE = basalt.UNIT


def current():
    if config.engine_disabled():
        return "off"
    return "basalt" if basalt.selected() else "magnitude"


@contextmanager
def lock():
    config.state_dir().mkdir(mode=0o700, parents=True, exist_ok=True)
    with (config.state_dir() / "engine.lock").open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Уже выполняется операция с движком.") from None
        yield


def stop(unit):
    result = config.run_cmd(["systemctl", "--user", "stop", unit], timeout=90)
    if result.returncode or systemd.is_active(unit):
        raise ValueError(f"Не удалось остановить {unit}: {result.stderr.strip()}")


def unload(cfg):
    with lock():
        if config.engine_disabled():
            _stop_local_services()
            return
        if basalt.selected():
            if systemd.is_active(BASE):
                stop(BASE)
        else:
            magnitude.stop_model(cfg)


def select(name):
    if name == "off":
        basalt.write(config.engine_off_marker(), "off\n")
        basalt.marker().unlink(missing_ok=True)
        return
    if name == "basalt":
        basalt.write(basalt.marker(), "basalt\n")
    elif name == "magnitude":
        basalt.marker().unlink(missing_ok=True)
    else:
        raise ValueError(f"Неизвестный движок: {name}")
    config.engine_off_marker().unlink(missing_ok=True)


def _install_off_conditions():
    """Existing installations may still have FreeHand Wants=magnitude.service.

    Use a dedicated, ryo-owned drop-in rather than rewriting the user's unit or
    disabling its boot preference. Conditions survive FreeHand restart/reboot.
    """
    units = Path.home() / ".config/systemd/user"
    condition = "[Unit]\nConditionPathExists=!%h/.config/ryo/engine-off\n"
    for unit in (MAG, BASE):
        path = units / f"{unit}.d/91-ryo-engine-off.conf"
        if path.is_file() and path.read_text(encoding="utf-8") == condition:
            continue
        basalt.write(path, condition)
    result = config.run_cmd(["systemctl", "--user", "daemon-reload"], timeout=30)
    if result.returncode:
        raise ValueError("Не удалось обновить условия запуска локальных движков: " + result.stderr.strip())


def _stop_local_services():
    errors = []
    for unit in (BASE, MAG):
        # Stop installed units even while activating (is-active alone misses those).
        state = config.run_cmd(["systemctl", "--user", "show", "--property=LoadState", "--value", unit], timeout=10)
        if state.returncode or not state.stdout.strip():
            errors.append(f"Не удалось проверить {unit}: {state.stderr.strip()}")
        elif state.stdout.strip() != "not-found":
            try:
                stop(unit)
            except (ValueError, OSError) as exc:
                errors.append(str(exc))
        # Also report unexpected active units, rather than hiding them in off mode.
        if systemd.is_active(unit):
            errors.append(f"{unit} остаётся активным")
    if errors:
        raise ValueError("Режим off сохранён, но остановка не подтверждена: " + "; ".join(errors)
                         + ". Повтори ryo engine off после проверки сервисов.")


def _disable_locked():
    # No FreeHand config reads or writes; users choose their own subscription.
    _install_off_conditions()
    select("off")
    _stop_local_services()
    config.ok("Локальные движки отключены. FreeHand и ComfyUI не тронуты.")
    config.info("Выбери внешнее подключение в FreeHand. Локальные профили и модели сохранены.")
    return 0


def selected_download():
    if not systemd.is_active(MAG):
        return False
    for item in magnitude.cli_models():
        if not isinstance(item, dict):
            continue
        if transfer := magnitude.acquisition_progress(item):
            if transfer["state"] == "downloading":
                return True
            continue
        status = str(item.get("status") or item.get("state") or "")
        values = magnitude._collect_num_fields(item, ("progress", "percent"))
        percent = max((v for v in values if 0 <= v <= 100), default=None)
        if magnitude._state_from_signals(status, percent) == "downloading":
            return True
    return False


def validate(cfg, name):
    if config.magnitude_endpoint(cfg)[0] not in ("127.0.0.1", "localhost"):
        raise ValueError("Переключение поддерживает только локальный Magnitude.")
    if name not in ("basalt", "magnitude"):
        raise ValueError(f"Неизвестный движок: {name}")
    if name == "basalt":
        basalt.preflight()
    elif not config.find_bin("magnitude"):
        raise ValueError("Magnitude не установлен.")
    if name == "basalt" and selected_download():
        raise ValueError("Magnitude ещё скачивает модель. Дождись завершения загрузки.")
    if not systemd.is_active(MAG) and systemd.port_open(*config.magnitude_endpoint(cfg)[:2]):
        raise ValueError("Порт Magnitude занят процессом вне управления systemd.")


def activate(cfg, name):
    other = MAG if name == "basalt" else BASE
    if systemd.is_active(other):
        stop(other)
    select(name)
    if name == "basalt":
        basalt.start()
    else:
        magnitude.ensure_running(cfg)


@dataclass(frozen=True)
class Snapshot:
    selected: str
    magnitude: bool
    basalt: bool
    comfy: bool
    model: str | None


def snapshot():
    selected = current()
    mag = selected != "off" and systemd.is_active(MAG)
    base = selected != "off" and systemd.is_active(BASE)
    return Snapshot(selected, mag, base, systemd.is_active(config.SVC_COMFYUI),
                    magnitude.loaded_model_name() if mag else None)


def restore(cfg, prior):
    if prior.selected == "off":
        select("off")
        _stop_local_services()
        if prior.comfy and not systemd.is_active(config.SVC_COMFYUI):
            systemd.start(config.SVC_COMFYUI)
        return
    for unit, running in ((BASE, prior.basalt), (MAG, prior.magnitude)):
        if not running and systemd.is_active(unit):
            stop(unit)
    select(prior.selected)
    if prior.basalt and not systemd.is_active(BASE):
        basalt.start()
    if prior.magnitude and not systemd.is_active(MAG):
        magnitude.ensure_running(cfg)
    if prior.model and magnitude.loaded_model_name() != prior.model:
        result = config.run_cmd([magnitude.mag_bin(), "models", "load", prior.model])
        if result.returncode:
            config.warn(f"Не удалось повторно загрузить {prior.model}.")
    if prior.comfy and not systemd.is_active(config.SVC_COMFYUI):
        systemd.start(config.SVC_COMFYUI)


def switch(cfg, name, restart=False):
    with lock():
        if name == "off":
            return _disable_locked()
        return _switch_locked(cfg, name, restart=restart)


def _switch_locked(cfg, name, *, restart=False, preset=None):
    validate(cfg, name)
    freehand.read_config()
    prior = snapshot()
    try:
        if prior.comfy:
            stop(config.SVC_COMFYUI)
        if restart and name == "basalt" and prior.basalt:
            stop(BASE)
        activate(cfg, name)
        model = basalt.MODEL
        if name == "magnitude":
            if preset is not None:
                model = _prepare_gguf(cfg, preset)
            else:
                model = magnitude.resolve_model_id(cfg, config.load_state().get("active_model"))
                if not model:
                    model = magnitude.resolve_model_id(cfg, None)
        if preset is not None:
            freehand.sync_preset(cfg, preset, model)
        freehand.switch_engine(cfg, model)
        if preset is not None and name == "magnitude":
            config.save_state({**config.load_state(), "active_model": model})
    except (Exception, SystemExit, KeyboardInterrupt):
        restore(cfg, prior)
        raise
    config.ok(f"Локальный движок: {name}. Изменения FreeHand действуют для новых бесед.")
    return 0


def install_magnitude():
    """Use the publisher's CLI-only installer and keep an existing user unit."""
    if not config.find_bin("magnitude"):
        config.info("Скачиваю официальный установщик Magnitude…")
        with tempfile.TemporaryDirectory(prefix="ryo-tmp-", dir=config.temporary_dir()) as tmp:
            installer = Path(tmp) / "install.sh"
            subprocess.run(["curl", "--fail", "--location", "--proto", "=https", "--retry", "3",
                            "--output", str(installer), "https://magnitude.dev/install.sh"], check=True)
            subprocess.run(["sh", str(installer)], check=True)
    binary = config.find_bin("magnitude")
    if not binary:
        raise ValueError("Установщик завершился, но magnitude не найден.")
    subprocess.run([binary, "--version"], check=True)
    unit = Path.home() / ".config/systemd/user" / MAG
    if not unit.exists() and not unit.is_symlink():
        unit.parent.mkdir(parents=True, exist_ok=True)
        config._write_private(unit, b"""[Unit]
Description=Magnitude Local LLM Inference Engine (ryo)
ConditionPathExists=!%h/.config/ryo/engine-off
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
Environment="PATH=%h/.magnitude/bin:%h/.local/bin:/usr/local/bin:/usr/bin:/bin"
ExecStart=/usr/bin/env magnitude serve
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
""")
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", MAG], check=True)


def _prepare_gguf(cfg, preset):
    from . import cli
    ref = preset["hf_repo"]
    binary = magnitude.mag_bin()
    reserve = preset.get("vram_reserve", cfg["general"].get("default_vram_reserve", "2G"))
    cli._preset_vram(binary, str(reserve))
    model = magnitude.resolve_model_id(cfg, ref)
    wait = not model or any(
        isinstance(entry, dict) and (entry.get("modelId") or entry.get("id")) == model
        and (magnitude.acquisition_progress(entry) or {}).get("state") == "downloading"
        for entry in magnitude.cli_models()
    )
    if not model:
        free = config.system_resources(magnitude.magnitude_models_dir())["disk_free_gb"]
        if "Qwen4-35B-A3B-Uncensored-GGUF:AD-IQ3_S" in ref and free is not None and free < 30:
            raise ValueError(f"Недостаточно места для Qwen4 ({free} ГиБ). Освободи около 38 ГиБ.")
        config.info(f"Скачиваю {ref} через Magnitude…")
        result = config.run_cmd([binary, "models", "pull", ref, "--json"])
        if result.returncode:
            detail = (result.stderr or result.stdout or "").strip()[-600:]
            raise ValueError(f"Magnitude не смог скачать {ref}: {detail}")
        try:
            response = json.loads(result.stdout)
        except ValueError:
            response = {}
        canonical = response.get("modelId") if isinstance(response, dict) else None
        if isinstance(canonical, str) and canonical.startswith("hf:"):
            model = canonical
    if wait:
        if not cli.await_download_with_bar(model or ref, timeout_s=2 * 60 * 60):
            raise ValueError("Загрузка не подтверждена. Проверь ryo status и повтори установку.")
        model = model or magnitude.resolve_model_id(cfg, ref)
        if not model:
            raise ValueError(f"Не найден ID скачанной модели {ref}. Проверь ryo models list.")
    stage = magnitude.model_residency(model)
    if stage not in ("Loaded", "Loading") and (stage or not magnitude.is_model_loaded(model)):
        problem = cli.magnitude_load_model(model, str(preset.get("context", "128k")), preset.get("drafter"))
        if problem:
            raise ValueError(problem)
        stage = magnitude.model_residency(model) or stage
    if stage and stage != "Loaded":
        config.info("Ожидаю готовности модели Magnitude…")
        for attempt in range(300):
            time.sleep(1)
            stage = magnitude.model_residency(model)
            if stage == "Loaded":
                break
            if stage != "Loading" and attempt >= 3:
                raise ValueError(f"Magnitude не загрузил модель ({stage or 'нет данных'}). Проверь ryo logs magnitude.")
        else:
            raise ValueError("Истекло время ожидания модели. Проверь ryo logs magnitude.")
    return model


def setup(cfg, name):
    """An explicit setup action owns the lock through download, activation and profile update."""
    with lock():
        freehand.read_config()
        if config.magnitude_endpoint(cfg)[0] not in ("127.0.0.1", "localhost"):
            raise ValueError("Установка рассчитана на локальный Magnitude.")
        preset_name = config.load_state().get("active_preset") or cfg["general"].get("default_preset", "agent")
        preset = cfg["presets"].get(preset_name, {})
        if name == "basalt":
            if selected_download():
                raise ValueError("Дождись завершения загрузки Magnitude.")
            if not systemd.is_active(BASE):
                path = basalt.pack_path()
                if path and path.is_file():
                    basalt.check_pack(path)
                config.info("Устанавливаю Basalt и проверяю среду NVIDIA…")
                basalt.install(complete=True)
                if path and path.is_file():
                    config.info(f"Использую настроенный пакет {path.name}.")
                else:
                    basalt.pull("auto")
            return _switch_locked(cfg, name, preset=preset)
        ref = preset.get("hf_repo")
        if not isinstance(ref, str) or not ref.strip() or ref.startswith("-"):
            raise ValueError(f"Для пресета {preset_name} нужен hf_repo в presets.toml.")
        config.info(f"Устанавливаю Magnitude для пресета {preset_name}…")
        install_magnitude()
        return _switch_locked(cfg, name, preset=preset)


def compare(cfg, hint):
    with lock():
        config.require_local_engine()
        for name in ("basalt", "magnitude"):
            validate(cfg, name)
        prior = snapshot()
        if prior.comfy:
            raise ValueError("Перед сравнением останови ComfyUI: ryo comfy stop")
        if not hint:
            hint = config.load_state().get("active_model")
        started = False
        rows = []
        try:
            activate(cfg, "magnitude")
            model = magnitude.resolve_model_id(cfg, hint or prior.model)
            if not model:
                raise ValueError("Укажи установленную модель Magnitude: ryo engine benchmark ID")
            for name, base, mid in (("magnitude", config.magnitude_endpoint(cfg)[2], model),
                                    ("basalt", basalt.BASE, basalt.MODEL)):
                if name == "basalt":
                    activate(cfg, name)
                config.info(f"{name} · {mid} — прогрев и замер…")
                effort = "none" if name == "basalt" else "off"
                started = True
                bench.measure(base, mid, effort, limit=16)
                rows.append((name, mid, bench.sample(base, mid, effort)))
        finally:
            restore(cfg, prior)
            if started and prior.magnitude and not prior.model:
                magnitude.stop_model(cfg)
    print(f"Пакет Basalt: {basalt.pack_path()}")
    bench.table(rows)
    return 0


def status(args):
    selected = current()
    gpu = basalt.hardware()
    tier = basalt.recommend(gpu.get("vram_mib", 0))
    path = basalt.pack_path()
    running = systemd.is_active(BASE)
    report = {
        "selected": selected, "gpu": gpu,
        "magnitude": {"installed": bool(config.find_bin("magnitude")), "active": systemd.is_active(MAG)},
        "basalt": {"installed": basalt.binary().is_file(), "active": running,
                   "ready": selected != "off" and running and basalt.ready(),
                   "endpoint": basalt.BASE, "pack": str(path) if path else None},
        "recommended": basalt.filename(tier) if tier else None,
    }
    if "--json" in args:
        print(json.dumps(report, indent=2))
        return 0
    if selected == "off":
        print("* off        Локальные движки отключены; только FreeHand")
        if running or report["magnitude"]["active"]:
            config.warn("Сервис локального движка ещё активен. Проверь ryo engine off.")
    for name in ("magnitude", "basalt"):
        row = report[name]
        state = "запущен" if row["active"] else "остановлен" if row["installed"] else "не установлен"
        print(f"{'*' if selected == name else ' '} {name:10} {state}")
    ready = "да" if report["basalt"]["ready"] else "нет"
    print(f"Basalt: {path or 'нет пакета'} · {basalt.BASE} · готов: {ready}")
    if tier:
        print(f"GPU 0: {gpu['name']} · {gpu['vram_mib']} MiB · sm {gpu['capability']} · R{gpu['driver']}")
        print(f"По объёму VRAM: {basalt.filename(tier)} ({basalt.PACKS[tier][1]/2**30:.2f} GiB)")
        if gpu["capability"] != "12.0" or gpu["driver"] < 580:
            config.warn("Для запуска требуется sm_120 и драйвер R580+.")
    else:
        print("Нет данных GPU 0 или менее 6 ГБ VRAM. Автоподбор недоступен.")
    return 0


def command(cfg, args):
    try:
        match args:
            case [] | ["list" | "status" | "recommend"] | ["list" | "status" | "recommend", "--json"]:
                return status(args)
            case ["use", ("basalt" | "magnitude" | "off") as name]:
                return switch(cfg, name)
            case ["off"]:
                return switch(cfg, "off")
            case ["benchmark"] | ["benchmark", _]:
                return compare(cfg, args[1] if len(args) == 2 else None)
            case ["install", "basalt"]:
                with lock():
                    basalt.install()
            case ["install", "magnitude"]:
                with lock():
                    install_magnitude()
            case ["setup", ("basalt" | "magnitude") as name]:
                return setup(cfg, name)
            case ["configure", "basalt", path]:
                with lock():
                    basalt.configure(Path(path))
            case ["pull", "basalt"] | ["pull", "basalt", _]:
                with lock():
                    basalt.pull(args[2] if len(args) == 3 else "auto")
            case _:
                raise ValueError("ryo engine list|status|recommend|setup NAME|install NAME|configure basalt FILE|"
                                 "pull basalt [auto|6|8|12|16|24]|use basalt|use magnitude|use off|off|benchmark [ID]")
    except subprocess.CalledProcessError as exc:
        raise ValueError(f"Ошибка {exc.cmd[0]} (код {exc.returncode})") from exc
    return 0
