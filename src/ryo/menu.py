"""Navigation and actions for the terminal menu. Commands use the same argv as the CLI."""
from __future__ import annotations

import shlex
import subprocess
import sys
from dataclasses import dataclass, replace

from . import config, engine


@dataclass(frozen=True)
class Item:
    title: str
    hint: str
    args: tuple[str, ...] = ()
    children: tuple[Item, ...] = ()
    badge: str = ""
    prompt: str = ""
    confirm: str = ""
    suffix: tuple[str, ...] = ()
    terminal: bool = False

    @property
    def command(self):
        return shlex.join(("ryo", *self.args)) if self.args else ""


def group(title, hint, *items, badge=""):
    return Item(title, hint, children=items, badge=badge)


def actions(cfg, *, tab=False):
    """Build a stable list for this visit. Telemetry updates must never move the cursor."""
    current = engine.current()
    stq = current == "basalt"
    local = current != "off"
    engine_name = current.title() if local else "Только FreeHand"
    level = config.security_level()
    preset = config.load_state().get("active_preset") or cfg["general"].get("default_preset", "agent")
    presets = []
    for name, spec in cfg["presets"].items():
        if not isinstance(spec, dict):
            continue
        ctx = "32k" if stq else spec.get("context", "—")
        presets.append(Item(name, f"{spec.get('description', name)} · {ctx} · {spec.get('reasoning_effort', '—')}",
                            ("preset", name), badge="выбран" if name == preset else str(ctx),
                            confirm="Применить пресет и загрузить локальную модель? ComfyUI может остановиться."))
    models = [
        Item("Установленные модели", "Файлы, состояние загрузки и размер на диске.", ("models", "list")),
        Item("Загрузить в память", "Запустить локальную модель. ComfyUI остановится.", ("start",),
             terminal=True, confirm="Запустить локальную модель? ComfyUI может остановиться."),
        Item("Выгрузить из памяти", "FreeHand останется открыт. Файлы сохранятся.", ("stop",),
             confirm="Остановить локальную генерацию и выгрузить модель?"),
        Item("Проверить файлы", "Проверка установленного формата модели.", ("models", "verify")),
    ]
    if not local:
        models = [Item("Локальные модели отключены", "Выбери Magnitude или Basalt в разделе Движки для работы с моделями.", ("engine", "status"))]
    elif stq:
        models.append(Item("Подключить файл .basalt", "Укажи путь к локальному пакету Qwen4.",
                           ("engine", "configure", "basalt"), prompt="Путь к файлу .basalt", confirm="Подключить указанный пакет Basalt?"))
    else:
        refs = {p["hf_repo"] for p in cfg["presets"].values()
                if isinstance(p, dict) and isinstance(p.get("hf_repo"), str) and p["hf_repo"]}
        models.extend(Item("Скачать " + ref.split("/")[-1], ref, ("pull", ref),
                           confirm="Скачать модель пресета с Hugging Face?") for ref in sorted(refs))
        models.extend([
            Item("Информация о модели", "Выбери модель Magnitude для просмотра.", ("models", "info"), terminal=True),
            Item("Искать GGUF", "Поиск моделей на Hugging Face.", ("models", "search"), prompt="Название модели"),
            Item("Скачать GGUF", "Загрузка с Hugging Face. Проверь свободное место.", ("pull",),
                 prompt="owner/repo[:QUANT]", confirm="Скачать модель на диск?"),
            Item("Удалить модель", "Сначала выбери модель. Перед удалением потребуется подтверждение.",
                 ("models", "rm"), terminal=True),
        ])
    security = group("Уровень защиты", "Правила для команд агента FreeHand. Действуют сразу.",
                     *(Item(config.SECURITY_LEVELS[key].capitalize(), hint, ("fh", "security", key),
                            badge="выбран" if key == level else key,
                            confirm="Изменить защиту для всех сессий FreeHand?" if key != level else "")
                       for key, hint in (
                           ("high", "Только простые диагностические команды. Правки через shell блокируются."),
                           ("medium", "Стандартные блокировки. Для ряда команд потребуется подтверждение."),
                           ("low", "Разрешает выключение ПК и запуск скачанных файлов. Меньше блокировок."))),
                     badge=config.SECURITY_LEVELS[level])
    settings = [
        Item("Температура", "От 0 до 2. Чем выше, тем разнообразнее ответы.", ("set", "temp"), prompt="Например, 0.4"),
        group("Глубина рассуждения", "Уровень размышления Qwen4 для новых чатов.",
              *(Item(label, "Применить к локальному профилю FreeHand.", ("set", "effort", key), badge=key)
                for key, label in (("off", "Без размышления"), ("low", "Низкая"), ("high", "Высокая"),
                                   ("xhigh", "Максимальная")))),
    ]
    if not local:
        settings = []
    elif not stq:
        settings.extend([
            Item("Контекст", "Размер окна модели Magnitude.", ("set", "ctx"), prompt="64k, 128k или auto"),
            Item("Резерв VRAM", "Свободная память для рабочего стола.", ("set", "vram"), prompt="Например, 2G"),
            Item("Автовыгрузка", "Выгрузить модель после простоя.", ("set", "idle"), prompt="Минуты"),
        ])
    settings.extend([
        Item("Создать копию настроек", "Сохранить текущие конфигурации ryo и сервисов.", ("backup", "create")),
        Item("Резервные копии", "Список сохранённых конфигураций.", ("backup", "list")),
        Item("Восстановить резервную копию", "Останови затронутые службы заранее. Будут заменены их файлы настроек.",
             ("backup", "restore"), prompt="ID из списка резервных копий", suffix=("--yes",),
             confirm="Восстановить выбранную копию? Текущие настройки будут заменены; после этого перезапусти затронутые службы."),
    ])
    flags = ("--tab",) if tab else ()
    chat = Item("Открыть FreeHand", ("Открыть чат и загрузить локальную модель. ComfyUI остановится." if local else
                "Открыть FreeHand без локальной модели. ComfyUI не затрагивается."), ("web", *flags),
                confirm="Открыть FreeHand с локальной моделью? При необходимости ComfyUI будет остановлен." if local else "")
    other_chat = (Item("Открыть без модели", "Открыть FreeHand без автозагрузки локальной модели.", ("fh", "open", *flags))
                  if local else Item("Запустить FreeHand без браузера", "Поднять только веб-службу FreeHand.",
                                     ("fh", "start", "--no-open")))
    preset_items = [Item("Список пресетов", "Просмотр сохранённых пресетов без их применения.", ("preset", "list")),
                    Item("Редактировать пресеты", "Открыть файл пресетов в локальном редакторе.",
                         ("preset", "edit"), terminal=True)]
    if local:
        preset_items.extend(Item(f"{name} без загрузки", f"Сохранить настройки пресета {name} без загрузки модели.",
                                 ("preset", name, "--no-load"), confirm="Применить настройки пресета без загрузки модели? Magnitude может остановить ComfyUI.")
                                 for name, spec in cfg["presets"].items() if isinstance(spec, dict))
        shortcut_modes = [(mode, name) for mode, name in (("eco", "fast"), ("balanced", "chat"),
                            ("coding", "agent"), ("deep", "deep")) if name in cfg["presets"]]
        if shortcut_modes:
            preset_items.append(group("Быстрые режимы", "Профили мощности и работы.",
                                      *(Item(mode, f"Применить {name}.", ("mode", mode),
                                             confirm="Применить режим? ComfyUI может остановиться.")
                                        for mode, name in shortcut_modes)))
    optional_addons = (
        ("ryo-table-check", "Навык: проверка CSV/TSV"),
        ("ryo-config-merge", "Навык: объединение конфигураций"),
        ("ryo-release-notes", "Навык: заметки к релизу"),
        ("ryo-data", "MCP: анализ CSV/JSON"),
        ("ryo-time", "MCP: время и часовые пояса"),
        ("ryo-handoff", "Команда: передача контекста работы"),
    )
    add_on_items = (
        Item("Навыки и плагины", "Показать навыки, MCP-серверы, команды и совпадения.", ("fh", "addons", "list")),
        Item("Проверить дополнения локально", "Проверить локальные дополнения и конфликты без Context7.", ("fh", "addons", "check")),
        Item("Проверить дополнения (онлайн)", "Проверка конфликтов, навыков и инструментов MCP, включая Context7.",
             ("fh", "addons", "check", "--online"),
             confirm="Проверить локальные дополнения и запросить список инструментов Context7 через интернет?"),
        Item("Синхронизация дополнений", "Обновить набор, сохранив выключенные дополнения.", ("fh", "addons", "sync"),
             confirm="Синхронизировать дополнения FreeHand?"),
        Item("Включить дополнение", "Указать имя из списка управляемых дополнений.", ("fh", "addons", "install"),
             prompt="Имя дополнения", confirm="Включить указанное дополнение для новых сессий?"),
        Item("Отключить дополнение", "Указать имя из списка управляемых дополнений.", ("fh", "addons", "remove"),
             prompt="Имя дополнения", confirm="Отключить указанное дополнение для новых сессий?"),
        group("Дополнительные расширения", "Новые расширения подключаются отдельно и работают без локального движка.",
              *(group(label, name,
                       Item("Включить " + name, label, ("fh", "addons", "install", name),
                            confirm=f"Включить {name} для новых сессий?"),
                       Item("Отключить " + name, label, ("fh", "addons", "remove", name),
                            confirm=f"Отключить {name} для новых сессий?"))
                for name, label in optional_addons)),
        Item("Включить базовый набор", "Включить базовые дополнения. Дополнительные включаются по имени.",
             ("fh", "addons", "install"), confirm="Включить базовый набор FreeHand?"),
        Item("Отключить весь набор", "Отключить только управляемые ryo дополнения.", ("fh", "addons", "remove"),
             confirm="Отключить весь управляемый набор дополнений FreeHand?"),
    )
    tests = [Item("Состояние системы", "Проверить сервисы, модель и GPU.", ("status",)),
             Item("Панель состояния", "Снимок GPU, VRAM, RAM и служб.", ("dashboard", "--once")),
             Item("Диагностика", "Базовая проверка зависимостей и служб.", ("doctor",)),
             Item("Полная диагностика", "Дополнительная проверка моделей и настроек.", ("doctor", "--deep"))]
    if local:
        tests.extend([Item("Тест скорости", "Время отклика, токены в секунду, память и мощность GPU.", ("bench",),
                           confirm="Запустить тест скорости выбранного движка?"),
                      Item("Сравнить движки", "Один запрос на двух движках. Нужны обе модели.", ("engine", "benchmark"),
                           confirm="Временно переключать службы для замеров?")])
    if current == "magnitude":
        tests.extend([Item("Тест скорости выбранной модели", "Измерить скорость модели по ID.", ("bench",),
                           prompt="ID модели Magnitude", confirm="Запустить тест указанной модели?"),
                      Item("Сравнить с выбранной моделью Magnitude", "Сравнить два движка, указав модель GGUF.",
                           ("engine", "benchmark"), prompt="ID модели Magnitude",
                           confirm="Временно переключать службы для замеров?")])
    restart_items = [Item("Перезапустить FreeHand", "Перезапуск веб-службы.", ("restart", "freehand"),
                          confirm="Перезапустить FreeHand и прервать текущую сессию?")]
    if local:
        restart_items.extend([Item("Перезапустить " + engine_name, "Перезапуск выбранного локального движка.",
                                   ("restart", current), confirm="Прервать локальную генерацию и перезапустить движок?"),
                              Item("Перезапустить все выбранные службы", "Перезапуск FreeHand и выбранного движка.",
                                   ("restart", "all"), confirm="Перезапустить FreeHand и выбранный локальный движок?")])
    return (
        chat,
        other_chat,
        group("Модели", "Запуск, выгрузка и проверка локальных моделей.", *models),
        group("Движки", "Переключение между Magnitude, Basalt и режимом без локального движка.",
              *(Item(f"Включить {name.title()}", "Сменить локальный профиль для новых чатов.",
                     ("engine", "use", name), badge="выбран" if name == current else "",
                     confirm="Другой движок и ComfyUI будут остановлены. Продолжить?")
                for name in ("magnitude", "basalt")),
              Item("Только FreeHand (без локального движка)", "Остановить локальные движки и сохранить выбор. ComfyUI не затрагивается.",
                   ("engine", "use", "off"), badge="выбран" if not local else "",
                   confirm="Остановить локальные движки и включить постоянный режим только FreeHand?"),
              Item("Список движков", "Установленные движки и текущий выбор.", ("engine", "list")),
              Item("Статус движков", "Состояние движков и конфигурации модели.", ("engine", "status")),
              Item("Только движок Magnitude", "Установить движок без скачивания весов.", ("engine", "install", "magnitude"),
                   confirm="Установить Magnitude и пользовательскую службу без весов?"),
              Item("Установить и запустить Magnitude", "Движок, GGUF активного пресета и настройка FreeHand.",
                   ("engine", "setup", "magnitude"),
                   confirm="Установить Magnitude и скачать модель пресета (обычно ~31 ГБ)? Другой движок и ComfyUI будут остановлены."),
              Item("Установить и запустить Basalt", "Движок, зависимости, подбор STQ по GPU и настройка FreeHand.",
                   ("engine", "setup", "basalt"),
                   confirm="Установить Basalt и скачать STQ при необходимости (23–31 ГиБ)? Другой движок и ComfyUI будут остановлены."),
              Item("Подобрать пакет Basalt", "Посмотреть GPU, объём VRAM и рекомендуемую модель.", ("engine", "recommend")),
              Item("Только движок Basalt", "Скачать движок и зависимости без весов модели.", ("engine", "install", "basalt"),
                   confirm="Установить Basalt и пользовательскую службу?"),
              Item("Скачать модель Basalt", "Автоподбор Qwen4 STQ или выбор класса VRAM; загрузка большого пакета.",
                   ("engine", "pull", "basalt"), prompt="auto (авто) или 6 / 8 / 12 / 16 / 24",
                   confirm="Скачать пакет Qwen4 и настроить Basalt?"),
              Item("Подключить Qwen4 с диска", "Использовать существующий файл без скачивания.",
                   ("engine", "configure", "basalt"), prompt="Путь к файлу .basalt", confirm="Подключить указанный пакет Basalt?"),
              badge=engine_name),
        group("Пресеты", "Контекст, стиль ответа и рассуждение. Применение может остановить ComfyUI.",
              *(presets if local else []), *preset_items, badge=str(preset) if local else "без локальной модели"),
        group("FreeHand и защита", "Подключения, правила команд, навыки и MCP.",
              security,
              Item("Подключение для чата", "Выбери сохранённый профиль для новых бесед.", ("fh", "use"), terminal=True),
              Item("Статус FreeHand", "Просмотр сохранённых подключений и службы.", ("fh", "status")),
              *( (Item("Запустить FreeHand без браузера", "Поднять веб-службу независимо от модели.", ("fh", "start", "--no-open")),) if local else () ),
              group("Дополнения FreeHand", "Управляемые навыки, MCP-серверы и команды.", *add_on_items),
              group("Каталог Public APIs", "Локальный каталог общедоступных API.",
                    Item("Поиск Public APIs", "Ищи по английскому названию.", ("apis",), prompt="Например, weather"),
                    Item("Категории Public APIs", "Показать категории локального каталога.", ("apis", "--categories")),
                    Item("Поиск API только HTTPS", "Ищи по английскому названию.", ("apis", "--https"), prompt="Поисковый запрос"),
                    Item("Поиск публичных API без авторизации", "Ищи только сервисы, для которых авторизация не предусмотрена.",
                         ("apis", "--no-auth"), prompt="Поисковый запрос")),
              Item("Перезапустить FreeHand", "Перезапустить веб-сервис.", ("fh", "restart"),
                   confirm="Перезапустить FreeHand и прервать текущую сессию?"),
              Item("Остановить FreeHand", "Локальная модель, если есть, останется в памяти.", ("fh", "stop"),
                   confirm="Остановить FreeHand?"),
              badge=config.SECURITY_LEVELS[level]),
        group("ComfyUI", "Создание изображений. Для запуска будет освобождена видеопамять.",
              Item("Открыть ComfyUI", "Открыть интерфейс в браузере.", ("comfy",),
                   confirm="Выгрузить локальную модель и запустить ComfyUI?" if local else "Запустить ComfyUI?"),
              Item("Запустить ComfyUI без браузера", "Поднять только веб-службу изображений.", ("comfy", "--no-open"),
                   confirm="Выгрузить локальную модель и запустить ComfyUI?" if local else "Запустить ComfyUI?"),
              Item("Остановить ComfyUI", "Завершить работу сервиса изображений.", ("comfy", "stop"),
                   confirm="Остановить ComfyUI и прервать генерацию?")),
        Item("Освободить GPU", "Временно выгрузить модель и остановить ComfyUI, не меняя выбранный режим. FreeHand останется открыт.", ("off",),
             confirm="Остановить генерацию и освободить GPU?"),
        group("Настройки", "Параметры модели и резервные копии.", *settings),
        group("Система и тесты", "Статус, диагностика, бенчмарки, журналы и обновления.",
              *tests,
              group("Перезапуск служб", "Прервать работу и перезапустить выбранную службу.", *restart_items),
              Item("История команд защиты", "Последние события защиты, включая разрешённые.", ("audit",)),
              Item("История команд по лимиту", "Укажи число строк локальной истории.", ("audit", "-n"), prompt="Число строк"),
              Item("Проверить команду защитой", "Диагностика без выполнения команды. Не вводи ключи и пароли.",
                   ("guard", "test"), prompt="Текст команды (не будет выполнена)"),
              Item("Блокировки защиты", "Команды, отклонённые ryo-guard.", ("audit", "--blocked")),
              group("Журналы", "Последние события служб в реальном времени.",
                    *(Item("Журнал " + name, "Следить за событиями сервиса.", ("logs", name.lower()))
                      for name in ("Magnitude", "Basalt", "FreeHand", "ComfyUI", "Audit"))),
              Item("Обновить ryo", "Проверить main. После обновления открой меню заново.", ("update", "self"),
                   confirm="Установить последнюю версию ryo из main?"),
              *( (Item("Вернуть предыдущую версию ryo", "Откатить пакет ryo (не модели).", ("update", "rollback"),
                        confirm="Откатить пакет ryo на предыдущую версию?"),) if current == "magnitude" else () ),
              Item("Обновить сервисы", "Обновление компонентов стека.", ("update",),
                   confirm="Обновить компоненты и перезапустить FreeHand?")),
    )


def with_argument(item, value):
    """Resolve one explicit user argument, without splitting or accepting option injection."""
    value = str(value).strip() if value is not None else ""
    if not value or value.startswith("-") or not value.isprintable():
        return None
    return replace(item, args=(*item.args, value, *item.suffix), suffix=())


TTY_PICKERS = {("fh", "use"), ("models", "rm"), ("models", "info"), ("start",)}


def classic(cfg, args):
    """Plain and GUI launchers use exactly the same tree as the full-screen menu."""
    from . import cli

    tty = sys.stdin.isatty()
    dmenu = "--dmenu" in args or not tty
    nav = Navigation(actions(cfg, tab="--tab" in args))
    while True:
        rows = nav.rows
        labels = []
        for row in rows:
            label = f"Движок: {row.badge} → {row.title}" if row.title == "Движки" else row.title
            if row.badge and row.title != "Движки":
                label += f"  [{row.badge}]"
            labels.append(label)
        choice = cli.pick_item(labels, nav.stack[-1][0].title if nav.stack else "ryo control", dmenu=dmenu)
        if choice not in labels:
            return 0
        nav.index = labels.index(choice)
        item = nav.enter()
        if item is not None:
            break

    if item.prompt:
        if tty:
            try:
                value = input(item.prompt + " (Enter — отмена): ")
            except (EOFError, KeyboardInterrupt):
                return 0
        else:
            cancel = "Отмена"
            value = cli.pick_item([cancel], item.prompt + " — введи значение", dmenu=True)
            if value == cancel:
                return 0
        item = with_argument(item, value)
        if item is None:
            return 0
    if item.confirm and not cli._confirm(item.confirm + "  (" + item.command + ")", dmenu=dmenu):
        return 0

    command = list(item.args)
    picker = tuple(command) in TTY_PICKERS
    if dmenu and picker:
        command.append("--dmenu")
    if tty:
        try:
            return cli.main(command)
        except SystemExit as exc:
            return int(exc.code or 0)

    if (item.terminal and not picker) or command[0] == "logs":
        raise cli.NoInteractiveUIError("Для этой операции нужен терминал. Запусти ryo menu --plain.")
    # The hotkey launcher has no terminal to display command output. Keep the
    # usual CLI argv (no shell); present finite output in a local result picker.
    result = subprocess.run([sys.executable, "-P", "-u", "-m", "ryo.cli", *command],
                            stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace")
    lines = ["".join(c if c.isprintable() else " " for c in row).strip()
             for row in (result.stdout + "\n" + result.stderr).splitlines()]
    lines = [line[:512] for line in lines if line][:200]
    cli.pick_item([f"Код завершения: {result.returncode}", *lines], item.title + " — результат", dmenu=True)
    return result.returncode


def search(items, query):
    """Search nested actions by path, visible name and command, in menu order."""
    words = query.casefold().split()

    def walk(rows, path):
        for row in rows:
            if row.children:
                yield from walk(row.children, [*path, row.title])
            else:
                haystack = " ".join([*path, row.title, row.command, row.badge]).casefold()
                if all(w in haystack for w in words):
                    yield replace(row, badge=path[-1] if path else row.badge)

    return tuple(walk(items, []))


class Navigation:
    def __init__(self, items):
        self.items = items
        self.stack = []
        self.index = 0
        self.query = None
        self.saved = 0

    @property
    def rows(self):
        if self.query is not None:
            return search(self.items, self.query)
        return self.stack[-1][0].children if self.stack else self.items

    def back(self):
        if self.query is not None:
            self.query = None
            self.index = self.saved
        elif self.stack:
            _, self.index = self.stack.pop()
        else:
            return False
        return True

    def enter(self):
        if self.rows:
            item = self.rows[self.index]
            if not item.children:
                return item
            self.stack.append((item, self.index))
            self.index = 0
        return None

    def refresh(self, items):
        """Rebuild badges and restore the path, including a search in a submenu."""
        path = self.stack
        index = self.saved if self.query is not None else self.index
        query = self.query
        pos = self.index
        self.items, self.stack, self.index, self.query = items, [], 0, None
        for parent, _ in path:
            match = next((i for i, row in enumerate(self.rows) if row.title == parent.title and row.children), None)
            if match is None:
                break
            self.index = match
            self.enter()
        self.index = min(index, len(self.rows) - 1)
        if query is not None:
            self.saved, self.query = self.index, query
            self.index = min(pos, max(0, len(self.rows) - 1))
