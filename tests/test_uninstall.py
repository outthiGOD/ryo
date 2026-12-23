"""Run uninstall.sh only in a disposable synthetic HOME with command stubs.

No real systemctl, sudo, uv, ryo, loginctl, package manager or service is called.
Every rm/rmdir invocation is confined to the fixture root (including symlink
resolution) by a test shim. Python's HOME and temporary root are isolated.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")
REAL_RM = shutil.which("rm")
REAL_RMDIR = shutil.which("rmdir")


class UninstallRegression(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="ryo-uninstall-test-"))).resolve()
        self.home = self.root / "home"
        self.bin = self.root / "bin"
        self.tmp = self.root / "tmp"
        self.outside = self.root / "outside-home"
        for directory in (self.home, self.bin, self.tmp, self.outside):
            directory.mkdir()
        self.trace = self.root / "commands.jsonl"
        self.script = self.root / "uninstall.sh"
        self.script.write_bytes((REPO / "uninstall.sh").read_bytes())
        helper = self.root / "src/ryo/uninstall.py"
        helper.parent.mkdir(parents=True)
        helper.write_bytes((REPO / "src/ryo/uninstall.py").read_bytes())
        self.install_mock_commands()
        self.seed()

    def install_mock_commands(self):
        # Do not inherit system PATH; utilities below cannot launch the actual
        # service managers/package tools that uninstall.sh may name.
        for name in ("cat", "grep", "sed", "awk", "find", "dirname", "basename", "sort", "head", "tail",
                     "cut", "tr", "realpath", "readlink", "mktemp", "stat", "ls", "date", "wc", "flock",
                     "cmp", "sha256sum", "diff", "test", "env", "printf"):
            path = shutil.which(name)
            if path:
                (self.bin / name).symlink_to(path)
        (self.bin / "bash").symlink_to(BASH)
        # The rm guard is not a fake removal: it calls the real utility only
        # when each target is inside the disposable fixture, including links.
        mock = self.root / "mock_command.py"
        mock.write_text(f"#!{sys.executable}\n" + '''import json, os, shutil, subprocess, sys
from pathlib import Path
name = Path(sys.argv[0]).name
args = sys.argv[1:]
root = Path(os.environ["FIXTURE_ROOT"]).resolve()
home = Path.home()
assert home == root / "home", f"Unexpected HOME: {home}"
with open(os.environ["FIXTURE_TRACE"], "a", encoding="utf-8") as fp:
    fp.write(json.dumps([name, *args], ensure_ascii=False) + "\\n")
if name == "id":
    print("1000" if "-u" in args else "uid=1000(fixture) gid=1000(fixture)")
    sys.exit(0)
if name == "whoami":
    print("fixture")
    sys.exit(0)
if name in {"rm", "rmdir"}:
    options = True
    for arg in args:
        if arg == "--" and options:
            options = False
            continue
        if options and arg.startswith("-"):
            continue
        target = Path(arg)
        # Absolute path, symlink-target and parent all must be fixture-local.
        if not (target.absolute().is_relative_to(root) and target.resolve().is_relative_to(root)
                and target.parent.resolve().is_relative_to(root)):
            print("TEST GUARD: refused non-fixture removal", file=sys.stderr)
            sys.exit(97)
    exe = os.environ["FIXTURE_REAL_RM" if name == "rm" else "FIXTURE_REAL_RMDIR"]
    sys.exit(subprocess.run([exe, *args]).returncode)
if name == "systemctl":
    if "show" in args:
        if any("LoadState" in arg for arg in args):
            print("loaded")
        elif any("FragmentPath" in arg for arg in args):
            unit = next((arg for arg in args if arg.endswith(".service")), "none")
            print(home / ".config/systemd/user" / unit)
    if os.environ.get("FAIL_SYSTEMCTL") and ("disable" in args or "stop" in args):
        print("synthetic systemctl failure", file=sys.stderr)
        sys.exit(17)
    if "is-active" in args:
        print("inactive")
        sys.exit(3)
    if "is-enabled" in args:
        print("disabled")
        sys.exit(1)
    sys.exit(0)
if name == "uv":
    if os.environ.get("FAIL_UV") and args == ["tool", "uninstall", "ryo"]:
        print("synthetic uv failure", file=sys.stderr)
        sys.exit(18)
    if args[:2] == ["tool", "list"]:
        if (home / ".local/share/uv/tools/ryo").exists():
            print("ryo v0.0.0")
    elif args == ["tool", "uninstall", "ryo"]:
        shutil.rmtree(home / ".local/share/uv/tools/ryo", ignore_errors=True)
    sys.exit(0)
if name == "ryo":
    if args == ["fh", "addons", "remove"]:
        sys.exit(19 if os.environ.get("FAIL_ADDONS") else 0)
    if args == ["--version"]:
        print("ryo 0.0.0")
        sys.exit(0)
    print("Unexpected mocked ryo command", file=sys.stderr)
    sys.exit(96)
if name == "python3":
    expected = root / "src/ryo/uninstall.py"
    if len(args) < 2 or args[0] != "-I" or Path(args[1]).resolve() != expected:
        print("Unexpected Python invocation in fixture", file=sys.stderr)
        sys.exit(94)
    code = "import runpy,sys; runpy.run_path(sys.argv.pop(1)); sys.argv=sys.argv[1:]; runpy.run_path(sys.argv[0],run_name='__main__')"
    # Load the filesystem guard explicitly inside isolated Python (ordinary
    # PYTHONPATH is ignored by -I), then execute the unmodified copied helper.
    sys.exit(subprocess.run([sys.executable, "-I", "-c", code, str(root / "guard/sitecustomize.py"), *args[1:]]).returncode)
if name == "sudo":
    # Translate exactly the one supported sudoers target to a fixture file.
    # No absolute host path is ever accessed and no real sudo is executed.
    target = root / "mock-etc-sudoers.d/90-ryo"
    if not args or args[-1] != "/etc/sudoers.d/90-ryo":
        sys.exit(93)
    if args[:-1] == ["test", "-e"]:
        sys.exit(int(not target.exists()))
    if args[:-1] == ["test", "!", "-L"]:
        sys.exit(int(target.is_symlink()))
    if args[:-1] == ["test", "!", "-e"]:
        sys.exit(int(target.exists()))
    if args[:-1] == ["cat", "--"]:
        print(target.read_text(), end="")
        sys.exit(0)
    if args[:-1] == ["rm", "-f", "--"]:
        target.unlink(missing_ok=True)
        sys.exit(0)
    sys.exit(93)
if name in {"loginctl", "update-desktop-database"}:
    sys.exit(0)
print("Unexpected command", name, file=sys.stderr)
sys.exit(95)
''')
        mock.chmod(0o700)
        for name in ("id", "whoami", "systemctl", "uv", "ryo", "sudo", "loginctl", "update-desktop-database", "rm", "rmdir", "python3"):
            (self.bin / name).symlink_to(mock)
        self.mock = mock
        # Guard Python-side mutations too: sitecustomize audits real writes,
        # renames and unlinks; subprocess mocks still enforce the shell side.
        guard_dir = self.root / "guard"
        guard_dir.mkdir()
        guard_dir.joinpath("sitecustomize.py").write_text('''import os, sys
from pathlib import Path
root = Path(os.environ["FIXTURE_ROOT"]).resolve()

def check(path, fd=-1):
    if isinstance(path, int) or path is None:
        return
    p = Path(os.fsdecode(path))
    if not p.is_absolute() and isinstance(fd, int) and fd >= 0:
        p = Path(os.readlink(f"/proc/self/fd/{fd}")) / p
    if str(p) == "/dev/null":
        return
    if not (p.absolute().is_relative_to(root) and p.resolve().is_relative_to(root)):
        raise PermissionError("TEST GUARD: refused non-fixture Python mutation")

def guard(event, args):
    if event == "open":
        path, mode, flags = args
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
            check(path)
    elif event in ("os.remove", "os.rmdir"):
        check(args[0], args[1])
    elif event in ("os.mkdir", "os.chmod", "os.chown", "os.utime"):
        check(args[0], args[-1])
    elif event in ("os.rename", "os.link"):
        check(args[0], args[2]); check(args[1], args[3])
    elif event == "os.symlink":
        check(args[1], args[-1])
    elif event == "shutil.rmtree":
        check(args[0], args[1])

sys.addaudithook(guard)
''')
        self.guard_dir = guard_dir

    def put(self, rel, text="synthetic data"):
        path = self.home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def seed(self):
        self.connections = {"external": {"name": "Synthetic external ChatGPT", "config": {"provider": "openai-chat", "auth": "chatgpt"}},
                            "other": {"name": "Synthetic user profile", "config": {"api_base": "https://example.invalid"}},
                            "ryo-magnitude": {"name": "Synthetic local profile", "config": {"provider": "openai-chat", "auth": "none", "api_base": "http://127.0.0.1:8080/v1"}}}
        self.user_config = {"connections": self.connections, "active_connection": "external", "model": "synthetic-model",
                            "hooks": {"pre_bash": [{"command": "ryo-guard"}, {"command": "other-guard --flag"}],
                                      "post_bash": [{"command": "python3 -m ryo.audit"}, {"command": "other-audit"}]},
                            "mcp_servers": {"custom-server": {"command": "fixture-tool"}, "ryo-system": {"command": "synthetic-owned-tool"},
                                            "ryo-git": {"command": "synthetic-user-modified-tool"},
                                            "ryo-data": {"command": "synthetic-data-tool"},
                                            "ryo-time": {"command": "synthetic-user-time-tool"}},
                            "other": {"setting": 42}}
        self.put(".freehand/config.json", json.dumps(self.user_config, ensure_ascii=False))
        self.put(".freehand/AGENTS.md", "Before user instructions\n\n<!-- ryo:begin -->\nryo-managed instructions\n<!-- ryo:end -->\n\nAfter user instructions\n")
        self.put(".freehand/AGENTS.md.ryo-backup", "Original user instructions")
        for rc in (".bashrc", ".zshrc"):
            self.put(rc, "# user before\n# >>> ryo >>>\nexport PATH=\"$HOME/.local/bin:$PATH\"\n# <<< ryo <<<\n# user after\n")
        ryo = self.put(".local/bin/ryo", self.mock.read_text())
        ryo.chmod(0o700)
        for path in (".local/bin/ryo-freehand-wrapper", ".local/bin/ryo-guard", ".local/bin/ryo-audit",
                     ".local/share/bash-completion/completions/ryo", ".local/share/zsh/site-functions/_ryo",
                     ".config/fish/completions/ryo.fish", ".config/fish/conf.d/ryo.fish",
                     ".local/share/applications/ryo-freehand.desktop", ".local/share/applications/ryo-comfyui.desktop",
                     ".local/share/ryo/source.py", ".local/share/ryo.previous/source.py", ".local/share/ryo.recovery/source.py",
                     ".local/share/.ryo-update.lock", ".local/share/uv/tools/ryo/metadata", ".local/share/ryo-tmp-update-fixture/staged/file",
                     ".config/ryo/presets.toml", ".config/ryo/engine-off", ".local/state/ryo/audit.jsonl",
                     ".local/state/ryo/backups/20260101-000000-000000/manifest.json", ".cache/ryo/tmp/ryo-tmp-download-fixture/file",
                     ".local/share/ryo-basalt/models/fixture.basalt", ".freehand/ryo-tmp-fixture/config.json"):
            self.put(path)
        fingerprint = lambda item: hashlib.sha256(json.dumps(item, sort_keys=True).encode()).hexdigest()
        self.put(".freehand/skills/ryo-docs/SKILL.md", "synthetic managed skill")
        self.put(".freehand/skills/ryo-debug/SKILL.md", "synthetic user-edited skill")
        self.put(".freehand/skills/unslop/references/rtl.md", "synthetic managed asset")
        self.put(".freehand/skills/unslop/references/cjk.md", "synthetic user-edited asset")
        self.put(".freehand/commands/ryo-handoff.md", "synthetic managed command")
        self.put(".freehand/skills/ryo-table-check/SKILL.md", "synthetic managed optional skill")
        self.put(".freehand/commands/ryo-tmp-command-fixture/file")
        owned = {"command/ryo-handoff": fingerprint("synthetic managed command"),
                 "ryo-data": fingerprint(self.user_config["mcp_servers"]["ryo-data"]),
                 "ryo-time": fingerprint({"command": "old-time-tool"}),
                 "ryo-table-check": fingerprint("synthetic managed optional skill"),
                 "ryo-docs": fingerprint("synthetic managed skill"),
                 "ryo-debug": fingerprint("original managed skill"),
                 "ryo-system": fingerprint(self.user_config["mcp_servers"]["ryo-system"]),
                 "ryo-git": fingerprint({"command": "old-managed-command"}),
                 "unslop/references/rtl.md": hashlib.sha256(b"synthetic managed asset").hexdigest(),
                 "unslop/references/cjk.md": hashlib.sha256(b"old-managed-asset").hexdigest()}
        self.put(".config/ryo/freehand-addons.json", json.dumps({"owned": owned, "disabled": []}))
        # Verified signatures are those installed by this repository, not a
        # guessed name that happens to refer to an unrelated service.
        for unit in ("magnitude.service", "ryo-freehand.service", "ryo-comfyui.service"):
            self.put(".config/systemd/user/" + unit, (REPO / "systemd" / unit).read_text())
        self.put(".config/systemd/user/ryo-basalt.service", "[Unit]\nDescription=Basalt inference server for ryo\n[Service]\nExecStart=\"%h/.local/share/ryo-basalt/fixture-v1/bin/basalt\" serve --config \"%h/.config/ryo/basalt.json\"\n")
        self.unowned = {
            ".freehand/config.json.bak": "external backup",
            ".freehand/config.lock": "shared lock",
            ".freehand/chats/keep.json": "user chat",
            ".freehand/commands/user-command.md": "user command",
            ".freehand/skills/user-skill/SKILL.md": "user skill",
            ".freehand/skills/ryo-debug/SKILL.md": "synthetic user-edited skill",
            ".freehand/skills/unslop/references/cjk.md": "synthetic user-edited asset",
            ".freehand/something.tmp": "unrelated tmp",
            ".local/share/comfyui/models/keep.safetensors": "user image model",
            ".magnitude/models/keep.gguf": "user model",
            ".magnitude/config.json": "unrelated config",
            ".local/share/uv/tools/other/metadata": "other uv package",
            ".cache/uv/other": "shared uv cache",
            ".context-mode/independent-index.sqlite": "independent context mode data",
            ".local/state/other/audit.jsonl": "other app log",
            ".local/share/ryo-unrelated/keep": "adjacent unrelated app",
            ".local/share/tmp-unrelated/keep": "adjacent unrelated tmp",
            ".config/systemd/user/other.service": "[Service]\nExecStart=/bin/true\n",
            ".local/bin/other-tool": "other app executable",
        }
        for path, value in self.unowned.items():
            self.put(path, value)
        (self.outside / "sentinel").write_text("outside-home sentinel", encoding="utf-8")
        self.sudoers = self.root / "mock-etc-sudoers.d/90-ryo"
        self.sudoers.parent.mkdir()
        self.sudoers.write_text("fixture ALL=(ALL:ALL) NOPASSWD: ALL\n", encoding="utf-8")
        self.other_sudoers = self.sudoers.with_name("91-other")
        self.other_sudoers.write_text("unrelated fixture policy", encoding="utf-8")

    def snapshot(self):
        snapshot = {}
        for p in self.home.rglob("*"):
            rel = str(p.relative_to(self.home))
            if p.is_symlink():
                snapshot[rel] = ("link", os.readlink(p))
            elif p.is_dir():
                snapshot[rel] = ("dir",)
            else:
                snapshot[rel] = ("file", p.read_bytes(), p.stat().st_mode)
        return snapshot

    def calls(self):
        return [json.loads(line) for line in self.trace.read_text().splitlines()] if self.trace.exists() else []

    def execute(self, *args, answer="", **extra):
        self.assertEqual(self.home.parent, self.root)
        self.assertNotEqual(self.home, Path.home())
        env = {"PATH": str(self.bin), "HOME": str(self.home), "TMPDIR": str(self.tmp),
               "XDG_CONFIG_HOME": str(self.home / ".config"), "XDG_DATA_HOME": str(self.home / ".local/share"),
               "XDG_CACHE_HOME": str(self.home / ".cache"), "XDG_STATE_HOME": str(self.home / ".local/state"),
               "FIXTURE_ROOT": str(self.root), "FIXTURE_TRACE": str(self.trace),
               "FIXTURE_REAL_RM": REAL_RM, "FIXTURE_REAL_RMDIR": REAL_RMDIR,
               "USER": "fixture", "LOGNAME": "fixture", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
               "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(self.guard_dir),
               "RYO_NO_NOTIFY": "1", **extra}
        proc = subprocess.run([BASH, str(self.script), *args], input=answer, cwd=self.root, env=env,
                              capture_output=True, text=True, timeout=30)
        self.assertNotIn("TEST GUARD", proc.stderr)
        self.assertEqual((self.outside / "sentinel").read_text(), "outside-home sentinel")
        self.assertEqual(self.other_sudoers.read_text(), "unrelated fixture policy")
        return proc

    def assert_user_data_preserved(self, except_paths=()):
        for rel, text in self.unowned.items():
            if rel not in except_paths:
                self.assertEqual((self.home / rel).read_text(), text, rel)
        data = json.loads((self.home / ".freehand/config.json").read_text())
        self.assertEqual(data["connections"], self.connections)
        self.assertEqual(data["active_connection"], "external")
        self.assertEqual(data["mcp_servers"]["custom-server"], self.user_config["mcp_servers"]["custom-server"])
        self.assertEqual(data["mcp_servers"]["ryo-git"], self.user_config["mcp_servers"]["ryo-git"])
        self.assertEqual(data["mcp_servers"]["ryo-time"], self.user_config["mcp_servers"]["ryo-time"])
        self.assertEqual(data["other"], self.user_config["other"])
        self.assertEqual(data["model"], self.user_config["model"])

    def assert_clean_integration(self):
        data = json.loads((self.home / ".freehand/config.json").read_text())
        self.assertEqual(data["hooks"]["pre_bash"], [{"command": "other-guard --flag"}])
        self.assertEqual(data["hooks"]["post_bash"], [{"command": "other-audit"}])
        self.assertNotIn("ryo-system", data["mcp_servers"])
        self.assertNotIn("ryo-data", data["mcp_servers"])
        self.assertFalse((self.home / ".freehand/commands/ryo-handoff.md").exists())
        self.assertFalse((self.home / ".freehand/commands/ryo-tmp-command-fixture").exists())
        self.assertFalse((self.home / ".freehand/skills/ryo-table-check/SKILL.md").exists())
        self.assertFalse((self.home / ".freehand/skills/ryo-docs/SKILL.md").exists())
        self.assertFalse((self.home / ".freehand/skills/unslop/references/rtl.md").exists())
        self.assertFalse(any(row[0] == "ryo" for row in self.calls()), "uninstall must not depend on executing an installed CLI")
        agents = (self.home / ".freehand/AGENTS.md").read_text()
        self.assertNotIn("<!-- ryo:", agents)
        self.assertIn("Before user instructions", agents)
        self.assertIn("After user instructions", agents)
        for rc in (".bashrc", ".zshrc"):
            value = (self.home / rc).read_text()
            self.assertNotIn("# >>> ryo >>>", value)
            self.assertIn("# user before", value)
            self.assertIn("# user after", value)

    def test_dry_run_and_declined_removal_change_nothing(self):
        before = self.snapshot()
        for options in (("--dry-run", "--purge", "--remove-comfyui", "--remove-magnitude-models", "--remove-sudoers"),
                        ("--help",), ()):
            with self.subTest(options=options):
                proc = self.execute(*options, answer="n\n")
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertEqual(self.snapshot(), before)
                self.assertFalse(any(row[0] in {"rm", "rmdir", "sudo", "uv", "systemctl", "ryo"} for row in self.calls()))

    def test_default_preserves_settings_backups_logs_and_models(self):
        proc = self.execute("--yes")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        for rel in (".local/share/ryo", ".local/share/ryo.previous", ".local/share/ryo.recovery", ".local/bin/ryo"):
            self.assertFalse((self.home / rel).exists(), rel)
        for rel in (".config/ryo/presets.toml", ".local/state/ryo/audit.jsonl", ".local/state/ryo/backups/20260101-000000-000000/manifest.json",
                    ".local/share/ryo-basalt/models/fixture.basalt", ".cache/ryo/tmp/ryo-tmp-download-fixture/file"):
            self.assertTrue((self.home / rel).is_file(), rel)
        self.assert_clean_integration()
        self.assert_user_data_preserved()
        self.assertFalse(any(row[0] == "sudo" for row in self.calls()))

    def test_purge_removes_owned_artifacts_and_is_idempotent(self):
        first = self.execute("--purge", "--yes")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        owned = (".config/ryo", ".local/state/ryo", ".cache/ryo", ".local/share/ryo", ".local/share/ryo.previous",
                 ".local/share/ryo.recovery", ".local/share/ryo-basalt", ".local/share/.ryo-update.lock",
                 ".local/share/ryo-tmp-update-fixture", ".freehand/AGENTS.md.ryo-backup", ".local/bin/ryo", ".local/share/uv/tools/ryo")
        for rel in owned:
            self.assertFalse((self.home / rel).exists(), rel)
        self.assert_clean_integration()
        self.assert_user_data_preserved()
        after = self.snapshot()
        second = self.execute("--purge", "--yes")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(self.snapshot(), after)

    def test_edited_optional_command_is_preserved(self):
        self.put(".freehand/commands/ryo-handoff.md", "user edited command")
        proc = self.execute("--yes")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual((self.home / ".freehand/commands/ryo-handoff.md").read_text(), "user edited command")
        self.assert_user_data_preserved()

    def test_optional_scopes_remain_explicit_and_precise(self):
        proc = self.execute("--purge", "--remove-comfyui", "--remove-magnitude-models", "--yes")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse((self.home / ".local/share/comfyui").exists())
        self.assertFalse((self.home / ".magnitude/models").exists())
        self.assert_user_data_preserved(except_paths=(".local/share/comfyui/models/keep.safetensors", ".magnitude/models/keep.gguf"))
        self.assertFalse(any(row[0] == "sudo" for row in self.calls()))

    def test_optional_comfy_does_not_remove_magnitude(self):
        proc = self.execute("--remove-comfyui", "--yes")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse((self.home / ".local/share/comfyui").exists())
        self.assert_user_data_preserved(except_paths=(".local/share/comfyui/models/keep.safetensors",))

    def test_optional_magnitude_does_not_remove_comfy(self):
        proc = self.execute("--remove-magnitude-models", "--yes")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse((self.home / ".magnitude/models").exists())
        self.assert_user_data_preserved(except_paths=(".magnitude/models/keep.gguf",))

    def test_sudoers_scope_only_removes_verified_fixture(self):
        proc = self.execute("--remove-sudoers", "--yes")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse(self.sudoers.exists())
        self.assertEqual(self.other_sudoers.read_text(), "unrelated fixture policy")
        self.assertTrue(any(row == ["sudo", "rm", "-f", "--", "/etc/sudoers.d/90-ryo"] for row in self.calls()))

    def test_sudoers_modified_content_is_preserved(self):
        self.sudoers.write_text("different-fixture-user ALL=(ALL:ALL) NOPASSWD: ALL\n", encoding="utf-8")
        before = self.sudoers.read_bytes()
        proc = self.execute("--remove-sudoers", "--yes")
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.sudoers.read_bytes(), before)
        self.assertFalse(any(row[:2] == ["sudo", "rm"] for row in self.calls()))

    def test_held_update_lock_prevents_uninstall(self):
        import fcntl
        lock = self.home / ".local/share/.ryo-update.lock"
        before = self.snapshot()
        with lock.open("a+") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            proc = self.execute("--purge", "--yes")
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(any(row[0] in {"systemctl", "uv", "sudo"} for row in self.calls()))

    def test_final_owned_symlink_is_unlinked_without_following_it(self):
        app = self.home / ".local/share/ryo"
        app.rename(self.root / "app-original")
        target = self.outside / "app"
        target.mkdir()
        sentinel = target / "owned-by-another-application"
        sentinel.write_text("unrelated external content")
        app.symlink_to(target, target_is_directory=True)
        proc = self.execute("--purge", "--yes")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse(app.is_symlink())
        self.assertEqual(sentinel.read_text(), "unrelated external content")

    def test_parent_symlink_does_not_traverse_outside(self):
        share = self.home / ".local/share"
        share.rename(self.root / "share-original")
        (self.outside / "ryo").mkdir()
        sentinel = self.outside / "ryo/source.py"
        sentinel.write_text("unowned outside source")
        share.symlink_to(self.outside, target_is_directory=True)
        proc = self.execute("--purge", "--yes")
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(sentinel.read_text(), "unowned outside source")
        self.assertTrue(share.is_symlink())

    def test_shared_config_symlink_keeps_external_configuration_and_reports_error(self):
        cfg = self.home / ".freehand/config.json"
        target = self.outside / "config.json"
        cfg.rename(target)
        before = target.read_bytes()
        cfg.symlink_to(target)
        proc = self.execute("--purge", "--yes")
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(target.read_bytes(), before)
        self.assertTrue(cfg.is_symlink())

    def test_malformed_manifest_preserves_manifest_and_executable_for_retry(self):
        manifest = self.home / ".config/ryo/freehand-addons.json"
        manifest.write_text("malformed fixture", encoding="utf-8")
        original = manifest.read_bytes()
        proc = self.execute("--purge", "--yes")
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(manifest.read_bytes(), original)
        self.assertTrue((self.home / ".local/bin/ryo").is_file())
        self.assertFalse(any(row[0] == "uv" and "uninstall" in row for row in self.calls()))

    def test_manifest_paths_cannot_escape_managed_skill_tree(self):
        manifest = self.home / ".config/ryo/freehand-addons.json"
        data = json.loads(manifest.read_text())
        target = self.outside / "foreign-asset.md"
        target.write_text("unrelated foreign asset")
        data["owned"]["unslop/../../../../outside-home/foreign-asset.md"] = hashlib.sha256(target.read_bytes()).hexdigest()
        manifest.write_text(json.dumps(data), encoding="utf-8")
        proc = self.execute("--purge", "--yes")
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(target.read_text(), "unrelated foreign asset", proc.stdout + proc.stderr)

    def test_malformed_freehand_config_stops_before_package_removal(self):
        cfg = self.home / ".freehand/config.json"
        cfg.write_bytes(b"not-json synthetic shared config")
        before = cfg.read_bytes()
        proc = self.execute("--purge", "--yes")
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(cfg.read_bytes(), before)
        self.assertTrue((self.home / ".local/bin/ryo").is_file())
        self.assertFalse(any(row[0] == "uv" and "uninstall" in row for row in self.calls()))

    def test_systemctl_failure_preserves_unit_and_reports_error(self):
        unit = self.home / ".config/systemd/user/ryo-freehand.service"
        original = unit.read_bytes()
        proc = self.execute("--purge", "--yes", FAIL_SYSTEMCTL="1")
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(unit.read_bytes(), original)
        self.assertTrue(any(row[0] == "systemctl" and ("disable" in row or "stop" in row) for row in self.calls()))
        self.assertFalse(any(row[0] == "uv" and "uninstall" in row for row in self.calls()))

    def test_unknown_option_is_rejected_without_changes(self):
        before = self.snapshot()
        proc = self.execute("--purge-all-typo", "--yes")
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(any(row[0] in {"rm", "rmdir", "sudo", "uv", "systemctl", "ryo"} for row in self.calls()))

    def test_uv_failure_is_not_reported_as_success(self):
        proc = self.execute("--purge", "--yes", FAIL_UV="1")
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(any(row[0] == "uv" and "uninstall" in row for row in self.calls()))
        self.assert_user_data_preserved()

    def test_wrong_unit_signature_is_preserved(self):
        unit = self.home / ".config/systemd/user/magnitude.service"
        content = "[Unit]\nDescription=Unrelated custom service\n[Service]\nExecStart=/bin/true\n"
        unit.write_text(content)
        proc = self.execute("--purge", "--yes")
        self.assertEqual(unit.read_text(), content)
        self.assertFalse(any(row[0] == "systemctl" and "disable" in row and "magnitude.service" in row for row in self.calls()))
        self.assert_user_data_preserved()


if __name__ == "__main__":
    unittest.main()
