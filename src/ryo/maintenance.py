"""Private configuration snapshots, model checks and local diagnostics."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
import hashlib
import json
import logging
import re
import shutil
import tempfile
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import basalt, config, magnitude


def log_event(action: str, result: int) -> None:
    """Never include command arguments, URLs or model prompts in the event log."""
    try:
        root = config.state_dir()
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(RotatingFileHandler(root / "operations.log", maxBytes=1024**2,
                                         backupCount=3, encoding="utf-8")) as handler:
            handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
            logger = logging.Logger("ryo")
            logger.addHandler(handler)
            logger.info("%s exit=%d", action, result)
    except OSError:
        pass


def targets():
    return {
        "presets.toml": config.presets_file(),
        "guard-extra.txt": config.extra_rules_file(),
        "security-level": config.config_dir() / "security-level",
        "freehand.json": config.freehand_config_file(),
        "magnitude.json": config.magnitude_config_file(),
        "basalt.json": config.config_dir() / "basalt.json",
        "AGENTS.md": config.freehand_agents_file(),
    }


def snapshots():
    return config.state_dir() / "backups"


def snapshot() -> str:
    root = snapshots()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    with tempfile.TemporaryDirectory(prefix="ryo-tmp-", dir=root) as tmp:
        folder = Path(tmp)
        hashes = {}
        for name, path in targets().items():
            if path.is_file() and not path.is_symlink():
                data = path.read_bytes()
                (folder / name).write_bytes(data)
                hashes[name] = hashlib.sha256(data).hexdigest()
        if not hashes:
            raise ValueError("Нет файлов для резервирования.")
        (folder / "manifest.json").write_text(json.dumps(hashes))
        folder.rename(root / stamp)
    return stamp


def restore(stamp: str) -> None:
    if not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9]{6}", stamp):
        raise ValueError("Некорректный ID копии")
    folder = snapshots() / stamp
    manifest = json.loads((folder / "manifest.json").read_text())
    paths = targets()
    if not isinstance(manifest, dict) or not manifest or not manifest.keys() <= paths.keys():
        raise ValueError("Некорректный список файлов")
    files = {}
    for name, digest in manifest.items():
        data = (folder / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != digest or paths[name].is_symlink():
            raise ValueError(f"Изменён файл или обнаружена ссылка: {name}")
        files[paths[name]] = data
    if any(p.is_file() for p in paths.values()):
        print("Копия перед восстановлением:", snapshot())
    for path, data in files.items():
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="ryo-tmp-", dir=path.parent) as tmp:
            staged = Path(tmp) / path.name
            staged.touch(mode=0o600)
            staged.write_bytes(data)
            staged.replace(path)


def backup(args):
    if args == ["create"]:
        print("Создана копия:", snapshot())
    elif not args or args == ["list"]:
        print("Каталог:", snapshots())
        for item in sorted(snapshots().glob("*/manifest.json"), reverse=True):
            print(item.parent.name)
    elif len(args) == 3 and args[0] == "restore" and args[2] == "--yes":
        restore(args[1])
        print("Файлы восстановлены. Перезапусти затронутые сервисы.")
    else:
        raise ValueError("ryo backup create | list | restore ID --yes")
    return 0


def verify_models(root: Path) -> list[str]:
    """Check GGUF headers and shard continuity without loading weights."""
    issues = []
    groups = {}
    count = 0
    for path in root.rglob("*.gguf"):
        count += 1
        try:
            with path.open("rb") as stream:
                header = stream.read(24)
            if len(header) < 24 or header[:4] != b"GGUF":
                issues.append(f"{path}: неверный заголовок")
        except OSError as exc:
            issues.append(str(exc))
        match = re.fullmatch(r"(.+)-(\d{5})-of-(\d{5})\.gguf", path.name)
        if match:
            name, number, total = match.groups()
            groups.setdefault((path.parent / name, int(total)), set()).add(int(number))
    for (name, total), parts in groups.items():
        if not total or len(parts) != total or min(parts) != 1 or max(parts) != total:
            issues.append(f"{name}: проверь номера частей ({len(parts)} из {total})")
    return issues if count else ["Файлы GGUF не найдены"]


def deep_checks(cfg, add):
    if config.engine_disabled() or basalt.selected():
        add("models_dir", None, "Magnitude не выбран; каталог GGUF не требуется")
        add("gguf", None, "проверка GGUF пропущена")
    else:
        root = magnitude.magnitude_models_dir()
        add("models_dir", root.is_dir(), str(root))
        if root.is_dir():
            issues = verify_models(root)
            add("gguf", not issues, "; ".join(issues[:5]) or "Заголовки и номера частей в порядке")
    for name in ("zenity", "ryo-guard", "ryo-audit"):
        path = shutil.which(name)
        add(name, bool(path), path or "не найден в PATH")
    for name, preset in cfg["presets"].items():
        try:
            if not isinstance(preset, dict):
                raise ValueError("ожидается таблица")
            config.parse_context_tokens(preset.get("context"))
            if not 0 <= float(preset.get("temperature", 0)) <= 2:
                raise ValueError("температура вне диапазона")
        except (ValueError, TypeError) as exc:
            add(f"preset/{name}", False, str(exc))
        else:
            add(f"preset/{name}", True, "OK")
