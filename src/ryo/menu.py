"""Navigation and actions for the terminal menu. Commands use the same argv as the CLI."""
from __future__ import annotations

import shlex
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

    @property
    def command(self):
        return shlex.join(("ryo", *self.args)) if self.args else ""


def group(title, hint, *items, badge=""):
    return Item(title, hint, children=items, badge=badge)


def actions(cfg, *, tab=False):
    """Build a stable list for this visit. Telemetry updates must never move the cursor."""
    current = engine.current()
    stq = current == "basalt"
    level = config.security_level()
    preset = config.load_state().get("active_preset") or cfg["general"].get("default_preset", "agent")
    presets = []
    for name, spec in cfg["presets"].items():
        if not isinstance(spec, dict):
            continue
        ctx = "32k" if stq else spec.get("context", "—")
        presets.append(Item(name, f"{spec.get('description', name)} · {ctx} · {spec.get('reasoning_effort', '—')}",
                            ("preset", name), badge="выбран" if name == preset else str(ctx)))
    models = [
        Item("Установленные модели", "Файлы, состояние загрузки и размер на диске.", ("models", "list")),
        Item("Загрузить в память", "Запустить локальную модель. ComfyUI остановится.", ("start",)),
        Item("Выгрузить из памяти", "FreeHand останется открыт. Файлы сохранятся.", ("stop",)),
        Item("Проверить файлы", "Проверка установленного формата модели.", ("models", "verify")),
    ]
    if stq:
        models.append(Item("Подключить файл .basalt", "Укажи путь к локальному пакету Qwen4.",
                           ("engine", "configure", "basalt"), prompt="Путь к файлу .basalt"))
    else:
        refs = {p["hf_repo"] for p in cfg["presets"].values()
                if isinstance(p, dict) and isinstance(p.get("hf_repo"), str) and p["hf_repo"]}
        models.extend(Item("Скачать " + ref.split("/")[-1], ref, ("pull", ref),
                           confirm="Скачать модель пресета с Hugging Face?") for ref in sorted(refs))
        models.extend([
            Item("Информация о модели", "Выбери модель Magnitude для просмотра.", ("models", "info")),
            Item("Искать GGUF", "Поиск моделей на Hugging Face.", ("models", "search"), prompt="Название модели"),
            Item("Скачать GGUF", "Загрузка с Hugging Face. Проверь свободное место.", ("pull",),
                 prompt="owner/repo[:QUANT]", confirm="Скачать модель на диск?"),
            Item("Удалить модель", "Сначала выбери модель. Перед удалением потребуется подтверждение.",
                 ("models", "rm")),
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
    if not stq:
        settings.extend([
            Item("Контекст", "Размер окна модели Magnitude.", ("set", "ctx"), prompt="64k, 128k или auto"),
            Item("Резерв VRAM", "Свободная память для рабочего стола.", ("set", "vram"), prompt="Например, 2G"),
            Item("Автовыгрузка", "Выгрузить модель после простоя.", ("set", "idle"), prompt="Минуты"),
        ])
    settings.extend([
        Item("Создать копию настроек", "Сохранить текущие конфигурации ryo и сервисов.", ("backup", "create")),
        Item("Резервные копии", "Список сохранённых конфигураций.", ("backup", "list")),
    ])
    flags = ("--tab",) if tab else ()
    return (
        Item("Открыть FreeHand", "Открыть чат в браузере и загрузить локальную модель. ComfyUI остановится.",
             ("web", *flags)),
        Item("Открыть без модели", "Для ChatGPT или работы без локальной модели. ComfyUI останется в памяти.",
             ("fh", "open", *flags)),
        group("Модели", "Запуск, выгрузка и проверка локальных моделей.", *models),
        group("Движки", "Переключение между Magnitude и Basalt. Установка и подбор пакета.",
              *(Item(f"Включить {name.title()}", "Сменить локальный профиль для новых чатов.",
                     ("engine", "use", name), badge="выбран" if name == current else "",
                     confirm="Другой движок и ComfyUI будут остановлены. Продолжить?")
                for name in ("magnitude", "basalt")),
              Item("Установить и запустить Magnitude", "Движок, GGUF активного пресета и настройка FreeHand.",
                   ("engine", "setup", "magnitude"),
                   confirm="Установить Magnitude и скачать модель пресета (обычно ~31 ГБ)? Другой движок и ComfyUI будут остановлены."),
              Item("Установить и запустить Basalt", "Движок, зависимости, подбор STQ по GPU и настройка FreeHand.",
                   ("engine", "setup", "basalt"),
                   confirm="Установить Basalt и скачать STQ при необходимости (23–31 ГиБ)? Другой движок и ComfyUI будут остановлены."),
              Item("Подобрать пакет Basalt", "Посмотреть GPU, объём VRAM и рекомендуемую модель.", ("engine", "recommend")),
              Item("Только движок Basalt", "Скачать движок и зависимости без весов модели.", ("engine", "install", "basalt"),
                   confirm="Установить Basalt и пользовательскую службу?"),
              Item("Скачать модель Basalt", "Автоподбор Qwen4 STQ. Для RTX 5070 потребуется 25,62 ГиБ.",
                   ("engine", "pull", "basalt"), confirm="Скачать пакет Qwen4 и настроить Basalt?"),
              Item("Подключить Qwen4 с диска", "Использовать существующий файл без скачивания.",
                   ("engine", "configure", "basalt"), prompt="Путь к файлу .basalt"),
              badge=current.title()),
        group("Пресеты", "Контекст, стиль ответа и рассуждение. Применение может остановить ComfyUI.",
              *(presets or [Item("Нет пресетов", "Проверить presets.toml.", ("doctor", "--deep"))]), badge=str(preset)),
        group("FreeHand и защита", "Подключения, правила команд, навыки и MCP.",
              security,
              Item("Подключение для чата", "Выбери сохранённый профиль для новых бесед.", ("fh", "use")),
              Item("Навыки и плагины", "Показать установленные навыки и MCP-серверы.", ("fh", "addons", "list")),
              Item("Проверить дополнения", "Проверка навыков и инструментов MCP через FreeHand, включая Context7.",
                   ("fh", "addons", "check", "--online"),
                   confirm="Проверить локальные дополнения и запросить список инструментов Context7 через интернет?"),
              Item("Синхронизация дополнений", "Обновить набор, сохранив отключения.", ("fh", "addons", "sync")),
              Item("Поиск Public APIs", "Локальный каталог API. Ищи по английскому названию.", ("apis",), prompt="Например, weather"),
              Item("Перезапустить FreeHand", "Перезапустить веб-сервис.", ("fh", "restart")),
              Item("Остановить FreeHand", "Модель останется в памяти.", ("fh", "stop")),
              badge=config.SECURITY_LEVELS[level]),
        group("ComfyUI", "Создание изображений. Для запуска будет освобождена видеопамять.",
              Item("Открыть ComfyUI", "Открыть интерфейс в браузере.", ("comfy",),
                   confirm="Выгрузить локальную модель и запустить ComfyUI?"),
              Item("Остановить ComfyUI", "Завершить работу сервиса изображений.", ("comfy", "stop"),
                   confirm="Остановить ComfyUI и прервать генерацию?")),
        Item("Освободить GPU", "Выгрузить модель и остановить ComfyUI. FreeHand останется открыт.", ("off",),
             confirm="Остановить генерацию и освободить GPU?"),
        group("Настройки", "Параметры модели и резервные копии.", *settings),
        group("Система и тесты", "Статус, диагностика, бенчмарки, журналы и обновления.",
              Item("Состояние системы", "Проверить сервисы, модель и GPU.", ("status",)),
              Item("Полная диагностика", "Проверить зависимости, модели и настройки.", ("doctor", "--deep")),
              Item("Тест скорости", "Время отклика, токены в секунду, память и мощность GPU.", ("bench",)),
              Item("Сравнить движки", "Один запрос на двух движках. Нужны обе модели.", ("engine", "benchmark"),
                   confirm="Временно переключать службы для замеров?"),
              Item("Блокировки защиты", "Команды, отклонённые ryo-guard.", ("audit", "--blocked")),
              group("Журналы", "Последние события служб в реальном времени.",
                    *(Item("Журнал " + name, "Следить за событиями сервиса.", ("logs", name.lower()))
                      for name in ("Magnitude", "Basalt", "FreeHand", "ComfyUI"))),
              Item("Обновить ryo", "Проверить main. После обновления открой меню заново.", ("update", "self"),
                   confirm="Установить последнюю версию ryo из main?"),
              Item("Обновить сервисы", "Magnitude, FreeHand и ComfyUI.", ("update",),
                   confirm="Обновить компоненты и перезапустить FreeHand?")),
    )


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
