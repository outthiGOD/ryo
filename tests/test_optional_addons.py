"""Offline CLI, ownership and protocol coverage for the opt-in FreeHand extensions."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ryo import addons, cli, config, freehand, mcp


class OptionalAddons(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, HOME=home, FREEHAND_SESSION="", FREEHAND_HOME=""))
        self.out = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.command = config.freehand_dir() / "commands/ryo-handoff.md"

    def run_cli(self, *args):
        self.assertEqual(cli.main(["fh", "addons", *args]), 0, self.out.getvalue())

    def test_bulk_does_not_opt_in_but_preserves_named_choices(self):
        for action in ("sync", "install"):
            self.run_cli(action)
            self.assertFalse(addons.OPTIONAL.intersection(freehand.read_config()["mcp_servers"]))
            self.assertFalse(self.command.exists())
        self.run_cli("list", "ryo-time")
        self.assertIn("ryo-time: по выбору", self.out.getvalue())
        self.run_cli("install", "ryo-time")
        self.run_cli("install", "ryo-handoff")
        self.run_cli("install")
        self.assertEqual(freehand.read_config()["mcp_servers"]["ryo-time"], addons.servers()["ryo-time"])
        self.assertIn("$ARGUMENTS", self.command.read_text())
        self.assertIn("command/ryo-handoff", addons.read_state()["owned"])
        self.assertNotIn("ryo-data", freehand.read_config()["mcp_servers"])
        self.run_cli("remove", "ryo-time")
        self.run_cli("remove", "ryo-handoff")
        self.run_cli("install")
        self.assertNotIn("ryo-time", freehand.read_config()["mcp_servers"])
        self.assertFalse(self.command.exists())
        self.run_cli("install", "ryo-handoff")
        self.assertTrue(self.command.exists())

    def test_manual_removal_and_edits_survive_upgrades(self):
        self.run_cli("install", "ryo-data")
        self.run_cli("install", "ryo-time")
        self.run_cli("install", "ryo-handoff")
        self.command.unlink()
        settings = freehand.read_config()
        foreign = {"url": "https://example.invalid/custom"}
        settings["mcp_servers"]["ryo-data"] = foreign
        del settings["mcp_servers"]["ryo-time"]
        freehand.write_config(settings)
        with patch.object(addons, "__version__", "new"):
            addons.ensure_defaults()
            self.run_cli("install")
        self.run_cli("remove", "ryo-data")
        self.assertFalse(self.command.exists())
        self.assertNotIn("ryo-time", freehand.read_config()["mcp_servers"])
        self.assertEqual(freehand.read_config()["mcp_servers"]["ryo-data"], foreign)

    def test_command_edits_and_foreign_template_are_preserved(self):
        self.run_cli("install", "ryo-handoff")
        self.command.write_text("mine\n")
        self.run_cli("sync")
        self.run_cli("remove", "ryo-handoff")
        self.assertEqual(self.command.read_text(), "mine\n")
        self.command.unlink()
        outside = self.command.parents[2] / "other.md"
        outside.write_text("outside")
        self.command.symlink_to(outside)
        self.run_cli("install", "ryo-handoff")
        self.assertTrue(self.command.is_symlink())
        self.assertEqual(outside.read_text(), "outside")

    def test_check_does_not_probe_other_session_or_home(self):
        for env in ({"FREEHAND_HOME": str(self.command.parent)}, {"FREEHAND_SESSION": "an-active-session"}):
            with self.subTest(env=env), patch.dict(os.environ, env), patch.object(config, "run_cmd") as launch:
                self.assertEqual(cli.main(["fh", "addons", "check"]), 1)
                launch.assert_not_called()


class LocalTools(unittest.TestCase):
    def invoke(self, server, tool, args, *, error=False):
        reply = mcp.reply(server, {"id": 4, "method": "tools/call", "params": {"name": tool, "arguments": args}})
        self.assertIn("result", reply)
        self.assertEqual(reply["result"]["isError"], error)
        text = reply["result"]["content"][0]["text"]
        return text if error else json.loads(text)

    def test_csv_quotes_newline_bom_empty_duplicate_and_ragged(self):
        data = '\ufeffKey;Key;\r\n"private;name";"a\nb";\r\nprivate;ok\r\n'
        self.assertEqual(self.invoke("ryo-data", "csv_summary", {"text": data, "delimiter": ";"}),
                         {"columns": 3, "data_rows": 2, "rows_with_wrong_width": 1,
                          "empty_header_cells": 1, "repeated_header_names": 1, "empty_data_cells": 1})
        self.invoke("ryo-data", "csv_summary", {"text": 'a,b\n"unclosed'}, error=True)
        self.invoke("ryo-data", "csv_summary", {"text": "\n"}, error=True)

    def test_json_aggregates_only(self):
        data = '{"private":[null,true,42,1e555,"secret"]}'
        self.assertEqual(self.invoke("ryo-data", "json_summary", {"text": data}),
                         {"root_type": "object", "max_depth": 2, "node_counts": {
                             "object": 1, "array": 1, "null": 1, "boolean": 1, "number": 2, "string": 1}})
        for bad in ('{"x":1,"x":2}', 'NaN', 'Infinity', '[[oops]]', '[' * 2000 + ']' * 2000):
            self.invoke("ryo-data", "json_summary", {"text": bad}, error=True)

    def test_input_schema_applied(self):
        for name, args in [("json_summary", {}), ("json_summary", {"text": 42}), ("json_summary", {"text":"0" * 65537}),
                           ("csv_summary", {"text": "00", "delimiter": "23"}), ("json_summary", {"path": "anything"}),
                           ("json_summary", {"text": "{}", "url": "https://example.invalid"})]:
            reply = mcp.reply("ryo-data", {"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
            self.assertEqual(reply["error"]["code"], -32602)

    def test_dst_fold_and_offset_required(self):
        args = {"timestamp": "2025-11-02T06:30:00Z", "timezone_name": "America/New_York"}
        got = self.invoke("ryo-time", "convert_time", args)
        self.assertEqual((got["local"], got["fold"]), ("2025-11-02T01:30:00-05:00", 1))
        for timestamp in ("2025-11-02T01:30:00", "2025-02-31T12:00Z", "2025-12-01T00:00+09:75"):
            self.invoke("ryo-time", "convert_time", {**args, "timestamp": timestamp}, error=True)
        self.assertEqual(self.invoke("ryo-time", "now", {})["timezone"], "UTC")
        for zone in ("/anything", "../etc", "posix/UTC", "Not/A_Zone"):
            self.invoke("ryo-time", "now", {"timezone_name": zone}, error=True)

    def test_oversized_or_invalid_frame_does_not_break_next_request(self):
        cwd = Path(__file__).resolve().parents[1]
        probe = b'{"jsonrpc":"2.0","id":2,"method":"ping"}\n'
        proc = subprocess.run([sys.executable, "-m", "ryo.mcp", "ryo-data"], capture_output=True,
                              env={**os.environ, "PYTHONPATH": str(cwd / "src")}, timeout=8, check=True,
                              input=b"\xff\n" + b" " * (1024 * 1024 + 16) + b"\n" + probe)
        encoding_error, length_error, ping = map(json.loads, proc.stdout.splitlines())
        self.assertIn("error", encoding_error)
        self.assertIn("error", length_error)
        self.assertEqual(ping["result"], {})

    def test_stdio_initialize_list_call(self):
        cwd = Path(__file__).resolve().parents[1]
        for server, tool, args in [("ryo-data", "json_summary", {"text": "[]"}), ("ryo-time", "now", {})]:
            msgs = [{"id":1,"method":"initialize"}, {"method":"notifications/initialized"},
                    {"id":2,"method":"tools/list"},{"id":3,"method":"tools/call","params":{"name":tool,"arguments":args}}]
            proc = subprocess.run([sys.executable,"-m","ryo.mcp",server], text=True, capture_output=True,
                                  env={**os.environ, "PYTHONPATH": str(cwd / "src")}, timeout=8,
                                  input="".join(json.dumps({"jsonrpc": "2.0", **m}) + "\n" for m in msgs), check=True)
            hello, listing, result = map(json.loads, proc.stdout.splitlines())
            self.assertEqual(hello["result"]["serverInfo"]["name"], server)
            self.assertEqual({t["name"] for t in listing["result"]["tools"]}, addons.EXPECTED_TOOLS[server])
            self.assertFalse(result["result"]["isError"])
