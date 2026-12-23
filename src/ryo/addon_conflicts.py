"""Conservative duplicate/scope detection for the FreeHand registry.

No third-party tool starts here. A similar name or similar purpose is not proof
that two servers provide the same data or have the same permissions.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path


# Compare all settings. Only normalize FreeHand's documented absent/empty
# defaults; don't resolve interpreter symlinks (they can select another venv),
# strip credentials, remove arguments or guess that two packages are equivalent.
def server_key(spec):
    if not isinstance(spec, dict) or not (spec.get("command") or spec.get("url")):
        return None
    if bool(spec.get("command")) == bool(spec.get("url")):
        return None
    clean = spec.copy()
    for key, value in (("args", []), ("env", {}), ("headers", {}), ("persistent", False)):
        if key in clean and type(clean[key]) is type(value) and clean[key] == value:
            clean.pop(key)
    return json.dumps(clean, sort_keys=True)


def server_aliases(name, spec, current):
    key = server_key(spec)
    if key is None:
        return []
    return sorted(other for other, value in current.items() if other != name and server_key(value) == key)


def alias_text(aliases):
    # Don't expose config arguments, URLs or header values.
    return ", ".join(repr(name) for name in aliases)


def skill_name(path):
    """The name FreeHand 0.1.6 reads, including directory fallback.

    Read only the same bounded prefix as the upstream scanner, never run file
    content, and don't print its descriptions or other metadata.
    """
    try:
        if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
            return None
        with path.open(encoding="utf-8", errors="replace") as src:
            lines = src.read(8000).splitlines()
    except OSError:
        return None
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
    return name or path.parent.name


def skill_paths(root, names):
    matches = {name: [] for name in names}
    for path in sorted(root.glob("*/SKILL.md")) if root.is_dir() and not root.is_symlink() and not root.parent.is_symlink() else ():
        if path.is_symlink() or path.parent.is_symlink():
            # The declared name is unknown unless we read the target; only flag
            # a potential collision whose directory already carries that name.
            if path.parent.name.lower() in names:
                matches[path.parent.name.lower()].append(path)
            continue
        name = skill_name(path)
        if name is not None and name.lower() in names:
            matches[name.lower()].append(path)
    return matches


def cwd_scopes(cfg, cwd=None):
    """Match FreeHand's trusted git-root + cwd discovery order, read-only."""
    cwd = (cwd or Path.cwd()).resolve()
    try:
        reply = subprocess.run(["git", "-c", "core.fsmonitor=false", "rev-parse", "--show-toplevel"],
                               cwd=cwd, capture_output=True, text=True, timeout=5)
        root = Path(reply.stdout.strip()) if reply.returncode == 0 and reply.stdout.strip() else cwd
    except (OSError, subprocess.SubprocessError):
        root = cwd
    projects = cfg.get("projects", {})
    if not isinstance(projects, dict) or projects.get(str(root)) != "trusted":
        return []
    return list(dict.fromkeys([root, cwd]))


def command_paths(dirs, names):
    """FreeHand treats command filenames case-insensitively and later paths win."""
    matches = {name: [] for name in names}
    for root in dirs:
        for path in sorted(root.glob("*.md")) if root.is_dir() and not root.is_symlink() and not root.parent.is_symlink() else ():
            name = path.stem.lower()
            if name in names and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", name) and (path.is_symlink() or path.is_file()):
                matches[name].append(path)
    return matches
