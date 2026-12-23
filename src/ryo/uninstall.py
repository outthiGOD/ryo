"""Standalone ryo uninstaller. Standard library only, even without uv/ryo installed."""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath

UNITS = {
    "ryo-freehand.service": ("Microsoft FreeHand Web Interface (ryo)", "ExecStart=%h/.local/bin/ryo-freehand-wrapper"),
    "ryo-basalt.service": ("Basalt inference server for ryo", 'ExecStart="%h/.local/share/ryo-basalt/'),
    "ryo-comfyui.service": ("ComfyUI Local Image/Video Studio (ryo, on-demand)", "ExecStart=%h/.local/share/comfyui/.venv/bin/python main.py"),
    "magnitude.service": ("Magnitude Local LLM Inference Engine (ryo)", "ExecStart=/usr/bin/env magnitude serve"),
}
UNIT_DIR = ".config/systemd/user"
DROP_INS = {
    "magnitude.service.d/90-ryo-engine.conf": b"[Unit]\nConditionPathExists=!%h/.config/ryo/basalt-selected\n",
    "magnitude.service.d/91-ryo-engine-off.conf": b"[Unit]\nConditionPathExists=!%h/.config/ryo/engine-off\n",
    "ryo-basalt.service.d/91-ryo-engine-off.conf": b"[Unit]\nConditionPathExists=!%h/.config/ryo/engine-off\n",
}
FILES = (
    ".local/bin/ryo", ".local/bin/ryo-freehand-wrapper", ".local/bin/ryo-guard", ".local/bin/ryo-audit",
    ".local/share/bash-completion/completions/ryo", ".local/share/zsh/site-functions/_ryo",
    ".config/fish/completions/ryo.fish", ".config/fish/conf.d/ryo.fish",
    ".local/share/applications/ryo-freehand.desktop", ".local/share/applications/ryo-comfyui.desktop",
    ".config/ryo/basalt-selected", ".config/ryo/engine-off", ".local/state/ryo/freehand-url",
)
TREES = (".local/share/ryo", ".local/share/ryo.previous", ".local/share/ryo.recovery")
PURGE = (".config/ryo", ".local/state/ryo", ".cache/ryo", ".local/share/ryo-basalt")
LOCKS = (".local/share/.ryo-update.lock", ".local/state/ryo/engine.lock")
MCP_NAMES = {"ryo-system", "ryo-git", "context-mode", "context7", "ryo-data", "ryo-time"}
COMMAND_FILES = {"command/ryo-handoff": ".freehand/commands/ryo-handoff.md"}
SUDOERS = "/etc/sudoers.d/90-ryo"
AGENTS_BEGIN = "<!-- ryo:begin -->"
AGENTS_END = "<!-- ryo:end -->"


class CleanupError(RuntimeError):
    pass


def note(message):
    print(message)


def warn(message):
    print(f"! {message}", file=sys.stderr)


def exists(path: Path) -> bool:
    return os.path.lexists(path)


def owned_path(home: Path, rel: str, *, shared: bool = False) -> Path:
    """Never traverse intermediate symlinks; shared files must not be links either."""
    relative = PurePosixPath(rel)
    if relative.is_absolute() or not relative.parts or any(p in ("", ".", "..") for p in relative.parts):
        raise CleanupError(f"Небезопасный путь: {rel!r}")
    path = home
    for i, part in enumerate(relative.parts):
        path = path / part
        if path.is_symlink() and (i != len(relative.parts) - 1 or shared):
            raise CleanupError(f"Символическая ссылка сохранена: {path}")
        if i != len(relative.parts) - 1 and exists(path) and not path.is_dir():
            raise CleanupError(f"Не каталог, путь сохранён: {path}")
    return path


def home_path() -> Path:
    root = Path.home().resolve(strict=True)
    if root == Path("/") or not root.is_dir():
        raise CleanupError("Некорректный HOME; удаление отменено.")
    return root


def atomic_write(path: Path, raw: bytes, mode: int = 0o600):
    with tempfile.TemporaryDirectory(prefix="ryo-tmp-", dir=path.parent) as tmp:
        target = Path(tmp) / "file"
        target.touch(mode=mode)
        target.write_bytes(raw)
        target.chmod(mode)
        os.replace(target, path)


@contextlib.contextmanager
def hold_lock(path: Path, *, create: bool = False):
    if not exists(path) and not create:
        yield None
        return
    try:
        fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except OSError as exc:
        raise CleanupError(f"Не удалось безопасно открыть блокировку {path}: {exc}") from exc
    with os.fdopen(fd, "a+") as stream:
        inode = os.fstat(stream.fileno())
        if not stat.S_ISREG(inode.st_mode):
            raise CleanupError(f"Не файл блокировки: {path}")
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise CleanupError(f"Идёт другая операция ({path}); сначала заверши её.") from exc
        yield inode


def remove(path: Path, *, tree: bool = False):
    """Use dirfd/no-follow from HOME even if a parent changes after preview."""
    home = home_path()
    try:
        parts = path.relative_to(home).parts
    except ValueError as exc:
        raise CleanupError(f"Удаление вне HOME запрещено: {path}") from exc
    if not parts:
        raise CleanupError("Удаление HOME запрещено.")
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    with contextlib.ExitStack() as stack:
        fd = os.open(home, flags)
        stack.callback(os.close, fd)
        try:
            for part in parts[:-1]:
                fd = os.open(part, flags, dir_fd=fd)
                stack.callback(os.close, fd)
            name = parts[-1]
            entry = os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return
        if stat.S_ISDIR(entry.st_mode):
            if not tree:
                raise CleanupError(f"Ожидался файл, каталог сохранён: {path}")
            if not shutil.rmtree.avoids_symlink_attacks:
                raise CleanupError(f"Удаление каталога без защиты от симлинков запрещено: {path}")
            shutil.rmtree(name, dir_fd=fd)
        else:
            os.unlink(name, dir_fd=fd)
    note(f"Удалено: {path}")


def remove_empty(path: Path):
    if path.is_dir() and not path.is_symlink():
        try:
            path.rmdir()
        except OSError:
            pass  # non-empty or user-customized directory deliberately kept


def is_ryo_hook(entry, event):
    command = entry.get("command") if isinstance(entry, dict) else entry
    markers = ("ryo-guard", "ryo.guard") if event == "pre_bash" else ("ryo-audit", "ryo.audit")
    try:
        parts = shlex.split(command) if isinstance(command, str) else []
    except ValueError:
        return False
    if len(parts) == 1:
        return Path(parts[0]).name in markers
    if len(parts) >= 2 and parts[0] == "env" and parts[1].startswith("PYTHONPATH="):
        parts = parts[2:]
    return (len(parts) >= 3 and parts[-2] == "-m" and parts[-1] in markers
            and parts[1:-2] in ([], ["-P"])
            and bool(re.fullmatch(r"python(?:3(?:\.\d+)?)?", Path(parts[0]).name)))


def fingerprint(item):
    return hashlib.sha256(json.dumps(item, sort_keys=True).encode()).hexdigest()


def load_json(path: Path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise CleanupError(f"Не удалось проверить JSON {path}. Файл не изменён.") from exc
    if not isinstance(value, dict):
        raise CleanupError(f"Некорректный JSON-объект: {path}")
    return value


def manifest_files(home: Path, owned: dict):
    """Only keys in the recorded skill namespace; reject traversal in the manifest."""
    rows = []
    for key, digest in owned.items():
        if not isinstance(key, str) or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise CleanupError("Некорректный fingerprint в ryo manifest; файлы сохранены.")
        if key in MCP_NAMES:
            continue
        if key in COMMAND_FILES:
            rows.append((key, owned_path(home, COMMAND_FILES[key], shared=True), digest, False))
        elif key in ("unslop", "public-apis") or re.fullmatch(r"ryo-[a-zA-Z0-9_-]+", key):
            rows.append((key, owned_path(home, f".freehand/skills/{key}/SKILL.md", shared=True), digest, False))
        elif key.startswith("unslop/"):
            parts = key.split("/")
            if any(part in ("", ".", "..") or "\\" in part for part in parts):
                raise CleanupError("Некорректный путь в ryo manifest; файлы сохранены.")
            rows.append((key, owned_path(home, f".freehand/skills/{key}", shared=True), digest, True))
        else:
            warn(f"Неизвестный ключ дополнения {key!r} сохранён; проверь вручную.")
    return rows


def clean_integration(home: Path | None = None):
    """Remove only proven ryo hooks/marked text and fingerprint-matched add-ons.

    Shared backups, auth, profiles, other skills and conversations never removed.
    Raises on corrupt/shared files instead of falsely reporting complete removal.
    """
    home = home or home_path()
    root = owned_path(home, ".freehand", shared=True)
    manifest = owned_path(home, ".config/ryo/freehand-addons.json", shared=True)
    owned = {}
    if manifest.is_file():
        state = load_json(manifest)
        owned = state.get("owned", {})
        if not isinstance(owned, dict):
            raise CleanupError("Повреждён манифест дополнений ryo; файлы сохранены.")
    elif exists(manifest):
        raise CleanupError(f"Ожидался файл манифеста: {manifest}")
    if not root.is_dir():
        if exists(root):
            raise CleanupError(f"Некорректный каталог FreeHand: {root}")
        if manifest.is_file():
            remove(manifest)
        return
    config = owned_path(home, ".freehand/config.json", shared=True)
    agents = owned_path(home, ".freehand/AGENTS.md", shared=True)
    lock = owned_path(home, ".freehand/config.lock", shared=True)
    with hold_lock(lock):
        data = load_json(config) if exists(config) else {}
        before = json.dumps(data, sort_keys=True)
        hooks = data.get("hooks")
        if isinstance(hooks, dict):
            for ev in ("pre_bash", "post_bash"):
                val = hooks.get(ev)
                if isinstance(val, list):
                    kept = [v for v in val if not is_ryo_hook(v, ev)]
                    if len(kept) != len(val):
                        if kept:
                            hooks[ev] = kept
                        else:
                            hooks.pop(ev, None)
                elif val is not None and is_ryo_hook(val, ev):
                    hooks.pop(ev, None)
            if not hooks:
                data.pop("hooks", None)
        servers = data.get("mcp_servers", {})
        if not isinstance(servers, dict):
            raise CleanupError("mcp_servers FreeHand не объект JSON; настройки сохранены.")
        for name in MCP_NAMES & owned.keys():
            if name in servers:
                if fingerprint(servers[name]) == owned[name]:
                    del servers[name]
                else:
                    warn(f"Изменённое пользователем MCP-подключение {name} сохранено.")
        rows = manifest_files(home, owned)
        # Read all shared sources before taking any destructive action.
        paths = []
        for key, path, digest, binary in rows:
            if path.is_file():
                actual = hashlib.sha256(path.read_bytes()).hexdigest() if binary else fingerprint(path.read_text(encoding="utf-8"))
                if actual == digest:
                    paths.append(path)
                else:
                    warn(f"Изменённый пользователем файл дополнения сохранён: {path}")
            elif exists(path):
                raise CleanupError(f"Ожидался файл дополнения: {path}")
        text = agents.read_bytes().decode("utf-8", "surrogateescape") if exists(agents) else ""
        cleaned = text
        if text.count(AGENTS_BEGIN) == text.count(AGENTS_END) == 1 and text.index(AGENTS_BEGIN) < text.index(AGENTS_END):
            cleaned = re.sub(r"(?:(?<!\r)\n)?<!-- ryo:begin -->.*?<!-- ryo:end -->(?:\r?\n\Z)?", "", text, flags=re.DOTALL)
        elif AGENTS_BEGIN in text or AGENTS_END in text:
            warn("Неоднозначные маркеры AGENTS.md; личные инструкции сохранены.")
        if json.dumps(data, sort_keys=True) != before:
            atomic_write(config, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
        if cleaned != text:
            if cleaned:
                atomic_write(agents, cleaned.encode("utf-8", "surrogateescape"), stat.S_IMODE(agents.stat().st_mode))
            else:
                remove(agents)
        skills_root = root / "skills"
        for path in sorted(paths, key=lambda x: len(x.parts), reverse=True):
            remove(path)
            parent = path.parent
            while parent != skills_root and skills_root in parent.parents:
                remove_empty(parent)
                parent = parent.parent
        if manifest.is_file():
            remove(manifest)
        elif any(name in servers for name in MCP_NAMES):
            warn("MCP без манифеста владения оставлены в FreeHand; проверь вручную.")


def clean_rc(path: Path):
    if not exists(path):
        return
    raw = path.read_bytes()
    lines = raw.splitlines(keepends=True)
    begin, end = b"# >>> ryo >>>", b"# <<< ryo <<<"
    output = []
    inside = False
    for line in lines:
        marker = line.rstrip(b"\r\n")
        if marker == begin:
            if inside:
                warn(f"Неоднозначный блок ryo сохранён: {path}")
                return
            inside = True
        elif marker == end:
            if not inside:
                warn(f"Непарный маркер ryo сохранён: {path}")
                return
            inside = False
        elif not inside:
            output.append(line)
    if inside:
        warn(f"Незакрытый блок ryo сохранён: {path}")
        return
    cleaned = b"".join(output)
    if cleaned != raw:
        atomic_write(path, cleaned, stat.S_IMODE(path.stat().st_mode))


def run(args, *, capture=False):
    try:
        result = subprocess.run(args, text=True, capture_output=capture, check=False)
    except OSError as exc:
        raise CleanupError(f"Не удалось запустить {args[0]}: {exc}") from exc
    return result


def require_ok(args, *, capture=False):
    result = run(args, capture=capture)
    if result.returncode:
        raise CleanupError(f"Команда не выполнена: {' '.join(args)} (код {result.returncode})")
    return result


def unit_files(home: Path):
    managed = []
    for unit, (description, prefix) in UNITS.items():
        path = owned_path(home, f"{UNIT_DIR}/{unit}")
        if path.is_symlink():
            if unit == "magnitude.service":
                warn(f"Сторонняя ссылка на unit сохранена: {path}")
                continue
            raise CleanupError(f"Unit {unit} — ссылка; проверь его вручную перед удалением зависимостей.")
        if not exists(path):
            continue
        if not path.is_file():
            raise CleanupError(f"Ожидался unit-файл: {path}")
        lines = path.read_text(encoding="utf-8").splitlines()
        exact = unit in ("magnitude.service", "ryo-freehand.service")
        matched = any(line == prefix if exact else line.startswith(prefix) for line in lines)
        if "Description=" + description in lines and matched:
            managed.append((unit, path))
        else:
            if any(line.startswith("ExecStart=") and ("ryo-freehand-wrapper" in line or "/ryo-basalt/" in line or "/share/ryo/" in line) for line in lines):
                raise CleanupError(f"Изменённый unit зависит от файлов ryo: {path}. Проверь его вручную перед удалением.")
            warn(f"Чужой/изменённый unit сохранён: {path}")
    return managed


def stop_units(managed):
    if not managed:
        return
    for unit, path in managed:
        fragment = require_ok(["systemctl", "--user", "show", "--property=FragmentPath", "--value", unit], capture=True).stdout.strip()
        if fragment and Path(fragment) != path:
            raise CleanupError(f"Активный unit {unit} загружен из другого файла; остановка отменена.")
    for unit, _path in managed:
        require_ok(["systemctl", "--user", "disable", "--now", unit])
        result = run(["systemctl", "--user", "is-active", unit], capture=True)
        if result.returncode == 0 or (result.returncode not in (3, 4) and result.stdout.strip() not in ("inactive", "failed", "unknown")):
            raise CleanupError(f"Остановка {unit} не подтверждена; файлы сохранены.")


def drop_files(home: Path):
    result = []
    for rel, expected in DROP_INS.items():
        path = owned_path(home, f"{UNIT_DIR}/{rel}", shared=True)
        if path.is_file():
            if path.read_bytes() == expected:
                result.append(path)
            else:
                warn(f"Изменённый drop-in сохранён: {path}")
        elif exists(path):
            raise CleanupError(f"Ожидался файл drop-in: {path}")
    return result


def orphan_links(home: Path, managed):
    known = {name for name, _ in managed}
    result = []
    for unit in UNITS:
        link = owned_path(home, f"{UNIT_DIR}/default.target.wants/{unit}")
        if not link.is_symlink():
            continue
        expected = home / UNIT_DIR / unit
        actual = Path(os.path.abspath(link.parent / os.readlink(link)))
        if actual == expected and (unit in known or not exists(expected)):
            result.append(link)
    return result


def tool_root(home: Path, var: str, default: Path):
    raw = Path(os.environ[var]).expanduser() if os.environ.get(var) else default
    if not raw.is_absolute():
        raw = Path.cwd() / raw
    path = Path(os.path.abspath(raw))
    try:
        rel = path.relative_to(home).as_posix()
    except ValueError as exc:
        raise CleanupError(f"{var} указывает за пределы HOME; uv не затронут.") from exc
    return owned_path(home, rel, shared=True)


def uninstall_tool(home: Path):
    default_data = tool_root(home, "XDG_DATA_HOME", home / ".local/share")
    root = tool_root(home, "UV_TOOL_DIR", default_data / "uv/tools")
    env = owned_path(home, (root / "ryo").relative_to(home).as_posix(), shared=True)
    # uv can remove generated entrypoints, so reject destinations outside HOME.
    bin_default = tool_root(home, "XDG_BIN_HOME", home / ".local/bin")
    tool_root(home, "UV_TOOL_BIN_DIR", bin_default)
    if shutil.which("uv") is None:
        if exists(env):
            raise CleanupError(f"Пакет uv не удалён: uv недоступен ({env}).")
        return
    result = require_ok(["uv", "tool", "list"], capture=True)
    if re.search(r"^ryo(?:\s|$)", result.stdout, flags=re.MULTILINE):
        require_ok(["uv", "tool", "uninstall", "ryo"])
        if exists(env):
            raise CleanupError(f"uv не удалил окружение: {env}")
    elif exists(env):
        raise CleanupError(f"Найдено неподтверждённое окружение uv: {env}; сохранено.")


def temp_paths(home: Path):
    roots = {
        ".local/share": "ryo-tmp-update-", ".freehand": "ryo-tmp-", ".freehand/commands": "ryo-tmp-", ".magnitude": "ryo-tmp-",
        ".config/ryo": "ryo-tmp-", ".local/state/ryo": "ryo-tmp-",
        ".local/state/ryo/backups": "ryo-tmp-",
        UNIT_DIR: "ryo-tmp-",
        f"{UNIT_DIR}/magnitude.service.d": "ryo-tmp-",
        f"{UNIT_DIR}/ryo-basalt.service.d": "ryo-tmp-",
    }
    for rel, prefix in roots.items():
        folder = owned_path(home, rel, shared=True)
        if folder.is_dir():
            for child in folder.iterdir():
                if child.name.startswith(prefix):
                    yield child
    # Atomic writes may leave named temporary dirs under the bundled skill
    # files. Traverse only real directories in known bundled namespaces.
    skillroot = owned_path(home, ".freehand/skills", shared=True)
    if skillroot.is_dir():
        for skill in skillroot.iterdir():
            if skill.is_symlink() or not skill.is_dir() or not (skill.name in ("unslop", "public-apis") or re.fullmatch(r"ryo-[a-zA-Z0-9_-]+", skill.name)):
                continue
            for folder, dirs, files in os.walk(skill, followlinks=False):
                base = Path(folder)
                for name in list(dirs) + files:
                    if name.startswith("ryo-tmp-"):
                        if name in dirs:
                            dirs.remove(name)
                        yield base / name


def user_dirs(home: Path, opts):
    paths = [(rel, True, False) for rel in TREES]
    paths += [(rel, False, False) for rel in FILES]
    if opts.purge:
        paths += [(rel, True, True) for rel in PURGE]
        paths += [(".freehand/AGENTS.md.ryo-backup", False, True)]
    if opts.remove_comfyui:
        paths += [(".local/share/comfyui", True, True)]
    if opts.remove_magnitude_models:
        paths += [(".magnitude/models", True, True)]
    return [(owned_path(home, rel, shared=shared), tree) for rel, tree, shared in paths]


def remove_sudoers():
    # Never assume that an arbitrary file named 90-ryo is ours. Only inspect
    # it with sudo because the user explicitly requested this separate scope.
    result = run(["sudo", "test", "-e", SUDOERS], capture=True)
    if result.returncode == 1 and not result.stderr.strip():
        return
    if result.returncode:
        raise CleanupError(f"Не удалось проверить {SUDOERS}")
    require_ok(["sudo", "test", "!", "-L", SUDOERS])
    raw = require_ok(["sudo", "cat", "--", SUDOERS], capture=True).stdout
    user = require_ok(["whoami"], capture=True).stdout.strip()
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    # The installer writes one of these two specific configurations. Do not
    # remove a locally customized administrative policy merely by its filename.
    commands = ("pacman", "systemctl", "journalctl", "loginctl", "dmesg", "ip", "nmcli", "ufw", "sysctl", "modprobe", "nvidia-smi", "nvidia-settings")
    expected = ["Cmnd_Alias RYO_ADMIN = \\"] + [f"/usr/bin/{command}, \\" for command in commands[:-1]] + [f"/usr/bin/{commands[-1]}", f"{user} ALL=(root) NOPASSWD: RYO_ADMIN"]
    known = lines == [f"{user} ALL=(ALL:ALL) NOPASSWD: ALL"] or lines == expected
    if not known:
        raise CleanupError(f"Содержимое {SUDOERS} не подтверждено; файл оставлен.")
    require_ok(["sudo", "rm", "-f", "--", SUDOERS])
    require_ok(["sudo", "test", "!", "-e", SUDOERS])
    note(f"Удалено: {SUDOERS}")


def parse(argv=None):
    p = argparse.ArgumentParser(description="Удаление ryo и только согласованных данных.")
    p.add_argument("--dry-run", action="store_true", help="показать план без изменений и системных команд")
    p.add_argument("--purge", action="store_true", help="включить конфиги, журнал, backup, кеш ryo и Basalt с моделями")
    p.add_argument("--remove-comfyui", action="store_true", help="дополнительно удалить ~/.local/share/comfyui со всеми результатами и моделями")
    p.add_argument("--remove-magnitude-models", action="store_true", help="дополнительно удалить ~/.magnitude/models (все модели в стандартном каталоге)")
    p.add_argument("--remove-sudoers", action="store_true", help="дополнительно удалить только подтверждённый /etc/sudoers.d/90-ryo")
    p.add_argument("--yes", action="store_true", help="подтвердить только явно выбранные области удаления")
    return p.parse_args(argv)


def main(argv=None):
    opts = parse(argv)
    try:
        home = home_path()
        managed = unit_files(home)
        drops = drop_files(home)
        links = orphan_links(home, managed)
        paths = user_dirs(home, opts)
        temps = list(temp_paths(home))
        locks = [owned_path(home, rel, shared=True) for rel in LOCKS]
        rc_files = [owned_path(home, rel, shared=True) for rel in (".bashrc", ".zshrc")]
        # Fail before touching anything if shared config paths are links.
        for rel in (".freehand/config.json", ".freehand/AGENTS.md", ".freehand/config.lock", ".config/ryo/freehand-addons.json"):
            owned_path(home, rel, shared=True)
        note("План удаления ryo:")
        for name, path in managed:
            note(f"  остановить и удалить собственный сервис {name}: {path}")
        for path in [*drops, *links, *[p for p, _ in paths], *temps, *locks]:
            if exists(path):
                note(f"  удалить {path}")
        note("  удалить пакет uv tool ryo, если установлен; убрать только свои хуки/блоки/MCP/навыки/команды FreeHand и PATH-блоки")
        if opts.purge:
            note("  ВНИМАНИЕ: будут удалены настройки ryo, журнал аудита, резервные копии и стандартные модели Basalt!")
        else:
            note("  Настройки, журналы, backup, Basalt и кеш ryo сохранены (для удаления: --purge).")
        if opts.remove_comfyui:
            note("  ВНИМАНИЕ: будут удалены также результаты и модели ComfyUI в стандартном каталоге.")
        if opts.remove_magnitude_models:
            note("  ВНИМАНИЕ: будут удалены все модели в ~/.magnitude/models, включая скачанные вне ryo.")
        if opts.remove_sudoers:
            note(f"  проверить и удалить {SUDOERS} через sudo")
        else:
            note(f"  {SUDOERS} не меняется без --remove-sudoers.")
        note("  Личные данные, подключения и резервная копия config.json.bak FreeHand, сторонние приложения, общие кеши и неизвестные временные файлы не удаляются.")
        if opts.dry_run:
            note("Dry-run: ничего не изменено.")
            return 0
        if not opts.yes:
            try:
                answer = input("Удалить перечисленные файлы? [y/N]: ").strip().lower()
            except EOFError:
                answer = ""
            if answer not in ("y", "yes", "д", "да"):
                note("Отменено. Ничего не изменено.")
                return 0
        with contextlib.ExitStack() as stack:
            locked = {path: stack.enter_context(hold_lock(path, create=path.parent.is_dir())) for path in locks}
            stop_units(managed)
            # After the owned FreeHand service stops, remove its integration so
            # startup sync cannot recreate the add-ons during cleanup.
            clean_integration(home)
            uninstall_tool(home)
            for path in rc_files:
                clean_rc(path)
            for _unit, path in managed:
                remove(path)
            for path in (*drops, *links):
                remove(path)
                remove_empty(path.parent)
            if managed or drops or links:
                require_ok(["systemctl", "--user", "daemon-reload"])
            for path in temps:
                remove(path, tree=True)
            desktop_changed = any(exists(path) for path, _ in paths if path.name in ("ryo-freehand.desktop", "ryo-comfyui.desktop"))
            # Hold advisory locks through removal of executable components. Keep
            # their directory until after releasing locks, so purge can finish.
            state_path = home / ".local/state/ryo"
            for path, tree in paths:
                if path != state_path:
                    remove(path, tree=tree)
            if desktop_changed and shutil.which("update-desktop-database"):
                require_ok(["update-desktop-database", str(home / ".local/share/applications")])
        for path, inode in locked.items():
            if inode is not None and exists(path):
                current = path.lstat()
                if (current.st_dev, current.st_ino) != (inode.st_dev, inode.st_ino):
                    raise CleanupError(f"Блокировка заменилась при удалении: {path}")
                # Refuse to delete a lock acquired by a concurrent operation.
                with hold_lock(path):
                    pass
                remove(path)
        if opts.purge:
            remove(state_path, tree=True)
        if opts.remove_sudoers:
            remove_sudoers()
        note("Удаление выбранных компонентов завершено. Сохранённые пользовательские данные перечислены выше.")
        return 0
    except (CleanupError, OSError, UnicodeError, ValueError) as exc:
        warn(f"Удаление не завершено: {exc}. Не удалённые файлы оставлены; устрани причину и повтори команду.")
        return 1
    except KeyboardInterrupt:
        warn("Удаление прервано. Проверь оставшиеся компоненты и повтори команду.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
