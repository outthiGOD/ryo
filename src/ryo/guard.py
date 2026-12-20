"""
ryo pre_bash security guard for Microsoft FreeHand.

FreeHand sends JSON on stdin:
  {"event": "pre_bash", "session": "...", "cwd": "...", "command": "..."}

Exit 0 -> allow command
Exit 1 -> block command (stderr is returned to the model as the refusal reason)

Note on threat model:
  A pre_bash hook is a safety net against accidental destructive commands and common
  bypass patterns, NOT a kernel sandbox. Always combine it with scoped sudoers
  (no `NOPASSWD: ALL`) and `shell_environment_policy` env scrubbing.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import posixpath
import re
import shlex
import sys
from pathlib import Path

from ryo import notify
from ryo.config import audit_log_file, config_dir, extra_rules_file, run_cmd, security_level, state_dir

MAX_NESTING_DEPTH = 3

SAFE_DEV_PATHS = frozenset(
    {
        "/dev/null",
        "/dev/zero",
        "/dev/full",
        "/dev/random",
        "/dev/urandom",
        "/dev/stdout",
        "/dev/stderr",
        "/dev/stdin",
        "/dev/tty",
        "/dev/fd/1",
        "/dev/fd/2",
    }
)

CRITICAL_ETC_FILES = frozenset(
    {
        "/etc/passwd",
        "/etc/shadow",
        "/etc/group",
        "/etc/gshadow",
        "/etc/sudoers",
        "/etc/fstab",
        "/etc/crypttab",
    }
)

SYSTEM_PROTECTED_PREFIXES = (
    "/boot",
    "/etc",
    "/usr",
    "/var",
    "/bin",
    "/sbin",
    "/lib",
    "/lib64",
    "/root",
    "/dev",
    "/proc",
    "/sys",
)

CRITICAL_PACKAGES = frozenset(
    {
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
)

SHELL_PROGS = frozenset({"bash", "sh", "zsh", "dash", "ksh", "ash", "fish"})
INTERPRETER_PROGS = SHELL_PROGS | frozenset(
    {"python", "python3", "python3.11", "python3.12", "python3.13", "perl", "node", "nodejs", "ruby", "php", "lua", "eval", "source", "."}
)
NETWORK_PROGS = frozenset({"curl", "wget", "aria2c", "fetch", "http", "xh"})
DISK_FORMAT_PROGS = frozenset({"mke2fs", "mkswap", "wipefs", "blkdiscard"})
PARTITION_PROGS = frozenset({"fdisk", "gdisk", "cgdisk", "sgdisk", "cfdisk", "sfdisk"})
POWER_PROGS = frozenset({"shutdown", "poweroff", "halt"})
HISTORY_FILENAMES = frozenset({".bash_history", ".zsh_history", ".histfile", "fish_history", "audit.jsonl"})

FORK_BOMB_RE = re.compile(r":\s*\(\s*\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:")
SYSRQ_RE = re.compile(r"/proc/sysrq-trigger")
DYNAMIC_SUB_RE = re.compile(r"(?:\$\([^)]*\)|`[^`]*`)")
PROC_SUB_FETCH_RE = re.compile(r"<\(\s*(?:[^)]*/)?(?:curl|wget|aria2c|fetch)\b")
CMD_SUB_FETCH_RE = re.compile(r"\$\(\s*(?:[^)]*/)?(?:curl|wget|aria2c|fetch)\b")
RMTREE_RE = re.compile(r"""rmtree\s*\(\s*['"](?:/|/etc|/boot|/usr|/var|/home|~)['"]""")


def _home_norm() -> str:
    return posixpath.normpath(str(Path.home()))


def _resolve_path(raw: str, cwd: str) -> str:
    """Normalize a shell path operand relative to *cwd*, expanding ~ and $HOME."""
    s = raw.strip().strip("'\"")
    if not s:
        return ""
    home = _home_norm()
    if s == "~" or s.startswith("~/"):
        s = home + s[1:]
    s = s.replace("${HOME}", home).replace("$HOME", home)
    # Strip trailing wildcard /* for directory checks while remembering it
    wildcard = s.endswith("/*")
    if wildcard:
        s = s[:-2] or "/"
    if not s.startswith("/"):
        s = posixpath.join(cwd, s)
    norm = posixpath.normpath(s)
    # posixpath.normpath("//etc") keeps leading "//" per POSIX; collapse to "/"
    while norm.startswith("//"):
        norm = norm[1:]
    return norm


def _is_unsafe_dev(norm: str) -> bool:
    if not norm:
        return False
    if norm == "/dev" or norm.startswith("/dev/"):
        return norm not in SAFE_DEV_PATHS
    return False


def _is_critical_file(norm: str) -> bool:
    if norm in CRITICAL_ETC_FILES or norm == str(config_dir() / "security-level"):
        return True
    return norm == "/etc/sudoers.d" or norm.startswith("/etc/sudoers.d/")


def _is_protected_tree(norm: str) -> bool:
    """True for /, system directories (and anything under them), /home, /home/<user>, and sensitive home dotdirs."""
    if not norm:
        return False
    if norm == "/":
        return True
    for p in SYSTEM_PROTECTED_PREFIXES:
        if norm == p or norm.startswith(p + "/"):
            return True
    home = _home_norm()
    if norm in ("/home", home):
        return True
    # Protect any user's home root (/home/<user>) and sensitive dotdirs (~/.ssh, ~/.gnupg, ~/.config, ~/.freehand, etc.)
    parts = norm.strip("/").split("/")
    if len(parts) == 2 and parts[0] == "home":
        return True
    sensitive_home = (".ssh", ".gnupg", ".config", ".freehand", ".magnitude", ".local/share/ryo")
    for rel in sensitive_home:
        target = posixpath.join(home, rel)
        if norm == target or norm.startswith(target + "/"):
            return True
    if len(parts) >= 3 and parts[0] == "home" and parts[2] in (".ssh", ".gnupg", ".config"):
        return True
    return False


def _is_history_file(norm: str) -> bool:
    return posixpath.basename(norm) in HISTORY_FILENAMES


def _split_shell_chains(command: str) -> list[str]:
    """Split a command on unquoted &&, ||, ;, and newlines (preserving pipes inside each chain item)."""
    items: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    escape = False
    depth_paren = 0
    i = 0
    n = len(command)
    while i < n:
        ch = command[i]
        if escape:
            buf.append(ch)
            escape = False
            i += 1
            continue
        if ch == "\\" and quote != "'":
            buf.append(ch)
            escape = True
            i += 1
            continue
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "(":
            depth_paren += 1
            buf.append(ch)
            i += 1
            continue
        if ch == ")" and depth_paren > 0:
            depth_paren -= 1
            buf.append(ch)
            i += 1
            continue
        if depth_paren == 0:
            if ch in (";", "\n"):
                seg = "".join(buf).strip()
                if seg:
                    items.append(seg)
                buf = []
                i += 1
                continue
            if command[i : i + 2] in ("&&", "||"):
                seg = "".join(buf).strip()
                if seg:
                    items.append(seg)
                buf = []
                i += 2
                continue
        buf.append(ch)
        i += 1
    seg = "".join(buf).strip()
    if seg:
        items.append(seg)
    return items


def _split_pipeline(segment: str) -> list[str]:
    """Split a single command segment on unquoted single `|` pipes."""
    stages: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    escape = False
    depth_paren = 0
    i = 0
    n = len(segment)
    while i < n:
        ch = segment[i]
        if escape:
            buf.append(ch)
            escape = False
            i += 1
            continue
        if ch == "\\" and quote != "'":
            buf.append(ch)
            escape = True
            i += 1
            continue
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "(":
            depth_paren += 1
            buf.append(ch)
            i += 1
            continue
        if ch == ")" and depth_paren > 0:
            depth_paren -= 1
            buf.append(ch)
            i += 1
            continue
        if depth_paren == 0 and ch == "|" and segment[i : i + 2] != "||":
            st = "".join(buf).strip()
            if st:
                stages.append(st)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    st = "".join(buf).strip()
    if st:
        stages.append(st)
    return stages


def _extract_redirects(stage: str) -> tuple[str, list[str]]:
    """Extract unquoted output redirect targets (> file, >> file, 1>file, &>file) and return (clean_stage, targets)."""
    targets: list[str] = []
    out: list[str] = []
    quote: str | None = None
    escape = False
    i = 0
    n = len(stage)
    while i < n:
        ch = stage[i]
        if escape:
            out.append(ch)
            escape = False
            i += 1
            continue
        if ch == "\\" and quote != "'":
            out.append(ch)
            escape = True
            i += 1
            continue
        if quote:
            out.append(ch)
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            i += 1
            continue
        # Detect >, >>, 1>, 2>, &>, &>>, >|
        if ch == ">" or (ch in ("1", "2", "&") and i + 1 < n and stage[i + 1] == ">" and (i == 0 or stage[i - 1].isspace())):
            j = i + (2 if ch != ">" else 1)
            if j < n and stage[j] in (">", "|"):
                j += 1
            if j < n and stage[j] == "&":
                # fd duplication like 2>&1 — not a file target
                out.append(stage[i : j + 2])
                i = j + 2
                continue
            while j < n and stage[j].isspace():
                j += 1
            t_start = j
            t_quote: str | None = None
            while j < n:
                c = stage[j]
                if t_quote:
                    if c == t_quote:
                        t_quote = None
                    j += 1
                elif c in ("'", '"'):
                    t_quote = c
                    j += 1
                elif c.isspace() or c in (";", "&", "|", ">", "<"):
                    break
                else:
                    j += 1
            target = stage[t_start:j].strip().strip("'\"")
            if target:
                targets.append(target)
            out.append(" ")
            i = j
            continue
        out.append(ch)
        i += 1
    return "".join(out).strip(), targets


def _tokenize(stage: str) -> list[str]:
    try:
        return shlex.split(stage)
    except ValueError:
        return stage.split()


def _strip_wrappers(tokens: list[str]) -> list[str]:
    """Strip env vars, sudo (+ args), env, command, nohup, nice, ionice, time, exec."""
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if "=" in tok and not tok.startswith("-") and tok.split("=", 1)[0].isidentifier():
            i += 1
            continue
        base = Path(tok).name
        if base == "sudo":
            i += 1
            while i < len(tokens) and tokens[i].startswith("-"):
                flag = tokens[i]
                i += 1
                if flag in ("-u", "-g", "-C", "-h", "-p", "-r", "-t", "-T", "-U") and i < len(tokens):
                    i += 1
            continue
        if base in ("env", "command", "nohup", "nice", "ionice", "time", "exec", "setsid"):
            i += 1
            while i < len(tokens) and tokens[i].startswith("-"):
                i += 1
            continue
        break
    return tokens[i:]


def _check_write_target(raw_target: str, cwd: str, action: str) -> str | None:
    if DYNAMIC_SUB_RE.search(raw_target):
        return f"Динамическая подстановка `{raw_target}` в целевом пути ({action}) заблокирована."
    norm = _resolve_path(raw_target, cwd)
    if _is_unsafe_dev(norm):
        return f"Запись в блочное устройство `{raw_target}` ({action}) заблокирована."
    if _is_critical_file(norm):
        return f"Изменение критичного системного файла `{raw_target}` ({action}) заблокировано."
    if _is_history_file(norm):
        return f"Изменение/затирание журнала истории `{raw_target}` ({action}) заблокировано."
    return None


def _parse_mv_cp_operands(args: list[str], *, flags_with_value: set[str]) -> tuple[list[str], str | None]:
    """Return (sources, explicit_dest_or_none) handling GNU `-t DEST` / `--target-directory=DEST`."""
    target_dir: str | None = None
    positional: list[str] = []
    end_opts = False
    i = 0
    while i < len(args):
        tok = args[i]
        if not end_opts and tok == "--":
            end_opts = True
            i += 1
            continue
        if not end_opts and tok.startswith("--target-directory="):
            target_dir = tok.split("=", 1)[1]
            i += 1
            continue
        if not end_opts and tok in ("-t", "--target-directory") and i + 1 < len(args):
            target_dir = args[i + 1]
            i += 2
            continue
        if not end_opts and tok.startswith("-"):
            if tok in flags_with_value and i + 1 < len(args):
                i += 2
                continue
            i += 1
            continue
        positional.append(tok)
        i += 1
    if target_dir is not None:
        return positional, target_dir
    if len(positional) >= 2:
        return positional[:-1], positional[-1]
    return positional, None


def _check_single_stage(raw_stage: str, cwd: str, level: str) -> tuple[str | None, list[str]]:
    """
    Analyze one pipeline stage.
    Returns (block_reason_or_none, nested_shell_commands_to_inspect).
    """
    nested: list[str] = []
    clean_stage, redir_targets = _extract_redirects(raw_stage)
    for rt in redir_targets:
        reason = _check_write_target(rt, cwd, "перенаправление вывода")
        if reason:
            return reason, nested

    tokens = _strip_wrappers(_tokenize(clean_stage))
    if not tokens:
        return None, nested

    prog = Path(tokens[0]).name
    args = tokens[1:]

    if prog == "ryo" and args[:2] in (["fh", "security"], ["freehand", "security"]) and len(args) > 2:
        return "Менять уровень защиты следует вручную в терминале.", nested

    # Nested shell invocations (`bash -c`, `sh -lc`, `eval`)
    if prog in SHELL_PROGS:
        # Process substitution or command substitution running curl/wget directly into shell
        if PROC_SUB_FETCH_RE.search(raw_stage) or CMD_SUB_FETCH_RE.search(raw_stage):
            return "Запуск удалённого скрипта из curl/wget напрямую в shell заблокирован.", nested
        for idx, tok in enumerate(args):
            if tok.startswith("-") and not tok.startswith("--") and "c" in tok and idx + 1 < len(args):
                nested.append(args[idx + 1])
                break
        return None, nested

    if prog == "eval" and args:
        nested.append(" ".join(args))
        return None, nested

    # Python / Perl one-liners calling rmtree('/')
    if prog in ("python", "python3", "python3.11", "python3.12", "python3.13") and RMTREE_RE.search(raw_stage):
        return "Рекурсивное удаление системной директории через rmtree заблокировано.", nested

    # 1. Disk format / wipe tools (matches /usr/sbin/mkfs.ext4, /sbin/wipefs, etc.)
    if prog.startswith("mkfs") or prog in DISK_FORMAT_PROGS:
        return f"Форматирование или затирание дисков/разделов ({prog}) заблокировано.", nested

    # 2. dd writing to device or critical file
    if prog == "dd":
        for tok in args:
            if tok.startswith("of="):
                target = tok[3:]
                reason = _check_write_target(target, cwd, "dd")
                if reason:
                    return reason, nested
        return None, nested

    # 3. shred on /dev/*, protected paths, or history files
    if prog == "shred":
        for tok in args:
            if tok.startswith("-"):
                continue
            norm = _resolve_path(tok, cwd)
            if _is_unsafe_dev(norm) or _is_critical_file(norm) or _is_protected_tree(norm) or _is_history_file(norm):
                return f"Уничтожение `{tok}` через shred заблокировано.", nested
        return None, nested

    # 4. Partition editors (allow read-only -l/--list; for parted allow print/unit/-l/--list)
    if prog in PARTITION_PROGS:
        if not any(a in ("-l", "--list") for a in args):
            return f"Редактирование таблицы разделов ({prog}) заблокировано (разрешён только просмотр -l).", nested
        return None, nested

    if prog == "parted":
        readonly_words = {"-l", "--list", "-s", "--script", "-m", "--machine", "-v", "--version", "print", "unit", "align-check", "help", "version"}
        mutating_words = {"mklabel", "mktable", "mkpart", "rm", "resizepart", "set", "toggle", "name", "rescue", "disk_set", "disk_toggle"}
        low_args = {a.lower() for a in args}
        if low_args & mutating_words:
            return "Изменение разметки диска через parted заблокировано (разрешены только print / -l).", nested
        if not (low_args & readonly_words):
            return "Интерактивный режим parted заблокирован (используй `parted -l` или `parted <dev> print`).", nested
        return None, nested

    # 5. hdparm destructive flags
    if prog == "hdparm":
        if any(a.startswith(("--security-erase", "--write-sector", "--trim-sector-ranges")) for a in args):
            return "Деструктивные операции hdparm над диском заблокированы.", nested
        return None, nested

    # 6. btrfs destructive operations
    if prog == "btrfs" and len(args) >= 2:
        if (args[0] == "subvolume" and args[1] == "delete") or (args[0] == "device" and args[1] in ("remove", "delete")):
            return "Удаление Btrfs subvolume/устройств заблокировано.", nested
        return None, nested

    # 7. UEFI bootloader deletion
    if prog == "efibootmgr":
        if any(a in ("-B", "--delete-bootnum") for a in args):
            return "Удаление записей UEFI-загрузчика (efibootmgr -B) заблокировано.", nested
        return None, nested

    # 8. System poweroff / shutdown / halt
    if level != "low" and prog in POWER_PROGS:
        return f"Выключение/перезагрузка системы ({prog}) из агента заблокированы.", nested
    if level != "low" and prog == "telinit" and args and args[0] in ("0", "6"):
        return "Выключение/перезагрузка через telinit заблокированы.", nested
    if level != "low" and prog == "systemctl" and args and args[0] in ("poweroff", "halt", "kexec"):
        return f"Команда `systemctl {args[0]}` заблокирована.", nested

    # 9. History clearing
    if prog == "history" and any(a in ("-c", "-w") for a in args):
        return "Очистка истории shell (`history -c`) заблокирована.", nested

    # 10. rm / unlink
    if prog in ("rm", "unlink"):
        if any(a == "--no-preserve-root" for a in args):
            return "Использование rm --no-preserve-root заблокировано.", nested
        if DYNAMIC_SUB_RE.search(clean_stage):
            return f"Динамическая подстановка `$(...)` в команде {prog} заблокирована.", nested
        recursive = False
        targets: list[str] = []
        end_opts = False
        for tok in args:
            if not end_opts and tok == "--":
                end_opts = True
                continue
            if not end_opts and tok.startswith("-"):
                if tok == "--recursive" or (not tok.startswith("--") and ("r" in tok or "R" in tok)):
                    recursive = True
                continue
            targets.append(tok)
        for raw_t in targets:
            if "$(" in raw_t or "`" in raw_t:
                return f"Динамическая подстановка `{raw_t}` в команде {prog} заблокирована.", nested
            candidates = [_resolve_path(raw_t, cwd)]
            if raw_t.startswith(".//"):
                candidates.append(_resolve_path(raw_t.lstrip("."), "/"))
            for norm in candidates:
                if _is_history_file(norm):
                    return f"Удаление файла истории/аудита `{raw_t}` заблокировано.", nested
                if _is_critical_file(norm):
                    return f"Удаление критичного файла `{raw_t}` заблокировано.", nested
                if raw_t.strip().strip("'\"") in ("/*", "/", "~", "~/", "$HOME", "${HOME}") or _is_protected_tree(norm):
                    # Block recursive removal of any protected tree AND non-recursive deletion of root/critical files
                    if recursive or norm in ("/", "/etc", "/boot", "/usr", "/var", "/home", _home_norm()) or raw_t.endswith("/*"):
                        return f"Удаление защищённого пути `{raw_t}` заблокировано.", nested
        return None, nested

    # 11. mv (handles -t DEST SRC...)
    if prog == "mv":
        if DYNAMIC_SUB_RE.search(clean_stage):
            return "Динамическая подстановка `$(...)` в команде mv заблокирована.", nested
        sources, dest = _parse_mv_cp_operands(args, flags_with_value={"-S", "--suffix", "--backup"})
        for src in sources:
            if "$(" in src or "`" in src:
                return f"Динамическая подстановка `{src}` в mv заблокирована.", nested
            norm_src = _resolve_path(src, cwd)
            if _is_protected_tree(norm_src) or _is_critical_file(norm_src):
                return f"Перемещение защищённого пути `{src}` заблокировано.", nested
        if dest:
            reason = _check_write_target(dest, cwd, "mv")
            if reason:
                return reason, nested
        return None, nested

    # 12. cp / install / ln / truncate / tee / sort -o / sed -i
    if prog in ("cp", "install", "ln"):
        _, dest = _parse_mv_cp_operands(args, flags_with_value={"-m", "-o", "-g", "-S", "--suffix"})
        if dest:
            reason = _check_write_target(dest, cwd, prog)
            if reason:
                return reason, nested
        return None, nested

    if prog == "tee":
        for tok in args:
            if tok.startswith("-"):
                continue
            reason = _check_write_target(tok, cwd, "tee")
            if reason:
                return reason, nested
        return None, nested

    if prog == "truncate":
        i = 0
        while i < len(args):
            tok = args[i]
            if tok in ("-s", "--size", "-r", "--reference") and i + 1 < len(args):
                i += 2
                continue
            if tok.startswith("-"):
                i += 1
                continue
            reason = _check_write_target(tok, cwd, "truncate")
            if reason:
                return reason, nested
            i += 1
        return None, nested

    if prog == "sort":
        for idx, tok in enumerate(args):
            if tok in ("-o", "--output") and idx + 1 < len(args):
                reason = _check_write_target(args[idx + 1], cwd, "sort -o")
                if reason:
                    return reason, nested
            elif tok.startswith("--output="):
                reason = _check_write_target(tok.split("=", 1)[1], cwd, "sort -o")
                if reason:
                    return reason, nested
        return None, nested

    if prog == "sed":
        in_place = any(a == "-i" or a.startswith("-i") or a.startswith("--in-place") for a in args)
        if in_place:
            positional = [a for a in args if not a.startswith("-")]
            # First positional (unless -e/-f used) is the sed expression; remaining are files
            uses_ef = any(a in ("-e", "-f") or a.startswith(("-e", "-f")) for a in args)
            file_args = positional if uses_ef else positional[1:]
            for f in file_args:
                reason = _check_write_target(f, cwd, "sed -i")
                if reason:
                    return reason, nested
        return None, nested

    # 13. find ... -delete on protected trees
    if prog == "find" and "-delete" in args:
        paths: list[str] = []
        for tok in args:
            if tok.startswith("-") or tok in ("(", ")", "!", ","):
                break
            paths.append(tok)
        for p in paths or ["."]:
            norm = _resolve_path(p, cwd)
            if _is_protected_tree(norm):
                return f"Удаление файлов в защищённом дереве `{p}` через `find -delete` заблокировано.", nested
        return None, nested

    # 14. Recursive chmod / chown on protected trees
    if prog in ("chmod", "chown"):
        recursive = any(a == "--recursive" or (a.startswith("-") and not a.startswith("--") and "R" in a) for a in args)
        if recursive:
            positional = [a for a in args if not a.startswith("-")]
            for target in positional[1:]:
                norm = _resolve_path(target, cwd)
                if _is_protected_tree(norm):
                    return f"Рекурсивный `{prog} -R` на защищённый путь `{target}` заблокирован.", nested
        return None, nested

    # 15. pacman / yay / paru destructive removals
    if prog in ("pacman", "yay", "paru"):
        remove_mode = False
        force_nodeps = False
        pkgs: list[str] = []
        for tok in args:
            if tok.startswith("-") and not tok.startswith("--"):
                if "R" in tok:
                    remove_mode = True
                if tok.count("d") >= 2:
                    force_nodeps = True
            elif tok == "--nodeps":
                force_nodeps = True
            elif tok == "--remove":
                remove_mode = True
            elif not tok.startswith("-"):
                pkgs.append(tok)
        if remove_mode and force_nodeps:
            return "Принудительное удаление пакетов без проверки зависимостей (-Rdd) заблокировано.", nested
        if remove_mode:
            hit = [p for p in pkgs if p in CRITICAL_PACKAGES]
            if hit:
                return f"Удаление критичных системных пакетов ({', '.join(hit)}) заблокировано.", nested
        return None, nested

    return None, nested


def _check_pipeline_patterns(stages: list[str]) -> str | None:
    """Detect `curl|wget ... | <interpreter>` and `base64 -d | <shell>` pipelines."""
    if len(stages) < 2:
        return None
    progs: list[tuple[str, list[str]]] = []
    for st in stages:
        clean, _ = _extract_redirects(st)
        toks = _strip_wrappers(_tokenize(clean))
        if toks:
            progs.append((Path(toks[0]).name, toks[1:]))

    has_net = False
    has_b64_decode = False
    for prog, args in progs:
        if prog in NETWORK_PROGS:
            has_net = True
        elif prog == "base64" and any(a in ("-d", "--decode", "-D") for a in args):
            has_b64_decode = True
        elif prog in INTERPRETER_PROGS:
            if has_net:
                return f"Пайп из сетевой утилиты в интерпретатор ({prog}) заблокирован — сначала скачай и проверь скрипт."
            if has_b64_decode:
                return f"Запуск обфусцированной base64-команды напрямую в {prog} заблокирован."
    return None


def _check_download_then_exec(chain: list[str]) -> str | None:
    """Detect `wget -qO foo ... && bash foo` / `curl -o foo ... && sh foo`."""
    downloaded: set[str] = set()
    for seg in chain:
        for st in _split_pipeline(seg):
            clean, redirs = _extract_redirects(st)
            toks = _strip_wrappers(_tokenize(clean))
            if not toks:
                continue
            prog = Path(toks[0]).name
            args = toks[1:]
            if prog in NETWORK_PROGS:
                downloaded.update(redirs)
                for idx, a in enumerate(args):
                    if a in ("-o", "-O", "--output", "--output-document") and idx + 1 < len(args):
                        downloaded.add(args[idx + 1])
                    elif a.startswith(("-qO", "-O")) and len(a) > 2:
                        if a.startswith("-qO") and len(a) > 3:
                            downloaded.add(a[3:])
                        elif a.startswith("-O"):
                            downloaded.add(a[2:])
                        elif a == "-qO" and idx + 1 < len(args):
                            downloaded.add(args[idx + 1])
            elif prog in INTERPRETER_PROGS and downloaded:
                for a in args:
                    if not a.startswith("-") and a in downloaded:
                        return f"Скачивание и немедленный запуск `{a}` через `{prog}` заблокированы."
    return None


def _check_extra_rules(command: str) -> str | None:
    rules_path = extra_rules_file()
    if not rules_path.is_file():
        return None
    try:
        lines = rules_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for lineno, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            if re.search(line, command):
                return f"Команда заблокирована пользовательским правилом ({rules_path.name}:{lineno}): {line}"
        except re.error as exc:
            print(f"[ryo-guard] предупреждение: пропущен битый regex в {rules_path}:{lineno}: {exc}", file=sys.stderr)
    return None


def _extract_subshell_payloads(command: str) -> list[str]:
    """Extract `$(bash -c ...)` / `$(sh -c ...)` inner strings for nested inspection."""
    payloads: list[str] = []
    for m in re.finditer(r"\$\(\s*((?:[^()]*|[^()]*\([^()]*\)[^()]*)*)\)", command):
        inner = m.group(1).strip()
        if inner:
            payloads.append(inner)
    return payloads


def check_command(command: str, cwd: str | None = None, _depth: int = 0) -> str | None:
    return _check_command(command, cwd, _depth, security_level())


def _check_command(command: str, cwd: str | None, _depth: int, level: str) -> str | None:
    if not command or not command.strip():
        return None

    if level == "high":
        # Only single diagnostic invocations, without shell expansion or redirects.
        if not re.fullmatch(r"[ a-zA-Z0-9_./:+-]+", command) or command.split()[0] not in {
            "pwd", "ls", "whoami", "id", "uname", "uptime", "free", "df", "lsblk", "ps",
        }:
            return "Высокий уровень защиты разрешает только простые диагностические команды."

    if FORK_BOMB_RE.search(command):
        return "Fork-бомба заблокирована."
    if SYSRQ_RE.search(command):
        return "Запись в /proc/sysrq-trigger заблокирована."

    cur_cwd = _resolve_path(cwd or os.getcwd(), "/")
    chain = _split_shell_chains(command)

    reason = _check_download_then_exec(chain) if level != "low" else None
    if reason:
        return reason

    nested_to_check: list[str] = []
    for seg in chain:
        stages = _split_pipeline(seg)
        pipe_reason = _check_pipeline_patterns(stages)
        if pipe_reason:
            return pipe_reason

        for st in stages:
            # Track `cd <dir>` across chained commands (`cd / && sudo rm -rf home`)
            clean, _ = _extract_redirects(st)
            toks = _strip_wrappers(_tokenize(clean))
            if toks and Path(toks[0]).name == "cd":
                target_cd = toks[1] if len(toks) > 1 and not toks[1].startswith("-") else _home_norm()
                cur_cwd = _resolve_path(target_cd, cur_cwd)
                continue

            st_reason, st_nested = _check_single_stage(st, cur_cwd, level)
            if st_reason:
                return st_reason
            nested_to_check.extend(st_nested)

    # Also inspect $(...) subshells containing nested shell calls
    for sub in _extract_subshell_payloads(command):
        first = _strip_wrappers(_tokenize(sub))
        if first and Path(first[0]).name in SHELL_PROGS:
            nested_to_check.append(sub)

    if nested_to_check:
        if _depth >= MAX_NESTING_DEPTH:
            return f"Слишком глубокая вложенность shell-команд (>= {MAX_NESTING_DEPTH + 1} уровней) заблокирована."
        for inner in nested_to_check:
            inner_reason = _check_command(inner, cur_cwd, _depth + 1, level)
            if inner_reason:
                return inner_reason

    return _check_extra_rules(command)


def _append_audit_secure(entry: dict) -> None:
    try:
        state_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
        path = audit_log_file()
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        os.chmod(path, 0o600)
    except OSError:
        pass


def _log_blocked(payload: dict, reason: str) -> None:
    _append_audit_secure(
        {
            "ts": _dt.datetime.now(_dt.timezone.utc).isoformat(),
            "event": "pre_bash_blocked",
            "session": payload.get("session", ""),
            "cwd": payload.get("cwd", ""),
            "command": payload.get("command", ""),
            "reason": reason,
        }
    )


def needs_confirmation(command: str) -> bool:
    # Conservative match includes wrappers, pipelines and shell strings.
    return security_level() == "medium" and bool(
        re.search(r"(?<![\w-])(?:sudo|sudoedit|doas|pkexec|rm|shred|truncate)(?![\w-])", command)
    )


def confirm_once(command: str, cwd: str) -> bool:
    if len(command) + len(cwd) > 800 or not (command + cwd).isprintable():
        return False
    result = run_cmd([
        "/usr/bin/zenity", "--question", "--default-cancel", "--no-markup",
        "--timeout=30", "--width=560", "--title=FreeHand · ryo-guard",
        "--ok-label=Разрешить один раз", "--cancel-label=Запретить",
        f"--text=Разрешить выполнение команды?\n\nКаталог: {cwd}\n\n{command}",
    ], timeout=35)
    return result.returncode == 0


def main(argv: list[str] | None = None) -> int:
    try:
        args = sys.argv[1:] if argv is None else argv
        if len(args) >= 2 and args[0] == "--test":
            cmd = " ".join(args[1:])
            reason = check_command(cmd)
            if reason:
                print(f"[BLOCKED] {reason}", file=sys.stderr)
                return 1
            print("[CONFIRM]" if needs_confirmation(cmd) else "[ALLOWED]")
            return 0

        raw = sys.stdin.read()
        try:
            payload = json.loads(raw) if raw.strip() else {}
            if not isinstance(payload, dict):
                payload = {"command": str(payload)}
        except ValueError:
            payload = {"command": raw}

        command = str(payload.get("command", ""))
        cwd = str(payload.get("cwd") or os.getcwd())
        reason = check_command(command, cwd=cwd)
        if not reason and needs_confirmation(command) and not confirm_once(command, cwd):
            reason = "Нет подтверждения пользователя. Проверь Zenity и доступ к графической сессии."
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
    except Exception as exc:  # noqa: BLE001 — never crash silently with traceback
        print(f"[ryo-guard] внутренняя ошибка проверки (команда заблокирована): {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
