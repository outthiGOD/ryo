"""Full-screen terminal interface. Import only for interactive, UTF-8 terminals."""
from __future__ import annotations

import codecs
import curses
import os
import re
import signal
import subprocess
import sys
import textwrap
import threading
import time
import unicodedata
from collections import deque
from contextlib import suppress
from dataclasses import replace
from queue import Empty, Queue

from . import __version__, config, engine, menu

ENTER = ("\n", "\r", curses.KEY_ENTER)
BACK = ("\x1b", curses.KEY_LEFT)
ERASE = ("\x08", "\x7f", curses.KEY_BACKSPACE)
UP = (curses.KEY_UP, "k", "л")
DOWN = (curses.KEY_DOWN, "j", "о")
DIGITS = "1234567890"
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def clean(value):
    return "".join(c if c.isprintable() else " " for c in str(value))


def cells(c):
    if unicodedata.combining(c):
        return 0
    return 2 if unicodedata.east_asian_width(c) in "WF" else 1


def width(text):
    return sum(map(cells, text))


def wrap(text, size):
    line = ""
    used = 0
    for char in clean(text):
        n = cells(char)
        if used + n > size:
            yield line
            line, used = "", 0
        line += char
        used += n
    yield line


def clip(text, size):
    text = clean(text)
    if size < 1:
        return ""
    return text if width(text) <= size else next(wrap(text, size - 1)) + "…"


def palette():
    bold = curses.A_BOLD
    styles = dict(accent=bold, selected=curses.A_REVERSE | bold, dim=curses.A_DIM,
                  good=bold, warning=bold, strong=bold)
    if "NO_COLOR" in os.environ:
        with suppress(curses.error):
            curses.use_default_colors()
        return styles
    if curses.has_colors():
        with suppress(curses.error):
            curses.use_default_colors()
            colors = [(80, -1), (16, 80), (246, -1), (78, -1), (215, -1)] if curses.COLORS >= 256 else [
                (6, -1), (0, 6), (7, -1), (2, -1), (3, -1)]
            for i, (name, (fg, bg)) in enumerate(zip(styles, colors), 1):
                curses.init_pair(i, fg, bg)
                styles[name] = curses.color_pair(i) | (bold if i in (1, 2) else 0)
    return styles


class Monitor:
    """Never wait for systemctl, model HTTP endpoints or nvidia-smi on the input thread."""
    def __init__(self):
        self.data = {}
        self.results = Queue()
        self.pending = False
        self.due = 0

    def poll(self, cfg):
        try:
            self.data = self.results.get_nowait()
            self.pending = False
            self.due = time.monotonic() + 4
        except Empty:
            pass
        if not self.pending and time.monotonic() >= self.due:
            self.pending = True
            threading.Thread(target=self.read, args=(cfg,), daemon=True).start()

    def read(self, cfg):
        from .cli import collect_status
        try:
            data = collect_status(cfg)
            data["resources"] = config.system_resources()
        except (ValueError, OSError, KeyError, TypeError):
            data = {"error": True}
        self.results.put(data)


class View:
    def __init__(self, screen):
        self.screen = screen
        self.styles = palette()
        self.page = 1
        self.regions = []

    def put(self, y, x, text, style="", limit=None):
        available = self.w - x
        if limit is not None:
            available = min(available, limit)
        if available > 0 and 0 <= y < self.h:
            with suppress(curses.error):  # A resize can arrive during a draw.
                self.screen.addstr(self.top + y, self.left + x, clip(text, available), self.styles.get(style, 0))

    def line(self, y):
        self.put(y, 0, "─" * self.w, "dim")

    def frame(self, title, right=""):
        self.screen.erase()
        self.regions.clear()
        height, cols = self.screen.getmaxyx()
        self.h, self.w = min(30, height), min(108, max(0, cols - 2))
        self.top, self.left = (height - self.h) // 2, (cols - self.w) // 2
        if self.h < 10 or self.w < 32:
            self.put(0, 0, "RYO  ·  Нужно окно 34×10")
            self.put(1, 0, "q  Выход")
            return False
        self.put(0, 0, " RYO ", "selected")
        x = 7
        if self.w >= 72:
            self.put(0, x, __version__ + "  /", "dim")
            x += len(__version__) + 5
        if self.w < 54:
            right = ""
        self.put(0, x, title, "strong", self.w - x - width(right) - 1)
        self.put(0, self.w - width(right), right, "accent")
        self.line(1)
        return True

    def footer(self, full, short):
        self.line(self.h - 2)
        self.put(self.h - 1, 0, full if width(full) <= self.w else short, "accent")

    def stats(self, x, data):
        size = self.w - x
        def row(y, text, style=""):
            self.put(y, x, text, style, size)

        row(3, "СИСТЕМА", "accent")
        if not data or data.get("error"):
            row(5, "Данные недоступны" if data else "Проверяю службы…", "dim")
            return
        gpu = data.get("gpu") or {}
        temp = gpu.get("temp_c")
        name = gpu.get("name", "GPU недоступен").removeprefix("NVIDIA GeForce ")
        row(5, name + (f"  ·  {temp} °C" if temp is not None else ""), "strong")
        ram = data["resources"]
        total, avail = ram.get("ram_total_gb"), ram.get("ram_avail_gb")
        for y, label, used, capacity, scale in (
            (7, "VRAM", gpu.get("vram_used_mib"), gpu.get("vram_total_mib"), 1024),
            (8, "RAM ", total - avail if None not in (total, avail) else None, total, 1),
        ):
            row(y, label, "dim")
            if used is None or not capacity:
                self.put(y, x + 6, "нет данных", "dim")
                continue
            value = f"{used / scale:.1f}/{capacity / scale:g} ГиБ"
            n = max(0, size - 7 - len(value))
            fill = max(0, min(n, round(n * used / capacity)))
            self.put(y, x + 6, "░" * n, "dim")
            self.put(y, x + 6, "█" * fill, "warning" if used / capacity > .89 else "accent")
            self.put(y, x + size - len(value), value)
        row(10, "─" * size, "dim")
        local = data["engine"] != "off"
        services = data["services"]
        labels = (data["engine"].title(), "FreeHand", "ComfyUI") if local else ("FreeHand", "ComfyUI")
        if not local:
            row(11, "Только FreeHand", "accent")
            if services.get("magnitude") or services.get("basalt"):
                row(14, "Локальная служба активна!", "warning")
        for y, label in enumerate(labels, 11 if local else 12):
            up = services.get(label.lower())
            row(y, "●" if up else "○", "good" if up else "dim")
            self.put(y, x + 2, label)
            self.put(y, self.w - 8, "работает" if up else "выключен", "good" if up else "dim")
        row(15, "МОДЕЛЬ", "accent")
        row(16, (data.get("loaded_model") or "Не загружена") if local else "Локальный движок отключён",
            "" if local and data.get("loaded_model") else "dim")
        if self.h >= 27:
            row(18, f"Пресет   {data['preset']}" if local else "Пресет локальной модели не применяется")
            row(19, f"Защита   {config.SECURITY_LEVELS[data['security_level']]}")

    def draw(self, nav, data, error):
        rows = nav.rows
        searching = nav.query is not None
        title = nav.stack[-1][0].title if nav.stack else "Главное меню"
        if not self.frame("Поиск по командам" if searching else title, time.strftime("%H:%M")):
            return
        wide = self.w >= 74 and self.h >= 23
        split = self.w * 56 // 100 if wide else self.w
        if wide:
            for y in range(3, self.h - 6):
                self.put(y, split, "│", "dim")
            self.stats(split + 3, data)
            split -= 2
        start = 3 if self.h >= 19 else 2
        first = start + (2 if self.h >= 19 else 1)
        bottom = self.h - (6 if self.h >= 15 else 4)
        step = 2 if bottom - first >= 2 * len(rows) - 1 and self.h >= 22 else 1
        self.page = max(1, (bottom - first + step - 1) // step)
        offset = min(max(nav.index - self.page // 2, 0), max(0, len(rows) - self.page))
        count = f"{nav.index+1} / {len(rows)}" if rows else "0"
        if searching:
            label = "/ " + nav.query[-(split - len(count) - 5):] + "▏"
        elif not wide and data.get("engine") and self.h >= 15:
            label = f"{data['engine'].title()}  ·  {data['preset']}"
        else:
            label = "ДЕЙСТВИЯ" if not nav.stack else "ВЫБОР"
        self.put(start, 0, label, "accent", split - len(count) - 1)
        self.put(start, split - len(count), count, "dim")
        if not rows:
            self.put(first, 0, "Ничего не найдено", "strong")
            self.put(first+1, 0, "Измени запрос или нажми Esc", "dim")
        for i in range(offset, min(len(rows), offset + self.page)):
            item = rows[i]
            y = first + step * (i - offset)
            active = i == nav.index
            style = "selected" if active else ""
            if active:
                self.put(y, 0, " " * split, style)
            prefix = "› " if active else "  "
            if not searching and i < len(DIGITS):
                prefix += DIGITS[i] + "  "
            self.put(y, 0, prefix, style or "dim")
            suffix = " › " if item.children else "   "
            badge = clip(item.badge, max(0, split - 10 - width(item.title)))
            self.put(y, len(prefix), item.title, style, split - len(prefix) - width(badge) - 4)
            self.put(y, split - width(badge) - 3, badge + suffix, style or "dim")
            self.regions.append((self.top + y, self.left, self.left + split, i))
        self.line(bottom)
        if rows:
            item = rows[nav.index]
            hint = clean(error or item.hint)
            lines = textwrap.wrap(hint, self.w, max_lines=2, placeholder="…") if self.h >= 15 else [hint]
            for i, part in enumerate(lines):
                self.put(bottom + 1 + i, 0, part, "warning" if error else "")
            if self.h >= 15:
                detail = "$ " + item.command if item.args else f"↳  В разделе: {len(item.children)}"
                self.put(bottom + 3, 0, detail, "dim")
        if searching:
            self.footer("Ввод  искать    ↑↓  выбор    Enter  открыть    Esc  закрыть поиск", "↑↓ выбор  Enter открыть  Esc назад")
        else:
            self.footer("↑↓  выбор   Enter  открыть   /  поиск   1–0  перейти   Esc  назад   q  выход",
                        "↑↓  Enter  / поиск  Esc  q выход")

    def key(self):
        self.screen.refresh()
        try:
            return self.screen.get_wch()
        except curses.error:
            return None

    def ask(self, item, confirm=False):
        value = ""
        self.screen.clearok(True)
        while True:
            fits = False
            if self.frame("Подтверждение" if confirm else item.title):
                if confirm:
                    message = textwrap.wrap(item.confirm, self.w) + [""] + list(wrap("$ " + item.command, self.w))
                    fits = len(message) <= self.h - 5
                    for y, line in enumerate(message[:self.h-5], 3):
                        self.put(y, 0, line, "warning" if y == 3 else "strong")
                    if not fits:
                        self.footer("Увеличь окно или нажми Esc", "Esc  отменить")
                    else:
                        self.footer("y / д  подтвердить     Enter / Esc  отменить", "y / д  да     Enter / Esc  нет")
                else:
                    self.put(3, 0, item.prompt, "accent")
                    self.put(5, 0, "› " + value[-(self.w - 3):] + "▏", "strong")
                    self.put(7, 0, "Значение не должно начинаться с дефиса" if value.lstrip().startswith("-") else item.hint, "dim")
                    self.footer("Enter  продолжить    Ctrl+U  очистить    Esc  отменить", "Enter  далее    Esc  отменить")
            key = self.key()
            if key == "\x1b":
                return None
            if self.w < 32 or self.h < 10:
                if key == "q":
                    return None
                continue
            if confirm:
                if fits and key in ("y", "Y", "д", "Д"):
                    return True
                if key in ENTER + ("n", "н", "q"):
                    return None
            elif key in ENTER:
                value = value.strip()
                if value and not value.startswith("-"):
                    return value
            elif key in ERASE:
                value = value[:-1]
            elif key == "\x15":
                value = ""
            elif isinstance(key, str) and key.isprintable() and len(value) < 1024:
                value += key


def interactive(view, item):
    """Let existing TTY pickers and removal confirmations use the real terminal."""
    from . import cli
    curses.def_prog_mode()
    curses.endwin()
    try:
        print(f"\n  RYO  /  {item.title}\n")
        with suppress(SystemExit):
            cli.main(list(item.args))
        input("\nEnter  Вернуться в меню ")
    except (KeyboardInterrupt, EOFError):
        pass
    finally:
        curses.reset_prog_mode()
        view.screen.clearok(True)


def run_command(view, item):
    """Stream plain CLI output in the alternate screen without interpreting escape sequences."""
    process = subprocess.Popen([sys.executable, "-P", "-u", "-m", "ryo.cli", *item.args],
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, start_new_session=True,
                               env=dict(os.environ, NO_COLOR="1", PYTHONIOENCODING="utf-8"))
    view.screen.clearok(True)
    stream = process.stdout
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    lines = deque(maxlen=1500)
    tail = ""
    following = True
    offset = 0
    size = 0
    wrapped = []
    stopping = False
    show_start = item.args[0] in ("apis", "doctor", "status", "fh", "models", "backup")
    try:
        os.set_blocking(stream.fileno(), False)
        while True:
            try:
                raw = stream.read(65536)
                code = process.poll()
                done = code is not None and not raw
                if raw:
                    chunks = (tail + decoder.decode(raw).replace("\r", "\n")).split("\n")
                    tail = chunks.pop()[-4096:]
                    lines.extend(line[:4096] for line in chunks if line)
                state = "Готово" if code == 0 else "Прервано" if code == 130 else f"Код {code}"
                if not done:
                    state = "Остановка…" if stopping else "Работает…"
                if done and show_start:
                    following = show_start = False
                    offset = 0
                if view.frame(item.title, state):
                    view.put(2, 0, "$ " + item.command, "dim")
                    if size != view.w or raw:
                        size = view.w
                        wrapped = [row for line in [*lines, tail] if line
                                   for row in wrap(ANSI.sub("", line), size)]
                    page = view.h - 6
                    end = max(0, len(wrapped) - page)
                    offset = end if following else min(offset, end)
                    if end:
                        view.put(3, 0, f"{offset + 1}–{min(offset + page, len(wrapped))} из {len(wrapped)}", "dim")
                    for i, line in enumerate(wrapped[offset:offset+page], 4):
                        view.put(i, 0, line)
                    if done:
                        view.footer(f"{state}    ↑↓  прокрутка    Enter / Esc  назад", "↑↓  Enter / Esc  назад")
                    elif item.args[0] == "logs":
                        view.footer("↑↓  прокрутка    End  к последним событиям    Esc  назад", "↑↓  End  Esc  назад")
                    else:
                        view.footer(f"{state}    ↑↓  прокрутка    Ctrl+C  прервать", "↑↓  Ctrl+C  прервать")
                key = view.key()
                if done and key in ENTER + BACK + ("q", "й"):
                    break
                if key in UP + (curses.KEY_PPAGE, curses.KEY_HOME):
                    following = False
                    offset = 0 if key == curses.KEY_HOME else max(0, offset - (view.h-6 if key == curses.KEY_PPAGE else 1))
                if key in DOWN + (curses.KEY_NPAGE, curses.KEY_END):
                    offset += view.h-6 if key == curses.KEY_NPAGE else 1
                    following = key == curses.KEY_END or offset >= max(0, len(wrapped) - view.h + 6)
                if not done and key in BACK and item.args[0] == "logs":
                    break
            except KeyboardInterrupt:
                if process.poll() is not None:
                    break
                stopping = True
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGINT)
    finally:
        stream.close()
        if process.poll() is None:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGINT)
        process.wait()


def activate(view, item):
    if item.prompt:
        item = menu.with_argument(item, view.ask(item))
        if item is None:
            return
    if item.confirm and not view.ask(item, confirm=True):
        return
    if item.terminal or item.args in menu.TTY_PICKERS:
        interactive(view, item)
    else:
        run_command(view, item)


def navigate(nav, key, view):
    """Return False to quit, an Item to execute, or None to keep navigating."""
    count = len(nav.rows)
    if key == curses.KEY_MOUSE:
        with suppress(curses.error):
            _, x, y, _, event = curses.getmouse()
            if event & curses.BUTTON4_PRESSED:
                key = curses.KEY_UP
            elif event & getattr(curses, "BUTTON5_PRESSED", 0):
                key = curses.KEY_DOWN
            elif event & (curses.BUTTON1_CLICKED | curses.BUTTON1_DOUBLE_CLICKED):
                for row, left, right, i in view.regions:
                    if y == row and left <= x < right:
                        nav.index = i
                        return nav.enter() if event & curses.BUTTON1_DOUBLE_CLICKED else None
    if key in BACK:
        return None if nav.back() else False
    if nav.query is not None:
        if key in ERASE or key == "\x15":
            nav.query = "" if key == "\x15" else nav.query[:-1]
            nav.index = 0
        elif isinstance(key, str) and key.isprintable():
            nav.query = (nav.query + key)[:100]
            nav.index = 0
            return None
    elif key in ("q", "й"):
        return False
    elif key in ("/", "\x06"):
        nav.saved, nav.index, nav.query = nav.index, 0, ""
    elif isinstance(key, str) and key in DIGITS and DIGITS.index(key) < count:
        nav.index = DIGITS.index(key)
    if count:
        if key in UP + DOWN:
            nav.index = (nav.index + (1 if key in DOWN else -1)) % count
        elif key in (curses.KEY_HOME, curses.KEY_END):
            nav.index = 0 if key == curses.KEY_HOME else count - 1
        elif key in (curses.KEY_NPAGE, curses.KEY_PPAGE):
            nav.index = min(count - 1, max(0, nav.index + view.page * (1 if key == curses.KEY_NPAGE else -1)))
        elif key in ENTER or (key == curses.KEY_RIGHT and nav.rows[nav.index].children):
            return nav.enter()
    return None


def run(screen, args):
    with suppress(curses.error):
        curses.curs_set(0)
    curses.set_escdelay(30)
    curses.mousemask(curses.BUTTON1_CLICKED | curses.BUTTON1_DOUBLE_CLICKED |
                     curses.BUTTON4_PRESSED | getattr(curses, "BUTTON5_PRESSED", 0))
    screen.timeout(160)
    view = View(screen)
    cfg, error = config.load_config_safe()
    nav = menu.Navigation(menu.actions(cfg, tab="--tab" in args))
    monitor = Monitor()
    redraw = True
    stamp = None
    while True:
        previous = monitor.data
        monitor.poll(cfg)
        minute = int(time.time() // 60)
        if redraw or previous is not monitor.data or stamp != minute:
            view.draw(nav, monitor.data, error)
            stamp = minute
        key = view.key()
        redraw = key is not None
        if not redraw:
            continue
        if view.w < 32 or view.h < 10:
            if key in ("q", "й", "\x1b"):
                return 0
            continue
        item = navigate(nav, key, view)
        if item is False:
            return 0
        if item:
            local_operation = (item.args[0] in ("web", "start") or
                               item.args[0] == "preset" and item.args[1] not in ("list", "edit"))
            if (not item.confirm and engine.current() != "off" and local_operation
                    and monitor.data.get("services", {}).get("comfyui")):
                item = replace(item, confirm="Остановить ComfyUI и продолжить?")
            activate(view, item)
            screen.clearok(True)
            cfg, error = config.load_config_safe()
            nav.refresh(menu.actions(cfg, tab="--tab" in args))
            monitor = Monitor()
