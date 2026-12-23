"""
ryo post_bash audit logger & formatted audit viewer.

Hook mode (stdin JSON from FreeHand):
  Appends executed commands and exit codes to ~/.local/state/ryo/audit.jsonl (0600).
"""
from __future__ import annotations

from collections import deque
import datetime as _dt
import json
import os
import sys
from typing import Any

from ryo.config import (
    C_BOLD,
    C_DIM,
    C_GREEN,
    C_RED,
    C_RESET,
    C_YELLOW,
    audit_log_file,
    info,
    state_dir,
)


def read_entries(*, limit: int = 30, blocked_only: bool = False) -> list[dict[str, Any]]:
    if limit <= 0:
        return []
    path = audit_log_file()
    if not path.is_file():
        return []
    buf: deque[dict[str, Any]] = deque(maxlen=limit)
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if not isinstance(item, dict):
                continue
            if blocked_only and item.get("event") != "pre_bash_blocked":
                continue
            buf.append(item)
    return list(buf)


def print_audit(*, limit: int = 30, blocked_only: bool = False) -> int:
    rows = read_entries(limit=limit, blocked_only=blocked_only)
    if not rows:
        info("Журнал аудита пуст.")
        return 0
    header = "Заблокированные команды" if blocked_only else f"Последние {len(rows)} команд агента"
    print(f"\n{C_BOLD}══ {header} ({audit_log_file()}) ══{C_RESET}")
    for row in rows:
        ts = str(row.get("ts", ""))[:19].replace("T", " ")
        cmd = str(row.get("command", "")).replace("\n", " ↵ ")
        if len(cmd) > 100:
            cmd = cmd[:97] + "..."
        if row.get("event") == "pre_bash_blocked":
            badge = f"{C_RED}BLOCKED{C_RESET}"
            extra = f"  {C_YELLOW}{row.get('reason', '')}{C_RESET}"
        else:
            code = row.get("exit_code")
            dur = row.get("duration_s")
            if code is None:
                badge = f"{C_DIM}---    {C_RESET}"
            elif code == 0:
                badge = f"{C_GREEN}OK  0  {C_RESET}"
            else:
                badge = f"{C_RED}ERR {str(code):<3}{C_RESET}"
            extra = f" {C_DIM}({dur}s){C_RESET}" if dur is not None else ""
        print(f"  {C_DIM}{ts}{C_RESET}  {badge}  {cmd}{extra}")
    print()
    return 0


def main() -> int:
    raw = sys.stdin.read()
    if not raw.strip():
        return 0
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            return 0
    except ValueError:
        return 0

    try:
        state_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
        path = audit_log_file()
        entry = {
            "ts": _dt.datetime.now(_dt.timezone.utc).isoformat(),
            "event": "post_bash",
            "session": payload.get("session", ""),
            "cwd": payload.get("cwd", ""),
            "command": payload.get("command", ""),
            "exit_code": payload.get("exit_code"),
            "duration_s": payload.get("duration_s"),
        }
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            os.fchmod(fd, 0o600)
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
