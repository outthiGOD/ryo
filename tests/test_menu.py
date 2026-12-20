"""Keyboard, safety and rendering checks for ryo menu. No running services required."""
import curses
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from ryo import cli, config, engine, menu, tui


class MenuTests(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, HOME=home, NO_COLOR="1"))
        self.cfg = {"general": {}, "presets": {"agent": {"context": "128k"}, "fast": {"context": "64k"}}}
        self.nav = menu.Navigation(menu.actions(self.cfg))
        self.view = Mock(page=5)

    def press(self, *keys):
        for key in keys:
            result = tui.navigate(self.nav, key, self.view)
        return result

    def test_select_and_back(self):
        self.assertIsNone(self.press("6"))
        self.press(curses.KEY_RIGHT, "\r")
        self.assertEqual(self.nav.rows[1].badge, "выбран")
        self.press("\x1b", curses.KEY_LEFT)
        self.assertEqual(self.nav.index, 5)
        self.assertFalse(self.press("\x1b"))

    def test_wrap_and_scroll(self):
        self.press(curses.KEY_UP)
        self.assertEqual(self.nav.index, len(self.nav.rows)-1)
        self.press("j", curses.KEY_NPAGE)
        self.assertEqual(self.nav.index, 5)
        self.press(curses.KEY_PPAGE, "k", curses.KEY_HOME)
        self.assertEqual(self.nav.index, 0)
        self.assertEqual(self.press("\n").args, ("web",))

    def test_search_across_submenus_and_restore(self):
        self.press("3", "\n", "j", "/", *"СРАВНИТЬ")
        self.assertEqual(self.press("\r").args, ("engine", "benchmark"))
        self.press("\x15", *"security high")
        self.assertEqual(self.press("\r").args, ("fh", "security", "high"))
        self.press("\x1b")
        self.assertEqual(self.nav.index, 1)
        self.assertEqual(self.nav.stack[-1][0].title, "Модели")

    def test_empty_query_results_and_shortcuts_in_text(self):
        self.assertIsNone(self.press("/", *"qwen42jk", "\n"))
        self.assertEqual(self.nav.query, "qwen42jk")
        self.assertFalse(self.nav.rows)
        self.press(curses.KEY_BACKSPACE, "\x15", *"basalt")
        self.assertTrue(self.nav.rows)
        self.press("\x1b")
        self.assertFalse(self.press("q"))

    def test_refresh_after_switch(self):
        self.press("4", "\n", "2")
        engine.select("basalt")
        self.nav.refresh(menu.actions(self.cfg))
        self.assertEqual(self.nav.rows[self.nav.index].badge, "выбран")
        self.assertFalse(menu.search(self.nav.items, "models rm"))
        self.assertFalse(menu.search(self.nav.items, "set vram"))
        self.assertTrue(menu.search(self.nav.items, "engine pull basalt"))

    def test_no_download_on_enter_or_dismiss(self):
        item = self.press("/", *"pull basalt", "\n")
        self.assertTrue(item.confirm)
        self.view.ask.return_value = None
        with patch.object(tui, "run_command") as launch:
            tui.activate(self.view, item)
            launch.assert_not_called()

    def test_prompt_is_single_argument(self):
        item = self.press("/", *"apis", "\n")
        self.view.ask.return_value = "hello $HOME *"
        with patch.object(tui, "run_command") as launch:
            tui.activate(self.view, item)
            self.assertEqual(launch.call_args.args[1].args, ("apis", "hello $HOME *"))

    def test_confirmation_only_explicit_yes(self):
        screen = Mock()
        screen.getmaxyx.return_value = (24, 80)
        view = tui.View(screen)
        item = self.press("8", "\r")
        for key in ["\r", "\x1b", "n", "н"]:
            screen.get_wch.return_value = key
            self.assertIsNone(view.ask(item, confirm=True))
        screen.get_wch.return_value = "д"
        self.assertTrue(view.ask(item, confirm=True))
        screen.getmaxyx.return_value = (7, 18)
        screen.get_wch.side_effect = ["y", "\x1b"]
        self.assertIsNone(view.ask(item, confirm=True))

    def test_search_draw_and_empty_results(self):
        screen = Mock()
        screen.getmaxyx.return_value = (24, 80)
        view = tui.View(screen)
        self.press("/", *"pull basalt")
        view.draw(self.nav, {}, None)
        self.assertEqual(len(view.regions), 1)
        self.press(*"bad-query")
        view.draw(self.nav, {}, None)
        self.assertFalse(view.regions)

    def test_status_and_changing_window_size(self):
        screen = Mock()
        view = tui.View(screen)
        data = {"gpu": {"name": "RTX 5070", "vram_used_mib": 6144, "vram_total_mib": 12288},
                "resources": {"ram_total_gb": 32, "ram_avail_gb": 8},
                "services": {"freehand": True}, "engine": "magnitude", "preset": "agent",
                "security_level": "medium", "loaded_model": "模型\x1b[0m\n" * 24}
        for h, w in [(30, 120), (24, 80), (20, 70), (15, 44), (10, 34), (6, 25)]:
            screen.getmaxyx.return_value = (h, w)
            screen.reset_mock()
            view.draw(self.nav, data, None)
            for call in screen.addstr.call_args_list:
                y, x, text, _ = call.args
                self.assertTrue(0 <= y < h and 0 <= x < w)
                self.assertLessEqual(x + tui.width(text), w)
                self.assertTrue(text.isprintable())
            if w == 80:
                self.assertIn("6.0/12 ГиБ", [c.args[2] for c in screen.addstr.call_args_list])
                self.assertEqual(len(view.regions), 10)

    def test_plain_bypasses_tui(self):
        with patch.object(cli, "_cmd_menu_guarded", return_value=0) as classic, patch("curses.wrapper") as wrapper:
            config.config_dir().mkdir(parents=True)
            config.presets_file().write_text("[general]\n")
            self.assertEqual(cli.main(["menu", "--plain"]), 0)
            classic.assert_called_once()
            wrapper.assert_not_called()
