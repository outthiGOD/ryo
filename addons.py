#!/usr/bin/env python3
"""Install reviewed FreeHand extensions from a content-pinned GitHub catalog.

No fetched skill code is executed. Local Time and MarkItDown are installed from locked wheels by default;
Context7 and Context Mode require a separate explicit request.
"""
from __future__ import annotations

import argparse
import contextlib
from concurrent.futures import ThreadPoolExecutor
import fcntl
from functools import lru_cache
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath
from urllib.parse import quote

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent
LIMIT = 2 * 1024 * 1024
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}\Z")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
HEX = re.compile(r"[a-f0-9]{64}\Z")
COMMIT = re.compile(r"[a-f0-9]{40}\Z")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(value):
    return digest(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def home():
    path = Path(os.environ.get("FREEHAND_HOME") or Path.home() / ".freehand").expanduser().absolute()
    if ".." in path.parts:
        raise ValueError("FREEHAND_HOME должен быть задан без ..")
    return safe(path)


def state_file():
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state").expanduser().absolute()
    if ".." in base.parts:
        raise ValueError("XDG_STATE_HOME должен быть задан без ..")
    safe(base)
    suffix = "" if home() == Path.home() / ".freehand" else "-" + digest(str(home()).encode())[:16]
    return base / "ryo-freehand" / f"addons-state{suffix}.json"


def check_context():
    marker = Path.home().resolve() / ".local/share/ryo-freehand-only/.ryo-freehand-runtime-v1.json"
    state = read_json(marker)
    expected = [str(home().resolve()), str(Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state").expanduser().resolve())]
    if state.get("owner") != "ryo-freehand-only-v1" or state.get("addon_context") != expected:
        raise ValueError("Сначала установите Ryo FreeHand-only для текущих FREEHAND_HOME и XDG_STATE_HOME")


def safe(path):
    # Reject symlinks in the relevant path *before* opening/writing any file.
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError(f"Символическая ссылка: операция отменена ({path.name})")
    return path


def read_json(path):
    safe(path)
    if not path.exists():
        return {}
    if not path.is_file() or path.stat().st_size > LIMIT:
        raise ValueError(f"Некорректный файл {path.name}")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Ожидался JSON-объект: {path.name}")
    return value


def write(path, data):
    safe(path)
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".ryo-addon-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def write_json(path, value):
    write(path, (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode())


def relative(text):
    if not isinstance(text, str) or not text or "\\" in text:
        raise ValueError("Недопустимый путь каталога")
    path = PurePosixPath(text)
    if path.is_absolute() or any(part in ("", ".", "..") for part in text.split("/")):
        raise ValueError("Недопустимый путь каталога")
    return path


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("Переадресация источника запрещена")


def fetch(repo, commit, file):
    if "content" in file:
        data = file["content"].encode("utf-8")
        if len(data) > LIMIT or digest(data) != file["sha256"]:
            raise ValueError("Проверка локального Markdown не пройдена")
        return data
    if not REPO.fullmatch(repo) or not COMMIT.fullmatch(commit):
        raise ValueError("Источник должен быть закреплён на GitHub commit SHA")
    path = relative(file["path"])
    if not HEX.fullmatch(file["sha256"]):
        raise ValueError("Нет SHA256 для файла")
    return fetch_remote(repo, commit, str(path), file["sha256"])


@lru_cache(maxsize=64)
def fetch_remote(repo, commit, path, sha256):
    # Reuse an identical verified source (notably shared license files) only within one install.
    url = f"https://raw.githubusercontent.com/{repo}/{commit}/{quote(path, safe='/')}"
    request = urllib.request.Request(url, headers={"User-Agent": "ryo-freehand-addons/1", "Accept": "text/plain"})
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=30) as response:
        data = response.read(LIMIT + 1)
    if len(data) > LIMIT or digest(data) != sha256:
        raise ValueError(f"Проверка SHA256 не пройдена: {repo}/{path}")
    data.decode("utf-8")  # The catalog contains only reviewed text, never executables.
    return data


def skill_name(path):
    safe(path)
    if not path.is_file():
        return None
    with path.open(encoding="utf-8", errors="replace") as f:
        lines = f.read(8000).splitlines()
    name = None
    key = None
    if lines and lines[0].strip() == "---":
        for line in lines[1:]:
            if line.strip() == "---":
                break
            if key and line[:1] in (" ", "\t"):
                if key == "name":
                    name = ((name or "") + " " + line.strip()).strip()
                continue
            item, sep, value = line.partition(":")
            if not sep or not item.strip() or item.lstrip().startswith("#"):
                continue
            key, value = item.strip(), value.strip()
            if key == "name":
                name = "" if value in (">", "|", ">-", "|-") else value.strip("\"'")
    return (name or path.parent.name).casefold()


def catalog():
    value = read_json(ROOT / "addons.lock.json")
    if value.get("schema") != 1:
        raise ValueError("Неизвестная версия каталога")
    names = set()
    capabilities = set()
    for kind in ("skills", "commands", "mcp"):
        entries = value.get(kind)
        if not isinstance(entries, list):
            raise ValueError(f"Неверный каталог: {kind}")
        for entry in entries:
            name, capability = entry["name"], entry["capability"]
            if not NAME.fullmatch(name) or name in names or capability in capabilities:
                raise ValueError(f"Повторяющееся имя или назначение: {name}")
            names.add(name)
            capabilities.add(capability)
            if kind == "skills":
                targets = [str(relative(item["target"])) for item in entry["files"]]
                if "SKILL.md" not in targets or len(set(targets)) != len(targets):
                    raise ValueError(f"Неверные файлы навыка: {name}")
                if any(Path(target).suffix.lower() not in {".md", ".txt"} for target in targets):
                    raise ValueError("Каталог допускает только текстовые файлы")
    return value


def load_state():
    state = read_json(state_file())
    if not state:
        return {"home": str(home()), "files": {}, "mcp": {}, "disabled": []}
    if state.get("home") != str(home()) or not isinstance(state.get("files"), dict) or not isinstance(state.get("mcp"), dict):
        raise ValueError("Повреждён манифест дополнений или другой FREEHAND_HOME")
    if not isinstance(state.get("disabled", []), list) or not all(isinstance(v, str) for v in state.get("disabled", [])):
        raise ValueError("Повреждён список отключённых MCP")
    state.setdefault("disabled", [])
    for key, value in state["files"].items():
        p = relative(key)
        if len(p.parts) < 2 or p.parts[0] not in {"skills", "commands"} or not HEX.fullmatch(value):
            raise ValueError("Повреждён манифест дополнений")
    if any(not NAME.fullmatch(key) or not HEX.fullmatch(value) for key, value in state["mcp"].items()):
        raise ValueError("Повреждён манифест MCP")
    return state


@contextlib.contextmanager
def lock():
    p = safe(home() / "config.lock")
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(p, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def save(state):
    write_json(state_file(), state)


def collisions(name, target, aliases=()):
    names = {name.casefold(), *(s.casefold() for s in aliases)}
    for root in (home() / "skills", home() / "commands"):
        safe(root)
    # FreeHand follows symlinked skills; unknown names cannot safely be deduplicated.
    if any(p.is_symlink() or p.parent.is_symlink() for p in (home() / "skills").glob("*/SKILL.md")):
        print("Пользовательская символическая ссылка навыка: автоматическое подключение пропущено")
        return True
    for path in (home() / "skills").glob("*/SKILL.md"):
        if path.parent != target and (skill_name(path) in names or path.parent.name.casefold() in names):
            return True
    for path in (home() / "commands").glob("*.md"):
        if path != target and path.stem.casefold() in names:
            return True
    return False


def install_skill(entry, state):
    name = entry["name"]
    target = safe(home() / "skills" / name)
    if collisions(name, target, entry.get("aliases", [])):
        print(f"{name}: пропущен (существующий навык/команда)")
        return
    if target.exists():
        all_owned = target.is_dir() and all(
            (target / file["target"]).is_file() and not (target / file["target"]).is_symlink()
            and digest(safe(target / file["target"]).read_bytes()) == state["files"].get(f"skills/{name}/{file['target']}")
            for file in entry["files"])
        print(f"{name}: {'уже установлен' if all_owned else 'пользовательская версия сохранена'}")
        return
    # Download the entire text-only skill to memory before touching FreeHand.
    # A larger catalog can take minutes on high-latency links. Fetch a few
    # independent text assets concurrently, still verify every hash before publishing.
    def read(file):
        return str(relative(file["target"])), fetch(entry["repo"], entry["commit"], file)
    with ThreadPoolExecutor(max_workers=min(4, len(entry["files"]))) as pool:
        data = dict(pool.map(read, entry["files"]))
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix=".ryo-addon-", dir=target.parent) as temp:
        stage = Path(temp) / name
        stage.mkdir()
        for rel, content in data.items():
            write(stage / rel, content)
        if target.exists() or target.is_symlink():
            raise ValueError(f"Навык {name} появился во время установки")
        stage.rename(target)
    for rel, content in data.items():
        state["files"][f"skills/{name}/{rel}"] = digest(content)
    save(state)
    print(f"{name}: установлен")


def install_command(entry, state):
    name = entry["name"]
    target = safe(home() / "commands" / (name + ".md"))
    key = f"commands/{name}.md"
    if collisions(name, target, entry.get("aliases", [])):
        print(f"/{name}: пропущена (совпадающее имя)")
        return
    if target.exists():
        owned = target.is_file() and digest(target.read_bytes()) == state["files"].get(key)
        print(f"/{name}: {'уже установлена' if owned else 'пользовательская версия сохранена'}")
        return
    data = entry["content"].encode("utf-8")
    if digest(data) != entry["sha256"]:
        raise ValueError(f"Проверка команды {name} не пройдена")
    write(target, data)
    state["files"][key] = digest(data)
    save(state)
    print(f"/{name}: установлена")


def config_servers():
    path = home() / "config.json"
    cfg = read_json(path)
    servers = cfg.get("mcp_servers", {})
    if not isinstance(servers, dict):
        raise ValueError("mcp_servers должен быть JSON-объектом; настройки сохранены")
    return path, cfg, servers


def equivalent(server, entry):
    if not isinstance(server, dict):
        return False
    spec = entry["spec"]
    if "url" in spec and isinstance(server.get("url"), str) and server["url"].rstrip("/") == spec["url"].rstrip("/"):
        return True
    values = [server.get("command"), *(server.get("args") if isinstance(server.get("args"), list) else [])]
    return any(isinstance(v, str) and any(x in v for x in entry.get("package_markers", [])) for v in values)


def time_module():
    # Python -I intentionally excludes the script directory; load only our own installed asset.
    source = safe(ROOT / "install_time.py")
    spec = importlib.util.spec_from_file_location("ryo_time_install", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def runtime_referenced(servers, directory):
    """Preserve a managed runtime when another config explicitly references any owned path."""
    root = Path(directory).resolve()
    for spec in servers.values():
        if not isinstance(spec, dict):
            continue
        values = [spec.get("command"), *(spec.get("args") if isinstance(spec.get("args"), list) else [])]
        for value in values:
            if not isinstance(value, str):
                continue
            # Absolute pathname arguments or conventional --flag=/absolute/path.
            if value.startswith("--") and "=" in value:
                value = value.split("=", 1)[1]
            path = Path(value)
            if not path.is_absolute():
                continue
            if Path(os.path.abspath(path)).is_relative_to(root):
                return True
            try:
                if path.resolve().is_relative_to(root):
                    return True
            except (OSError, RuntimeError):
                # Refuse deletion on an unresolved absolute path within the runtime.
                if path.is_relative_to(root):
                    return True
    return False


def remove_time_runtime(servers):
    directory = Path.home().resolve() / ".local/share/ryo-freehand-only/mcp-time"
    if runtime_referenced(servers, directory):
        print("Time MCP: изменённая или пользовательская ссылка на runtime сохранена")
        return
    time_module().uninstall_time()


def context_module():
    source = safe(ROOT / "install_context.py")
    spec = importlib.util.spec_from_file_location("ryo_context_install", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def context_executable():
    return Path.home().resolve() / ".local/share/ryo-freehand-only/mcp-context-mode/context_bridge.py"


def remove_context_runtime(servers):
    directory = context_executable().parent
    if runtime_referenced(servers, directory):
        print("Context Mode: пользовательская ссылка на runtime сохранена")
        return
    if context_executable().parent.exists() or context_executable().parent.is_symlink():
        context_module().uninstall_context()


def markitdown_module():
    source = safe(ROOT / "install_markitdown.py")
    spec = importlib.util.spec_from_file_location("ryo_markitdown_install", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def markitdown_executable():
    return Path.home().resolve() / ".local/share/ryo-freehand-only/mcp-markitdown/markitdown_bridge.py"


def remove_markitdown_runtime(servers):
    directory = markitdown_executable().parent
    if runtime_referenced(servers, directory):
        print("MarkItDown: пользовательская ссылка на runtime сохранена")
        return
    if markitdown_executable().parent.exists() or markitdown_executable().parent.is_symlink():
        markitdown_module().uninstall_markitdown()


def enable(entry, state):
    path, cfg, servers = config_servers()
    name = entry["name"]
    aliases = {name.casefold(), *(s.casefold() for s in entry.get("aliases", []))}
    if any(key.casefold() in aliases or equivalent(spec, entry) for key, spec in servers.items()):
        print(f"{name}: существующая конфигурация MCP сохранена; повторно не подключено")
        return
    spec = entry["spec"].copy()
    if name == "time":
        spec["command"] = time_module().install_time()
    elif name == "context-mode":
        spec["command"] = context_module().install_context()
    elif name == "markitdown":
        spec["command"] = markitdown_module().install_markitdown()
    if "command" in spec and not shutil.which(spec["command"]):
        raise ValueError(f"Не найдена зависимость {spec['command']}; MCP не подключён")
    servers[name] = spec
    cfg["mcp_servers"] = servers
    write_json(path, cfg)
    state["mcp"][name] = fingerprint(spec)
    state["disabled"] = [v for v in state["disabled"] if v != name]
    save(state)
    print(f"{name}: подключён; откройте новую сессию FreeHand")


def disable(name, state):
    path, cfg, servers = config_servers()
    marker = state["mcp"].get(name)
    expected = next((e["spec"].copy() for e in catalog()["mcp"] if e["name"] == name), None)
    if expected is not None and name == "time":
        expected["command"] = str(Path.home().resolve() / ".local/share/ryo-freehand-only/mcp-time/venv/bin/mcp-server-time")
    elif expected is not None and name == "context-mode":
        expected["command"] = str(context_executable())
    elif expected is not None and name == "markitdown":
        expected["command"] = str(markitdown_executable())
    if name in servers and expected == servers[name] and marker and fingerprint(servers[name]) == marker:
        del servers[name]
        cfg["mcp_servers"] = servers
        write_json(path, cfg)
        print(f"{name}: отключён")
    elif name in servers:
        print(f"{name}: пользовательская конфигурация сохранена")
    state["mcp"].pop(name, None)
    if name not in state["disabled"]:
        state["disabled"].append(name)
    save(state)
    if name == "time":
        remove_time_runtime(servers)
    elif name == "context-mode":
        remove_context_runtime(servers)
    elif name == "markitdown":
        remove_markitdown_runtime(servers)


def uninstall(state):
    expected = {}
    for entry in catalog()["skills"]:
        for file in entry["files"]:
            expected[f"skills/{entry['name']}/{file['target']}"] = file["sha256"]
    for entry in catalog()["commands"]:
        expected[f"commands/{entry['name']}.md"] = entry["sha256"]
    # Only paths with an exact previously recorded digest are removed.
    for name in list(state["mcp"]):
        if name in {e["name"] for e in catalog()["mcp"]}:
            disable(name, state)
        else:
            print(f"{name}: неизвестная запись манифеста MCP сохранена")
    # Also clean a marked time runtime left by a failed enable.
    _, _, servers = config_servers()
    remove_time_runtime(servers)
    remove_context_runtime(servers)
    remove_markitdown_runtime(servers)
    dirs = set()
    for key, marker in list(state["files"].items()):
        if expected.get(key) != marker:
            print(f"{key}: неизвестная или изменённая запись манифеста сохранена")
            continue
        path = home() / relative(key)
        try:
            safe(path)
        except ValueError:
            print(f"{key}: ссылка сохранена")
            continue
        if path.is_file() and digest(path.read_bytes()) == marker:
            path.unlink()
            for parent in path.parents:
                if parent in {home(), home() / "skills", home() / "commands"}:
                    break
                dirs.add(parent)
        elif path.exists():
            print(f"{key}: изменённый файл сохранён")
    for path in sorted(dirs, key=lambda p: len(p.parts), reverse=True):
        try:
            path.rmdir()
        except OSError:
            pass
    if state_file().is_file():
        safe(state_file()).unlink()
    print("Дополнения ryo удалены; пользовательские настройки и история сохранены")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["install", "uninstall", "list", "enable", "disable"])
    parser.add_argument("name", nargs="?")
    args = parser.parse_args(argv)
    if (args.action in {"enable", "disable"}) != (args.name is not None):
        parser.error("enable/disable требуют имя MCP; остальные команды без имени")
    try:
        data = catalog()
        check_context()
        with lock():
            state = load_state()
            if args.action == "install":
                for entry in data["skills"]:
                    install_skill(entry, state)
                for entry in data["commands"]:
                    install_command(entry, state)
                for name in ("time", "markitdown"):
                    if name not in state["disabled"]:
                        enable(next(e for e in data["mcp"] if e["name"] == name), state)
                print("Time и MarkItDown подключаются локально по умолчанию. Context7 и Context Mode включаются отдельно через enable <имя>.")
            elif args.action == "uninstall":
                uninstall(state)
            elif args.action == "list":
                _, _, servers = config_servers()
                for kind in ("skills", "commands", "mcp"):
                    for entry in data[kind]:
                        name = entry["name"]
                        if kind == "mcp":
                            status = "подключён" if name in servers else ("отключён" if name in state["disabled"] else ("по умолчанию" if name in {"time", "markitdown"} else "доступен по выбору"))
                        else:
                            target = home() / (f"skills/{name}/SKILL.md" if kind == "skills" else f"commands/{name}.md")
                            status = "есть" if target.is_file() else "не установлен"
                        print(f"{kind} {name} [{status}]: {entry['capability']}")
            else:
                entry = next((e for e in data["mcp"] if e["name"] == args.name), None)
                if not entry:
                    raise ValueError("Неизвестный MCP в каталоге")
                if args.action == "enable":
                    enable(entry, state)
                else:
                    disable(args.name, state)
    except (OSError, ValueError, KeyError, TypeError, urllib.error.URLError, subprocess.SubprocessError) as exc:
        print(f"Ошибка дополнений: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
