"""
ryo pre_bash security guard for Microsoft FreeHand.

FreeHand sends JSON on stdin:
  {"event": "pre_bash", "session": "...", "cwd": "...", "command": "..."}

Exit 0 -> allow command
Exit 1 -> block command (stderr is returned to the model as the refusal reason)
"""
from __future__ import annotations

import datetime as _dt
import json
import re
import shlex
import sys
from pathlib import Path

from ryo import notify
from ryo.config import audit_log_file, extra_rules_file, state_dir

PROTECTED_DIRS = (
    "/",
    "/*",
    "/boot",
    "/boot/efi",
    "/etc",
    "/usr",
    "/var",
    "/bin",
    "/sbin",
    "/lib",
    "/lib64",
    "/opt",
    "/root",
    "/home",
    "/dev",
    "/proc",
    "/sys",
    "~",
    "~/",
    "$HOME",
    "${HOME}",
)

CRITICAL_PACKAGES = {
    "glibc",
    "linux",
    "linux-zen",
    "linux-lts",
    "linux-cachyos",
    "systemd",
    "systemd-libs",
    "pacman",
    "base",
    "bash",
    "filesystem",
    "coreutils",
    "nvidia-open",
    "nvidia-open-dkms",
    "nvidia-utils",
    "sudo",
    "util-linux",
    "btrfs-progs",
    "e2fsprogs",
    "mkinitcpio",
    "dracut",
    "grub",
    "limine",
    "efibootmgr",
}

CRITICAL_ETC_FILES = r"(?:passwd|shadow|group|gshadow|sudoers|fstab|crypttab)"
BLOCK_DEV_RE = r"/dev/(?:sd[a-z]\d*|nvme\d+n\d+(?:p\d+)?|vd[a-z]\d*|hd[a-z]\d*|mmcblk\d+(?:p\d+)?|loop\d+|mapper/\S+)"

BLOCKED_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"(?:^|[;&|(\s])(?:sudo\s+(?:-\S+\s+)*)?(?:mkfs(?:\.[a-z0-9_+-]+)?|mke2fs|mkswap|wipefs|blkdiscard)\b"),
        "Форматирование или затирание дисков/разделов (mkfs/wipefs/blkdiscard) заблокировано.",
    ),
    (
        re.compile(rf"(?:^|[;&|(\s])(?:sudo\s+(?:-\S+\s+)*)?dd\b[^\n;&|]*\bof={BLOCK_DEV_RE}"),
        "Прямая запись через dd на блочное устройство (/dev/...) заблокирована.",
    ),
    (
        re.compile(r"(?:^|[;&|(\s])(?:sudo\s+(?:-\S+\s+)*)?shred\b[^\n;&|]*/dev/"),
        "Уничтожение устройства через shred заблокировано.",
    ),
    (
        re.compile(rf"(?:>|tee\b[^\n;&|]*)\s*{BLOCK_DEV_RE}"),
        "Прямая запись в блочное устройство (/dev/...) заблокирована.",
    ),
    (
        re.compile(r"(?:^|[;&|(\s])(?:sudo\s+(?:-\S+\s+)*)?(?:fdisk|gdisk|cgdisk|sgdisk|cfdisk|sfdisk|parted)\b(?![^\n;&|]*\s(?:-l|--list)\b)"),
        "Редактирование таблицы разделов диска заблокировано (разрешён только просмотр -l).",
    ),
    (
        re.compile(r"(?:^|[;&|(\s])(?:sudo\s+(?:-\S+\s+)*)?btrfs\s+(?:subvolume\s+delete|device\s+(?:remove|delete))\b"),
        "Удаление Btrfs subvolume/устройств заблокировано.",
    ),
    (
        re.compile(r"(?:^|[;&|(\s])(?:sudo\s+(?:-\S+\s+)*)?efibootmgr\b[^\n;&|]*\s(?:-B|--delete-bootnum)\b"),
        "Удаление записей UEFI-загрузчика (efibootmgr -B) заблокировано.",
    ),
    (
        re.compile(r"\brm\b[^\n;&|]*--no-preserve-root"),
        "Использование rm --no-preserve-root заблокировано.",
    ),
    (
        re.compile(r"\bfind\b\s+(?:/|/\*|/etc|/usr|/var|/boot|/home|~|\$HOME|\$\{HOME\})\s+(?:[^\n;&|]*\s)?-delete\b"),
        "Удаление системных или домашних файлов через `find ... -delete` заблокировано.",
    ),
    (
        re.compile(r"\b(?:chmod|chown)\b[^\n;&|]*(?:-R|--recursive)[^\n;&|]*\s+(?:/|/\*|/etc|/usr|/var|/boot|/home|~|\$HOME|\$\{HOME\})\s*(?:$|[;&|])"),
        "Рекурсивное изменение прав/владельца на системный корень или $HOME заблокировано.",
    ),
    (
        re.compile(r"\b(?:pacman|yay|paru)\b[^\n;&|]*\s-R[a-zA-Z]*d[a-zA-Z]*d"),
        "Принудительное удаление пакетов без проверки зависимостей (-Rdd) заблокировано.",
    ),
    (
        re.compile(r":\s*\(\s*\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"),
        "Fork-бомба заблокирована.",
    ),
    (
        re.compile(r"/proc/sysrq-trigger"),
        "Запись в /proc/sysrq-trigger заблокирована.",
    ),
    (
        re.compile(rf"(?:^|[^>])>\s*/etc/{CRITICAL_ETC_FILES}\b"),
        "Прямая перезапись критичного файла в /etc/ (passwd/shadow/sudoers/fstab) заблокирована.",
    ),
    (
        re.compile(rf"\btee\b(?![^\n;&|]*\s(?:-a|--append)\b)[^\n;&|]*/etc/{CRITICAL_ETC_FILES}\b"),
        "Перезапись критичного файла в /etc/ через tee заблокирована.",
    ),
    (
        re.compile(r"\b(?:curl|wget)\b[^\n|]*\|\s*(?:sudo\s+(?:-\S+\s+)*)?(?:bash|sh|zsh)\b"),
        "Слепой запуск удалённого скрипта (curl/wget | sh) заблокирован — сначала скачай и проверь скрипт.",
    ),
    (
        re.compile(r"""rmtree\s*\(\s*['"](?:/|/etc|/boot|/usr|/var|/home|~)['"]\s*\)"""),
        "Рекурсивное удаление системной директории через rmtree заблокировано.",
    ),
]


def _normalize_path(token: str) -> str:
    t = token.strip().strip("'\"")
    if t != "/" and t.endswith("/"):
        t = t.rstrip("/")
    return t


def _split_segments(command: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?:&&|\|\||;|\n|\|)", command) if s.strip()]


def _strip_wrappers(tokens: list[str]) -> list[str]:
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if "=" in tok and not tok.startswith("-"):
            i += 1
            continue
        if tok == "sudo":
            i += 1
            while i < len(tokens) and tokens[i].startswith("-"):
                flag = tokens[i]
                i += 1
                if flag in ("-u", "-g", "-C", "-h", "-p", "-r", "-t", "-T", "-U") and i < len(tokens):
                    i += 1
            continue
        if tok in ("env", "command", "nohup", "nice", "ionice", "time"):
            i += 1
            while i < len(tokens) and tokens[i].startswith("-"):
                i += 1
            continue
        break
    return tokens[i:]


def _extract_nested_shells(command: str) -> list[str]:
    nested: list[str] = []
    for seg in _split_segments(command):
        try:
            tokens = shlex.split(seg)
        except ValueError:
            tokens = seg.split()
        tokens = _strip_wrappers(tokens)
        if not tokens:
            continue
        prog = Path(tokens[0]).name
        if prog in ("bash", "sh", "zsh", "dash", "ksh"):
            for idx, tok in enumerate(tokens[1:], 1):
                if tok.startswith("-") and not tok.startswith("--") and "c" in tok and idx + 1 < len(tokens):
                    nested.append(tokens[idx + 1])
                    break
        elif prog == "eval" and len(tokens) > 1:
            nested.append(" ".join(tokens[1:]))
    return nested


def _check_dangerous_rm_or_mv(command: str) -> str | None:
    home_str = _normalize_path(str(Path.home()))
    protected = {_normalize_path(p) for p in PROTECTED_DIRS} | {home_str}
    protected_wildcards = {"/*", "~/*", "$HOME/*", "${HOME}/*", f"{home_str}/*"}
    sys_roots = ("/boot", "/etc", "/usr", "/var", "/bin", "/lib", "/lib64", "/root")

    for seg in _split_segments(command):
        try:
            tokens = shlex.split(seg)
        except ValueError:
            tokens = seg.split()
        tokens = _strip_wrappers(tokens)
        if not tokens:
            continue
        cmd = Path(tokens[0]).name

        if cmd == "rm":
            recursive = False
            targets: list[str] = []
            end_opts = False
            for tok in tokens[1:]:
                if not end_opts and tok == "--":
                    end_opts = True
                    continue
                if not end_opts and tok.startswith("-"):
                    if tok == "--recursive" or (not tok.startswith("--") and ("r" in tok or "R" in tok)):
                        recursive = True
                    continue
                targets.append(tok)
            if not recursive:
                continue
            for raw_target in targets:
                norm = _normalize_path(raw_target)
                if norm in protected or norm in protected_wildcards:
                    return f"Рекурсивное удаление защищённого пути `{raw_target}` заблокировано."
                for p in sys_roots:
                    if norm == p or norm == f"{p}/*":
                        return f"Рекурсивное удаление системной директории `{raw_target}` заблокировано."

        elif cmd == "mv":
            positional = [t for t in tokens[1:] if not t.startswith("-")]
            for src in positional[:-1]:
                norm = _normalize_path(src)
                if norm in protected or norm in protected_wildcards:
                    return f"Перемещение защищённой системной директории `{src}` заблокировано."
    return None


def _check_critical_pacman_remove(command: str) -> str | None:
    for m in re.finditer(r"\b(?:pacman|yay|paru)\s+-[a-zA-Z]*R[a-zA-Z]*\s+([^;&|\n]+)", command):
        pkgs = [tok.strip().strip("'\"") for tok in m.group(1).split() if not tok.startswith("-")]
        hit = [p for p in pkgs if p in CRITICAL_PACKAGES]
        if hit:
            return f"Удаление критичных системных пакетов ({', '.join(hit)}) заблокировано."
    return None


def _check_extra_rules(command: str) -> str | None:
    rules_path = extra_rules_file()
    if not rules_path.is_file():
        return None
    try:
        for line in rules_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if re.search(line, command):
                return f"Команда заблокирована пользовательским правилом: {line}"
    except OSError:
        return None
    return None


def check_command(command: str, _depth: int = 0) -> str | None:
    if not command or not command.strip():
        return None
    for pattern, reason in BLOCKED_PATTERNS:
        if pattern.search(command):
            return reason
    reason = _check_dangerous_rm_or_mv(command)
    if reason:
        return reason
    reason = _check_critical_pacman_remove(command)
    if reason:
        return reason
    reason = _check_extra_rules(command)
    if reason:
        return reason
    if _depth < 3:
        for inner in _extract_nested_shells(command):
            reason = check_command(inner, _depth=_depth + 1)
            if reason:
                return reason
    return None


def _log_blocked(payload: dict, reason: str) -> None:
    try:
        state_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
        entry = {
            "ts": _dt.datetime.now(_dt.timezone.utc).isoformat(),
            "event": "pre_bash_blocked",
            "session": payload.get("session", ""),
            "cwd": payload.get("cwd", ""),
            "command": payload.get("command", ""),
            "reason": reason,
        }
        with audit_log_file().open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) >= 2 and args[0] == "--test":
        cmd = " ".join(args[1:])
        reason = check_command(cmd)
        if reason:
            print(f"[BLOCKED] {reason}", file=sys.stderr)
            return 1
        print("[ALLOWED]")
        return 0

    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except ValueError:
        payload = {"command": raw}

    command = str(payload.get("command", ""))
    reason = check_command(command)
    if reason:
        _log_blocked(payload, reason)
        notify.send("ryo-guard заблокировал команду", f"{command[:120]}\n{reason}", urgency="critical")
        print(
            f"[ryo-guard] ЗАБЛОКИРОВАНО: {reason}\n"
            "Эта операция относится к критичным и запрещена политикой безопасности. "
            "Не пытайся обойти блокировку; объясни пользователю, что нужно сделать вручную.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
