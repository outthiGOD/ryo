"""Small, on-demand FreeHand stdio servers. Fixed read-only tools, no shell or user-supplied path parameters."""
from __future__ import annotations

import json
import sys

from . import __version__, basalt, config, local_tools, magnitude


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


NO_ARGS = local_tools.schema({})
TOOLS = {
    **local_tools.TOOLS,
    "ryo-system": {
        "resources": ("Local GPU, VRAM, available RAM and disk space.", resources, NO_ARGS),
        "services": ("User service states for Magnitude, Basalt, FreeHand and ComfyUI.", services, NO_ARGS),
    },
    "ryo-git": {
        "status": ("Branch and working tree status in the current trusted repository.", status, NO_ARGS),
        "changes": ("Staged and unstaged diff statistics, without patch contents.", changes, NO_ARGS),
        "history": ("Last eight commit subjects with dates and short IDs.", history, NO_ARGS),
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
             "inputSchema": spec}
            for name, (desc, _, spec) in tools.items()
        ]}
    elif method == "tools/call":
        params = message.get("params")
        name = params.get("name") if isinstance(params, dict) else None
        args = params.get("arguments", {}) if isinstance(params, dict) else None
        if not isinstance(name, str) or name not in tools or not local_tools.valid_args(args, tools[name][2]):
            response["error"] = {"code": -32602, "message": "Unknown tool or invalid tool arguments"}
        else:
            try:
                text = json.dumps(tools[name][1](**args), ensure_ascii=False)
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
    # Bound one JSONL frame before decoding. A 64-K-character payload encoded as
    # JSON escapes still fits; an oversized frame is discarded through its newline.
    source = sys.stdin.buffer
    limit = 1024 * 1024
    while line := source.readline(limit + 1):
        try:
            if len(line) > limit:
                while line and not line.endswith(b"\n"):
                    line = source.readline(limit + 1)
                raise ValueError("Message too large")
            answer = reply(sys.argv[1], local_tools.bounded_json(line.decode("utf-8")))
        except (ValueError, RecursionError):
            answer = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid JSON"}}
        if answer is not None:
            print(json.dumps(answer), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
