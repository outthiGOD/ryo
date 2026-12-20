"""Install the bundled FreeHand skills and MCP entries without claiming user files."""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from pathlib import Path

from . import __version__, config, freehand

BUNDLE = Path(__file__).with_name("skills")


def skills():
    license_text = (BUNDLE / "LICENSE-superpowers.txt").read_text(encoding="utf-8")
    result = {}
    for path in sorted(BUNDLE.glob("ryo-*.md")):
        text = path.read_text(encoding="utf-8")
        if "obra/superpowers" in text:
            text += f"\n<!--\n{license_text}\n-->\n"
        result[path.stem] = text
    for name in ("unslop", "public-apis"):
        path = BUNDLE / ("unslop/SKILL.md" if name == "unslop" else "public-apis.md")
        result[name] = path.read_text(encoding="utf-8")
    return result


def servers():
    # The current directory may be an untrusted repository. Use isolated Python.
    local = {name: {"command": sys.executable, "args": ["-I", "-m", "ryo.mcp", name]}
             for name in ("ryo-system", "ryo-git")}
    local["context-mode"] = {"command": sys.executable, "args": ["-I", "-m", "ryo.context_mode"]}
    return {**local, "context7": {"url": "https://mcp.context7.com/mcp"}}


def manifest():
    return config.config_dir() / "freehand-addons.json"


def fingerprint(item):
    raw = json.dumps(item, sort_keys=True).encode()
    return hashlib.sha256(raw).hexdigest()


def write(path: Path, text: str):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        staged.touch(mode=0o600)
        staged.write_text(text, encoding="utf-8")
        staged.replace(path)


def read_state():
    if not manifest().exists():
        return {}
    state = json.loads(manifest().read_text(encoding="utf-8"))
    if (not isinstance(state, dict) or not isinstance(state.get("owned", {}), dict)
            or not isinstance(state.get("disabled", []), list)
            or not all(isinstance(item, str) for item in state.get("disabled", []))):
        raise ValueError("Повреждён файл настроек дополнений FreeHand")
    return state


def unslop_assets(folder, owned, removing):
    """Manage each bundled reference independently, including binary examples."""
    source = BUNDLE / "unslop"
    for src in source.rglob("*"):
        if not src.is_file() or src.name == "SKILL.md":
            continue
        rel = src.relative_to(source)
        target = folder / rel
        key = "unslop/" + rel.as_posix()
        if any((folder / p).is_symlink() for p in (rel, *rel.parents)):
            continue
        if target.exists():
            if not target.is_file() or hashlib.sha256(target.read_bytes()).hexdigest() != owned.get(key):
                continue
            if removing:
                target.unlink()
        if removing:
            owned.pop(key, None)
            continue
        data = src.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if not target.exists() or digest != owned.get(key):
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
                staged = Path(tmp) / src.name
                staged.write_bytes(data)
                staged.replace(target)
            owned[key] = digest


def sync(action="auto", selection=None):
    """Update only previously managed content. Manual removals survive auto-upgrades."""
    with freehand.config_lock():
        state = read_state()
        if action == "auto" and state.get("version") == __version__ and state.get("python") == sys.executable:
            return []
        owned = state.get("owned", {})
        disabled = set(state.get("disabled", []))
        cfg_path = config.freehand_config_file()
        if action != "list" and any(path.is_symlink() for path in
                                    (cfg_path, cfg_path.with_suffix(".tmp"), cfg_path.with_suffix(".json.bak"))):
            raise ValueError("Конфигурация FreeHand содержит ссылку, автоматическая запись отменена")
        fh = freehand.read_config()
        current = fh.get("mcp_servers", {})
        if not isinstance(current, dict):
            raise ValueError("mcp_servers должен быть объектом JSON")
        before = current.copy()
        docs = skills()
        plugins = servers()
        entries = {**docs, **plugins}
        if selection is not None and selection not in entries:
            raise ValueError(f"Неизвестное дополнение: {selection}")
        root = config.freehand_dir() / "skills"
        rows = []
        for name, desired in entries.items():
            if selection and name != selection:
                continue
            is_skill = name in docs
            path = root / name / "SKILL.md"
            if is_skill and (root.is_symlink() or path.parent.is_symlink() or path.is_symlink()):
                rows.append(f"{name}: символическая ссылка, пропущено")
                continue
            if is_skill:
                exists = path.exists()
                actual = path.read_text(encoding="utf-8") if exists else None
            else:
                exists = name in current
                actual = current.get(name)
            managed = exists and owned.get(name) == fingerprint(actual)
            if action == "list":
                if exists:
                    status = "установлено" if managed else "пользовательское"
                else:
                    status = "отключено" if name in disabled else "нет"
                rows.append(f"{name}: {status}")
                continue
            if action == "remove":
                disabled.add(name)
            elif action == "install":
                disabled.discard(name)
            elif name in owned and not exists:
                disabled.add(name)

            if exists and not managed:
                rows.append(f"{name}: пользовательская версия сохранена")
                continue
            if name == "unslop":
                unslop_assets(path.parent, owned, name in disabled)
            if name in disabled:
                if managed:
                    if is_skill:
                        path.unlink()
                    else:
                        del current[name]
                owned.pop(name, None)
                rows.append(f"{name}: отключено")
                continue
            if actual != desired:
                if is_skill:
                    write(path, desired)
                else:
                    current[name] = desired
            owned[name] = fingerprint(desired)
            rows.append(f"{name}: установлено")
        if action != "list":
            if before != current:
                fh["mcp_servers"] = current
                freehand.write_config(fh)
            data = {"version": __version__ if not selection else state.get("version"),
                    "python": sys.executable if not selection else state.get("python"),
                    "owned": owned, "disabled": sorted(disabled)}
            write(manifest(), json.dumps(data, indent=2) + "\n")
        return rows


def ensure_defaults():
    try:
        state = read_state()
        if state.get("version") != __version__ or state.get("python") != sys.executable:
            sync()
    except (OSError, ValueError) as exc:
        config.warn(f"Не удалось настроить дополнения FreeHand: {exc}")


def command(args):
    if args == ["sync"]:
        for row in sync("sync"):
            print(row)
        return 0
    action = args[0] if args else "list"
    if action not in ("list", "install", "remove") or len(args) > 2:
        raise ValueError("ryo fh addons [list|sync|install|remove] [имя]")
    for row in sync(action, args[1] if len(args) > 1 else None):
        print(row)
    if action != "list":
        print("Открой новую сессию FreeHand для применения изменений.")
    return 0
