# `ryo` — Local AI Workstation Orchestrator for Ryoku Linux

Полноценный модульный проект для управления локальным AI-стеком на **Ryoku Linux (Arch + Wayland / Hyprland / niri)** и **RTX 5070 12 GB + Ryzen 5 7600X + 32 GB DDR5**.

Объединяет в один короткий CLI, фоновые `systemd --user` сервисы, Waybar-виджет и лаунчер:
- **Magnitude** (`127.0.0.1:10100`) — стриминг MoE-моделей по **VRAM + DDR5 + NVMe**, жёсткий резерв **2 GB VRAM**, автовыгрузка через 20 мин простоя.
- **Qwen4-35B-A3B-Uncensored (`AD-IQ3_S`, 31.1 GB, v6)** — 3B активных параметров, Vision + Thinking, **128K контекст**, целиком в 10 GB VRAM + 25 GB DDR5 без SSD.
- **Microsoft FreeHand Web** (`127.0.0.1:8123`) — единственный интерфейс для обычного чата и системного агента с **Auto-Compaction**, **`sudo NOPASSWD`**, жёстким нативным хуком **`pre_bash` (`ryo-guard`)**, аудитом команд (`ryo-audit`) и уведомлениями (`notify-send`).
- **ComfyUI + ComfyUI-Manager** (`127.0.0.1:8188`) — изолированное `uv`-окружение (Python 3.12 + PyTorch CUDA 12.8 под Blackwell `sm_120`) с **автоматическим арбитражем 12 GB VRAM**.

---

## Архитектура

```text
ryo (CLI / menu / Waybar / Hyprland keybinds)
 ├── systemd --user: magnitude.service       (127.0.0.1:10100 · автозапуск · 2G VRAM reserve)
 ├── systemd --user: ryo-freehand.service    (127.0.0.1:8123  · автозапуск · SIGINT graceful wrapper)
 │     ├── pre_bash  ──► ryo-guard           (блокировка критичных команд + notify-send + audit)
 │     └── post_bash ──► ryo-audit           (журнал ~/.local/state/ryo/audit.jsonl)
 └── systemd --user: ryo-comfyui.service     (127.0.0.1:8188  · по команде `ryo comfy`, выгружает LLM)
```

---

## Структура проекта

```text
ryo-setup/
├── pyproject.toml         # пакет `ryo` v1.0.0 (zero runtime dependencies, Python 3.11+ stdlib)
├── Makefile               # make test / lint / install / uninstall
├── install.sh             # единый установщик под Ryoku / Arch Linux
├── uninstall.sh           # безопасное удаление с подтверждениями
├── src/ryo/
│   ├── cli.py             # CLI, интерактивное меню (`fzf`/`wofi`), `--waybar`, `--json`
│   ├── config.py          # пресеты TOML, state, парсер контекста
│   ├── magnitude.py       # клиент Magnitude API/CLI + телеметрия nvidia-smi
│   ├── freehand.py        # locked-синхронизация config.json, connections, Qwen4 effort, AGENTS.md
│   ├── guard.py           # нативный pre_bash фильтр безопасности (30+ правил + рекурсия bash -c)
│   ├── audit.py           # post_bash аудит и просмотр истории (`ryo audit`)
│   ├── bench.py           # локальный бенчмарк TTFT + tok/s (`ryo bench`)
│   ├── notify.py          # Wayland/libnotify уведомления (`notify-send`)
│   ├── systemd.py         # управление systemd --user и проверка портов
│   └── wrapper.py         # systemd-обёртка FreeHand Web (токен 0600 + SIGTERM → SIGINT)
├── config/
│   ├── presets.toml       # пресеты agent / deep / chat / fast под Qwen4
│   └── prompts/           # системные профили agent.md и chat.md
├── systemd/               # юниты magnitude, ryo-freehand, ryo-comfyui
├── completions/           # автодополнение для Bash, Zsh и Fish
├── desktop/               # .desktop ярлыки + сниппеты для Hyprland и Waybar
└── tests/                 # юнит-тесты (unittest / pytest)
```

---

## Установка на Ryoku Linux

```bash
cd ryo-setup
chmod +x install.sh uninstall.sh
./install.sh
```

Опциональные флаги:
- `./install.sh --skip-model` — установить стек без скачивания 31 GB модели (скачаешь позже через `ryo pull`).
- `./install.sh --skip-comfy` — пропустить установку ComfyUI.
- `./install.sh --skip-sudoers` — не создавать `/etc/sudoers.d/90-ryo`.

Проверка тестов и синтаксиса локально:
```bash
make lint && make test
```

---

## Команды `ryo`

| Команда | Назначение |
| :--- | :--- |
| `ryo` | Открыть **FreeHand Web** (поднимет модель, остановит ComfyUI если был запущен) |
| `ryo menu [--dmenu]` | Быстрое меню управления (`fzf` в терминале или `wofi`/`fuzzel`/`rofi` по хоткею) |
| `ryo start [id]` / `ryo model` | Загрузить или переключить модель (выбор через `fzf`) |
| `ryo stop` | Выгрузить LLM из видеопамяти (сервисы остаются в фоне) |
| `ryo pull <hf-repo[:quant]>` | Скачать GGUF-модель с Hugging Face в Magnitude |
| `ryo preset [имя\|list\|edit]` | Список пресетов, переключение (`agent`, `deep`, `chat`, `fast`) или редактирование |
| `ryo set <param> <val>` | Быстро сменить `vram` (`2G`), `ctx` (`128k`), `temp`, `effort` (`off/low/high/xhigh`), `idle` |
| `ryo comfy [stop]` | **Авто-арбитраж VRAM:** выгрузить LLM → поднять ComfyUI (`127.0.0.1:8188`) |
| `ryo off` | Выгрузить всё (LLM + ComfyUI) — 100% свободная RTX 5070 под игры |
| `ryo status [--json\|--waybar]` | Состояние RTX 5070 (VRAM, °C, W), сервисов и моделей; JSON-вывод для **Waybar** |
| `ryo bench [id]` | Замерить TTFT (первый токен) и decode-скорость (**tok/s**) на RTX 5070 |
| `ryo audit [--blocked] [-n N]` | История всех команд агента и срабатываний `ryo-guard` |
| `ryo guard [test "<cmd>"\|edit]` | Проверить команду фильтром без запуска или добавить свои regex-правила |
| `ryo logs [magnitude\|freehand\|comfy\|audit]` | Потоковый просмотр логов |
| `ryo restart [all\|mag\|fh]` | Перезапуск фоновых сервисов с корректным закрытием сессий |
| `ryo update` | Обновить Magnitude, FreeHand и ComfyUI (+ ComfyUI-Manager) |
| `ryo doctor [--json]` | Полная диагностика драйвера, сервисов, `sudo NOPASSWD`, `guard` и ComfyUI |

---

## Интеграция с Ryoku Linux (Hyprland / Waybar)

- **Ярлыки лаунчера:** `ryo FreeHand` и `ryo ComfyUI` ставятся автоматически в `~/.local/share/applications/`.
- **Хоткеи Hyprland:** готовый блок в `desktop/hyprland-example.conf` (`SUPER+A` → FreeHand, `SUPER+SHIFT+A` → `ryo menu --dmenu`, `SUPER+CTRL+C` → ComfyUI, `SUPER+CTRL+X` → освободить GPU).
- **Виджет Waybar:** готовый модуль в `desktop/waybar-example.jsonc` — показывает текущую модель / ComfyUI и занятую VRAM в реальном времени (ЛКМ: FreeHand, СКМ: меню, ПКМ: `ryo off`).
- **Автодополнение по Tab:** устанавливается автоматически для Bash, Zsh и Fish.
