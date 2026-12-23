"""Install the bundled FreeHand skills and MCP entries without claiming user files."""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

from . import __version__, addon_conflicts as conflicts, config, freehand, local_tools

BUNDLE = Path(__file__).with_name("skills")
OPTIONAL = frozenset({"ryo-table-check", "ryo-config-merge", "ryo-release-notes", "ryo-handoff", *local_tools.TOOLS})
EXPECTED_TOOLS = {
    **{name: set(tools) for name, tools in local_tools.TOOLS.items()},
    "ryo-system": {"services", "resources"},
    "ryo-git": {"status", "changes", "history"},
    "context-mode": {"ctx_index", "ctx_search", "ctx_stats"},
    "context7": {"resolve-library-id", "query-docs"},
}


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
             for name in ("ryo-system", "ryo-git", *local_tools.TOOLS)}
    local["context-mode"] = {"command": sys.executable, "args": ["-I", "-m", "ryo.context_mode"]}
    return {**local, "context7": {"url": "https://mcp.context7.com/mcp"}}


def commands():
    # Native FreeHand command template, not an executable hook or third-party package.
    return {"ryo-handoff": """---
description: Краткая сводка текущей работы для следующего сеанса без записи файлов.
---
Подготовь в чате краткую передачу дела по материалам текущего диалога:
цель, что изменено, чем проверено, что осталось неизвестным и следующий шаг.
Отделяй проверенные результаты от предположений; не выдумывай выполненные команды.
Не запускай инструменты, не записывай файлы, не включай секреты и личные данные.
Тема или акцент: $ARGUMENTS
"""}


def manifest():
    return config.config_dir() / "freehand-addons.json"


def fingerprint(item):
    raw = json.dumps(item, sort_keys=True).encode()
    return hashlib.sha256(raw).hexdigest()


def write(path: Path, text: str):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ryo-tmp-", dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        staged.touch(mode=0o600)
        staged.write_text(text, encoding="utf-8")
        staged.replace(path)


def read_state():
    if manifest().is_symlink() or manifest().parent.is_symlink():
        raise ValueError("Манифест дополнений содержит символическую ссылку")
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
            with tempfile.TemporaryDirectory(prefix="ryo-tmp-", dir=target.parent) as tmp:
                staged = Path(tmp) / src.name
                staged.write_bytes(data)
                staged.replace(target)
            owned[key] = digest


def sync(action="auto", selection=None):
    """Update only previously managed content. Manual removals survive auto-upgrades."""
    if any(p.is_symlink() for p in (config.freehand_dir(), config.freehand_lock_file(), manifest(), manifest().parent)):
        raise ValueError("Настройки дополнений содержат символическую ссылку, операция отменена")
    with freehand.config_lock():
        state = read_state()
        if action == "auto" and state.get("version") == __version__ and state.get("python") == sys.executable:
            return []
        owned = state.get("owned", {})
        disabled = set(state.get("disabled", []))
        cfg_path = config.freehand_config_file()
        if any(path.is_symlink() for path in
                                    (cfg_path, cfg_path.with_suffix(".tmp"), cfg_path.with_suffix(".json.bak"))):
            raise ValueError("Конфигурация FreeHand содержит ссылку, автоматическая запись отменена")
        fh = freehand.read_config()
        current = fh.get("mcp_servers", {})
        if not isinstance(current, dict):
            raise ValueError("mcp_servers должен быть объектом JSON")
        before = current.copy()
        docs = skills()
        shortcuts = commands()
        registry = servers()
        entries = {**docs, **registry, **shortcuts}
        local_skills = conflicts.skill_paths(config.freehand_dir() / "skills", set(docs) | set(shortcuts))
        local_commands = conflicts.command_paths([config.freehand_dir() / "commands"], set(docs) | set(shortcuts))
        if selection is not None and selection not in entries:
            raise ValueError(f"Неизвестное дополнение: {selection}")
        rows = []
        for name, desired in entries.items():
            if selection and name != selection:
                continue
            key = "command/" + name if name in shortcuts else name
            path = None
            if name in docs:
                path = config.freehand_dir() / "skills" / name / "SKILL.md"
            elif name in shortcuts:
                path = config.freehand_dir() / "commands" / (name + ".md")
            if path is not None:
                if any(p.is_symlink() for p in (path, path.parent, path.parent.parent)):
                    rows.append(f"{name}: символическая ссылка, пропущено")
                    continue
                exists = path.exists()
                if exists and not path.is_file():
                    rows.append(f"{name}: не обычный файл, пропущено")
                    continue
                try:
                    actual = path.read_text(encoding="utf-8") if exists else None
                except UnicodeError:
                    rows.append(f"{name}: пользовательская версия сохранена")
                    continue
            else:
                exists = name in current
                actual = current.get(name)
            managed = exists and owned.get(key) == fingerprint(actual)
            aliases = conflicts.server_aliases(name, actual if exists else desired, current) if name in registry else []
            shadows = ([p for p in local_skills[name] if p != path] if name in docs or name in shortcuts else [])
            if name in shortcuts or name in docs:
                shadows.extend(p for p in local_commands[name] if p != path)
            if action == "list":
                if exists:
                    status = "установлено" if managed else "пользовательское"
                else:
                    status = "отключено" if name in disabled else ("по выбору (не установлено)" if name in OPTIONAL else "нет")
                if aliases:
                    status += "; совпадающая конфигурация MCP: " + conflicts.alias_text(aliases)
                if shadows:
                    status += "; совпадающее/возможное имя навыка/команды: " + ", ".join(repr(str(p)) for p in shadows)
                rows.append(f"{name}: {status}")
                continue
            if action == "remove":
                disabled.add(name)
            elif action == "install" and (name not in OPTIONAL or selection == name):
                disabled.discard(name)
            elif key in owned and not exists:
                disabled.add(name)

            # Keep canonical existing entries, since bundled skills refer to their
            # names. Never claim/remove a user alias. Do not create a second
            # equivalent MCP connection or mask a user's same-named shortcut.
            if not exists and name not in disabled and (aliases or shadows):
                reason = ("совпадающая конфигурация MCP: " + conflicts.alias_text(aliases) if aliases else
                          "совпадающее имя пользовательского навыка/команды")
                if action == "install" and selection == name:
                    raise ValueError(f"{name}: не подключено повторно ({reason}). Пользовательская конфигурация сохранена.")
                rows.append(f"{name}: не подключено повторно ({reason})")
                continue
            if name in OPTIONAL and not exists and key not in owned and name not in disabled and not (action == "install" and selection == name):
                rows.append(f"{name}: по выбору (не установлено)")
                continue
            if exists and not managed:
                rows.append(f"{name}: пользовательская версия сохранена; ryo не может отключить её" if name in disabled else
                            f"{name}: пользовательская версия сохранена")
                continue
            if name == "unslop":
                unslop_assets(path.parent, owned, name in disabled)
            if name in disabled:
                if managed:
                    if path is not None:
                        path.unlink()
                    else:
                        del current[name]
                owned.pop(key, None)
                rows.append(f"{name}: отключено")
                continue
            if actual != desired:
                if path is not None:
                    write(path, desired)
                else:
                    current[name] = desired
            owned[key] = fingerprint(desired)
            info = f"{name}: установлено"
            if aliases:
                info += "; совпадающая конфигурация MCP: " + conflicts.alias_text(aliases)
            if shadows:
                info += "; совпадающее имя пользовательского навыка/команды"
            rows.append(info)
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


def check(*, online=False):
    """Ask the installed FreeHand client what it can discover. Never invoke custom servers."""
    # FreeHand may resolve a same-named server from a different home or an ACP session.
    # Never probe a config other than the one whose ownership we verify below.
    if os.environ.get("FREEHAND_SESSION") or (os.environ.get("FREEHAND_HOME") and
            Path(os.environ["FREEHAND_HOME"]).resolve() != config.freehand_dir().resolve()):
        raise ValueError("Запусти проверку дополнений вне сессии FreeHand, со стандартным каталогом ~/.freehand.")
    if any(p.is_symlink() for p in (config.freehand_dir(), config.freehand_config_file(), config.freehand_lock_file(),
                                    config.freehand_dir() / "skills", config.freehand_dir() / "commands")):
        raise ValueError("Конфигурация FreeHand содержит ссылку, проверка отменена")
    client = config.find_bin("freehand")
    if not client:
        raise ValueError("Не найден freehand. Установи FreeHand через install.sh.")
    # Same lock as FreeHand config updates: check checks ownership under a
    # stable registry for cooperating clients. Does not protect direct manual
    # edits to the JSON file.
    with freehand.config_lock():
        return _check_locked(client, online)


def _check_locked(client, online):
    state = read_state()
    fh = freehand.read_config()
    current = fh.get("mcp_servers", {})
    if not isinstance(current, dict):
        raise ValueError("mcp_servers должен быть объектом JSON")
    result = config.run_cmd([client, "skills"], timeout=15)
    if result.returncode:
        raise ValueError("Не удалось получить список навыков через freehand skills.")
    lines = result.stdout.splitlines()
    found = {line.split()[0]: lines[i+1].strip() for i, line in enumerate(lines[:-1])
             if line.strip() and not line.startswith(" ") and lines[i+1].startswith("    ")}
    failed = False
    owned = state.get("owned", {})
    disabled = set(state.get("disabled", []))
    docs = skills()
    shortcuts = commands()
    names = set(docs) | set(shortcuts)
    fdir = config.freehand_dir()
    user_skills = conflicts.skill_paths(fdir / "skills", names)
    roots = conflicts.cwd_scopes(fh)
    for scope in roots:
        for folder in (scope / ".agents/skills", scope / ".freehand/skills"):
            for name, paths in conflicts.skill_paths(folder, names).items():
                user_skills[name].extend(p for p in paths if p not in user_skills[name])
    commands_found = conflicts.command_paths([fdir / "commands", *[p / ".freehand/commands" for p in roots]], names)
    for name in docs:
        path = fdir / "skills" / name / "SKILL.md"
        actual = found.get(name)
        exists = any(p.is_symlink() for p in (path.parent, path)) or path.exists()
        if exists and (not path.is_file() or path.parent.is_symlink() or path.is_symlink()):
            print(f"{name}: пользовательский файл/ссылка, проверка пропущена")
            continue
        matches = user_skills[name]
        if not exists and (actual or commands_found[name]):
            print(f"{name}: активен другой навык/команда ({actual or commands_found[name][-1]}), управляемой копии нет")
            continue
        if not exists and (name in OPTIONAL and name not in owned or name in disabled):
            print(f"{name}: " + ("отключено" if name in disabled else "по выбору (не установлено)"))
            continue
        if not exists:
            print(f"{name}: FreeHand не видит навык по пути {path}")
            failed = True
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            print(f"{name}: пользовательский файл не удалось проверить")
            continue
        if owned.get(name) != fingerprint(text):
            print(f"{name}: пользовательская версия, проверка пропущена (не отключена)")
            continue
        if name in disabled:
            print(f"{name}: отмечен отключённым, но файл остался; выполни ryo fh addons remove {name}")
            failed = True
        if actual != str(path):
            print(f"{name}: перекрыт в текущем каталоге ({actual})" if actual else f"{name}: FreeHand не видит навык по пути {path}")
            failed = True
        elif len(matches) > 1:
            print(f"{name}: несколько навыков объявляют одно имя, активен {path}")
            failed = True
        elif commands_found[name]:
            print(f"{name}: навык найден, но /{name} перекрывает команда {commands_found[name][-1]}")
            failed = True
        else:
            print(f"{name}: найден в FreeHand")
    for name, spec in servers().items():
        actual = current.get(name)
        aliases = conflicts.server_aliases(name, actual if name in current else spec, current)
        if aliases and name in current:
            print(f"{name}: совпадающая конфигурация MCP у {conflicts.alias_text(aliases)}; пользовательские записи сохранены")
            failed = True
        if name not in current:
            if name in disabled:
                print(f"{name}: отключено")
                if aliases:
                    print(f"{name}: совпадающий MCP всё ещё подключён как {conflicts.alias_text(aliases)}")
                    failed = True
            elif aliases:
                print(f"{name}: не подключён повторно, совпадающий MCP: {conflicts.alias_text(aliases)}")
            elif name in OPTIONAL and name not in owned:
                print(f"{name}: по выбору (не установлено)")
            else:
                print(f"{name}: отсутствует в конфигурации")
                failed = True
        elif owned.get(name) != fingerprint(actual):
            print(f"{name}: пользовательская настройка, запуск пропущен (не отключена)")
        elif name in disabled:
            print(f"{name}: отмечен отключённым, но подключение осталось; выполни ryo fh addons remove {name}")
            failed = True
        elif current[name] != spec:
            print(f"{name}: устаревшая команда, выполни ryo fh addons sync")
            failed = True
        elif name == "context7" and not online:
            print("context7: сетевой запрос пропущен, для проверки добавь --online")
        else:
            reply = config.run_cmd([client, "mcp", "tools", name], timeout=20)
            tools = {row.split()[0] for row in reply.stdout.splitlines() if row.strip()}
            missing = EXPECTED_TOOLS[name] - tools
            if reply.returncode or missing:
                hint = " Проверь Node.js ≥ 24.15." if name == "context-mode" else ""
                print(f"{name}: ошибка MCP (код {reply.returncode}), нет инструментов {', '.join(sorted(missing))}.{hint}")
                failed = True
            else:
                print(f"{name}: доступны {', '.join(sorted(EXPECTED_TOOLS[name]))}")
    for name in shortcuts:
        path = fdir / "commands" / (name + ".md")
        if path.parent.is_symlink() or path.is_symlink() or (path.exists() and not path.is_file()):
            print(f"{name}: ссылка или не обычный файл, проверка пропущена")
            continue
        actual = commands_found[name][-1] if commands_found[name] else None
        if not path.exists():
            if actual or name in found:
                print(f"{name}: активна другая команда/навык ({actual or found[name]}), управляемой копии нет")
            elif name in disabled or "command/" + name not in owned:
                print(f"{name}: " + ("отключено" if name in disabled else "по выбору (не установлено)"))
            else:
                print(f"{name}: файл команды отсутствует")
                failed = True
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            print(f"{name}: пользовательскую команду не удалось проверить")
            continue
        if owned.get("command/" + name) != fingerprint(text):
            print(f"{name}: пользовательская команда, проверка пропущена (не отключена)")
        elif actual != path:
            print(f"{name}: /{name} перекрыта командой {actual}")
            failed = True
        elif len(commands_found[name]) > 1 or name in found:
            print(f"{name}: несколько команд/навыков объявляют /{name}, активна {path}")
            failed = True
        else:
            print(f"{name}: найден файл команды /{name}")
    return int(failed)


def command(args):
    if args in (["check"], ["check", "--online"]):
        return check(online="--online" in args)
    if args == ["sync"]:
        for row in sync("sync"):
            print(row)
        return 0
    action = args[0] if args else "list"
    if action not in ("list", "install", "remove") or len(args) > 2:
        raise ValueError("ryo fh addons [list|sync|install|remove] [имя] или check [--online]")
    for row in sync(action, args[1] if len(args) > 1 else None):
        print(row)
    if action != "list":
        print("Открой новую сессию FreeHand для применения изменений.")
    return 0
