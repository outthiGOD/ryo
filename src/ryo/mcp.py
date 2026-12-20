"""Small, on-demand FreeHand stdio servers. Only fixed tools, no shell or path parameters."""
from __future__ import annotations

import json
import sys

from . import __version__, basalt, config, magnitude


def resources():
    return {"gpu": magnitude.query_nvidia(), **config.system_resources()}


def services():
    result = {}
    for unit in (config.SVC_MAGNITUDE, basalt.UNIT, config.SVC_FREEHAND, config.SVC_COMFYUI):
        proc = config.run_cmd(["systemctl", "--user", "is-active", unit], timeout=3)
        result[unit] = proc.stdout.strip() or "unknown"
    return result


def git(*args):
    proc = config.run_cmd([
        "git", "--no-pager", "--no-optional-locks", "-c", "core.fsmonitor=false",
        "-c", "core.hooksPath=/dev/null", *args,
    ], timeout=6)
    if proc.returncode:
        raise ValueError("Git недоступен или текущая папка не является доверенным репозиторием.")
    return {"output": proc.stdout[:12000], "truncated": len(proc.stdout) > 12000}


def status():
    return git("status", "--short", "--branch", "--ignore-submodules=all", "--untracked-files=normal")


def changes():
    flags = ["--stat", "--no-ext-diff", "--no-textconv", "--ignore-submodules=all"]
    return {"staged": git("diff", "--cached", *flags), "unstaged": git("diff", *flags)}


def history():
    return git("log", "-8", "--no-show-signature", "--format=%h %as %s")


TOOLS = {
    "ryo-system": {
        "resources": ("Local GPU, VRAM, available RAM and disk space.", resources),
        "services": ("User service states for Magnitude, Basalt, FreeHand and ComfyUI.", services),
    },
    "ryo-git": {
        "status": ("Branch and working tree status in the current trusted repository.", status),
        "changes": ("Staged and unstaged diff statistics, without patch contents.", changes),
        "history": ("Last eight commit subjects with dates and short IDs.", history),
    },
}


def reply(server, message):
    if not isinstance(message, dict) or "id" not in message:
        return None
    response = {"jsonrpc": "2.0", "id": message["id"]}
    tools = TOOLS[server]
    method = message.get("method")
    if method == "initialize":
        response["result"] = {
            "protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
            "serverInfo": {"name": server, "version": __version__},
        }
    elif method == "ping":
        response["result"] = {}
    elif method == "tools/list":
        response["result"] = {"tools": [
            {"name": name, "description": desc, "annotations": {"readOnlyHint": True},
             "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}}
            for name, (desc, _) in tools.items()
        ]}
    elif method == "tools/call":
        params = message.get("params")
        name = params.get("name") if isinstance(params, dict) else None
        if not isinstance(name, str) or name not in tools or params.get("arguments", {}) != {}:
            response["error"] = {"code": -32602, "message": "Expected a known tool and empty arguments"}
        else:
            try:
                text = json.dumps(tools[name][1](), ensure_ascii=False)
                failed = False
            except (OSError, ValueError) as exc:
                text, failed = str(exc), True
            response["result"] = {"content": [{"type": "text", "text": text}], "isError": failed}
    else:
        response["error"] = {"code": -32601, "message": "Method not found"}
    return response


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in TOOLS:
        return 2
    for line in sys.stdin:
        try:
            answer = reply(sys.argv[1], json.loads(line))
        except ValueError:
            answer = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid JSON"}}
        if answer is not None:
            print(json.dumps(answer), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
