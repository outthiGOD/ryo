"""Expose the local indexing subset of Context Mode to FreeHand over MCP stdio."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

from . import config

PACKAGE = Path(__file__).with_name("vendor") / "context-mode-2.2.22.tgz"
SHA256 = "d264c6c7fe0b3fdbca9d2c135ddef6169b2de44ffcec4dc3e8eb1e12b5470e51"
DESCRIPTIONS = {
    "ctx_index": "Index text or one file inside the current project for later local search. No URL, directory, shell or code execution.",
    "ctx_search": "Retrieve relevant snippets from the local project index built by ctx_index. Use Context7 only for separate authorized public library-documentation lookup.",
    "ctx_stats": "Report statistics for the local Context Mode index. This server does not manage FreeHand's conversation or compact its context.",
}
TOOLS = set(DESCRIPTIONS)


def allowed(request):
    if not isinstance(request, dict):
        return False
    method = request.get("method")
    if method != "tools/call":
        return method in ("initialize", "notifications/initialized", "ping", "tools/list")
    params = request.get("params")
    if not isinstance(params, dict) or not isinstance(params.get("name"), str) or params["name"] not in TOOLS:
        return False
    args = params.get("arguments", {})
    if not isinstance(args, dict):
        return False
    if params["name"] != "ctx_index":
        return True
    if set(args) - {"path", "content", "source"}:
        return False
    if ("source" in args and not isinstance(args["source"], str)) or ("path" in args and "content" in args):
        return False
    if "path" not in args:
        return isinstance(args.get("content"), str)
    if not isinstance(args["path"], str):
        return False
    try:
        path = Path(args["path"]).resolve()
        return path.is_relative_to(Path.cwd()) and path.is_file()
    except (OSError, ValueError, RuntimeError):
        return False


def bridge(proc):
    for line in sys.stdin:
        request = json.loads(line)
        if not allowed(request):
            if isinstance(request, dict) and "id" in request:
                print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "error": {
                    "code": -32602, "message": "Use local project files, text, search or stats only."}}), flush=True)
            continue
        proc.stdin.write(json.dumps(request) + "\n")
        proc.stdin.flush()
        if "id" not in request:
            continue
        for raw in proc.stdout:
            response = json.loads(raw)
            if response.get("id") != request["id"]:
                continue
            if "result" in response:
                # The upstream server's own instructions require ctx_execute and
                # ctx_batch, which ryo intentionally does not expose. Never leak
                # those instructions into the FreeHand tool registry.
                if request["method"] == "initialize":
                    response["result"]["instructions"] = (
                        "Local indexing only: use ctx_index for text or one project file, "
                        "ctx_search for indexed content, and ctx_stats for index statistics. "
                        "Use FreeHand's normal tools for other work. No URL fetching or code execution.")
                elif request["method"] == "tools/list":
                    items = response["result"]["tools"]
                    response["result"]["tools"] = [t for t in items if t["name"] in TOOLS]
                    for tool in response["result"]["tools"]:
                        if tool["name"] == "ctx_index":
                            tool["inputSchema"]["properties"].pop("url", None)
                        tool["description"] = DESCRIPTIONS[tool["name"]]
            print(json.dumps(response), flush=True)
            break


def data_environment():
    """Keep ryo's default index separate from other editors' Context Mode data."""
    env = os.environ.copy()
    if not env.get("CONTEXT_MODE_DATA_DIR"):
        root = config.state_dir() / "context-mode"
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        env["CONTEXT_MODE_DATA_DIR"] = str(root)
    return env


def main():
    node = shutil.which("node")
    if not node or subprocess.run([node, "-e", "const [a,b]=process.versions.node.split('.').map(Number);"
                                  "process.exit(a>24||a===24&&b>=15?0:1)"]).returncode:
        raise SystemExit("Context Mode requires Node.js >= 24.15.0")
    if hashlib.sha256(PACKAGE.read_bytes()).hexdigest() != SHA256:
        raise SystemExit("Context Mode checksum mismatch")
    with tempfile.TemporaryDirectory(prefix="ryo-tmp-", dir=config.temporary_dir()) as tmp:
        script = Path(tmp) / "server.mjs"
        with tarfile.open(PACKAGE) as archive:
            script.write_bytes(archive.extractfile("package/server.mjs").read())
        # The OpenCode adapter resolves projects from the caller's working directory.
        with subprocess.Popen([node, str(script), "--agent", "opencode"], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True, encoding="utf-8", env=data_environment()) as proc:
            bridge(proc)


if __name__ == "__main__":
    main()
