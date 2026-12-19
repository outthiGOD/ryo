# `ryo` — Local AI Workstation Orchestrator for Ryoku Linux

Модульный оркестратор локального AI-стека на **Ryoku Linux (Arch + Wayland / Hyprland / niri)** и **RTX 5070 12 GB + Ryzen 5 7600X + 32 GB DDR5** (Python 3.11+ stdlib, без внешних зависимостей).

Объединяет в один короткий CLI, `systemd --user` сервисы, Waybar-виджет и лаунчер:
- **Magnitude** (`127.0.0.1:10100`, настраивается в `presets.toml`) — стриминг MoE-моделей по **VRAM + DDR5 + NVMe**, резерв **2 GB VRAM**, автовыгрузка через 20 мин простоя.
- **Qwen4-35B-A3B-Uncensored (`AD-IQ3_S`, ~31.1 GB, v6)** — 3B активных параметров, Vision + Thinking, нативное окно модели **1M токенов** (по умолчанию пресеты задают **128K / 64K** с учётом 12 GB VRAM + 32 GB RAM; фактическое распределение памяти смотри через `magnitude memory show` и `ryo doctor`).
- **Microsoft FreeHand Web** (`127.0.0.1:8123`) — единый интерфейс для чата и системного агента с **Auto-Compaction**, точечной политикой **`sudo`**, токен-фильтром **`pre_bash` (`ryo-guard`)**, журналом аудита **`ryo-audit` (`0600`)** и уведомлениями (`notify-send`).
- **ComfyUI + ComfyUI-Manager** (`127.0.0.1:8188`) — изолированное `uv`-окружение (Python 3.12 + PyTorch CUDA 12.8 под Blackwell `sm_120`) с **автоматическим арбитражем 12 GB VRAM**.

---

## Модель угроз и границы безопасности

### Уровень защиты FreeHand

```bash
ryo fh security          # показать текущий уровень
ryo fh security low      # низкий
ryo fh security medium   # средний, по умолчанию
ryo fh security high     # высокий
ryo guard test "git status"  # проверить решение фильтра без выполнения команды
```

- **Низкий** допускает выключение системы и последовательное скачивание и запуск файла. Сохраняет блокировки опасных операций с дисками, системными файлами, защищёнными каталогами и журналами, а также прямой передачи сетевого вывода в интерпретатор.
- **Средний** сохраняет штатные правила фильтра, включая запрет выключения системы и проверку цепочек скачивания и запуска.
- **Высокий** допускает только одиночные диагностические команды `pwd`, `ls`, `whoami`, `id`, `uname`, `uptime`, `free`, `df`, `lsblk`, `ps` с простыми аргументами без кавычек, перенаправлений и подстановок. Редактирование кода через shell будет заблокировано.

Настройка общая для всех сессий пользователя. Установленный хук `pre_bash` читает `~/.config/ryo/security-level` перед каждой проверкой. При повреждении файла включается высокий уровень. Дополнительные правила `guard-extra.txt` действуют всегда. Уровень виден в `ryo status` и поле `security_level` в JSON.

Уровень регулирует только команды, которые FreeHand передаёт в `ryo-guard`. Он не меняет права sudo и не ограничивает другие инструменты агента. Процесс с правами пользователя может изменить файл настроек.


`ryo` использует **трёхуровневую защиту**, но честно обозначает её границы:
1. **Ограничение привилегий (`sudoers`):** по умолчанию `install.sh` создаёт `/etc/sudoers.d/90-ryo` с точечным списком административных утилит (`pacman`, `systemctl`, `journalctl`, `loginctl`, `dmesg`, `ip`, `nmcli`, `ufw`, `sysctl`, `modprobe`, `nvidia-smi`, `nvidia-settings`) — **без `NOPASSWD: ALL`** (опция `--full-sudo` доступна только явным флагом на свой риск).
2. **Очистка секретов окружения:** `sync_preset` включает `shell_environment_policy: {"ignore_default_excludes": false}` в FreeHand, убирая переменные `*KEY*`, `*SECRET*`, `*TOKEN*` из shell-процессов агента.
3. **Токен-анализатор `pre_bash` (`ryo-guard`):** разбирает цепочки, пайпы, редиректы (`>` / `>>`), обёртки (`sudo`, `env`, абсолютные пути `/usr/sbin/mkfs.*`), нормализует пути (`..`, `cd`, `mv -t`), блокирует запись в любые устройства `/dev/*` (кроме белого списка псевдоустройств), критичные файлы `/etc/*`, удаление защищённых деревьев, `curl|python` / `bash <(...)`, `base64 -d | sh`, `poweroff`/`history -c` и чрезмерную вложенность shell (fail-closed при глубине > 3).

> **Важно:** `pre_bash` — это страховка от случайных разрушительных действий и типовых обходов, а **не** песочница ядра. Для работы с недоверенным кодом используй контейнер или VM (см. `docs/container.md` в репозитории FreeHand).

---

## Архитектура

```text
ryo (CLI / menu / Waybar / Hyprland keybinds)
 ├── systemd --user: magnitude.service       (127.0.0.1:10100 · автозапуск · 2G VRAM reserve)
 ├── systemd --user: ryo-freehand.service    (127.0.0.1:8123  · автозапуск · SIGINT graceful wrapper)
 │     ├── pre_bash  ──► ryo-guard           (токен-фильтр + notify-send + audit 0600)
 │     └── post_bash ──► ryo-audit           (журнал ~/.local/state/ryo/audit.jsonl, 0600)
 └── systemd --user: ryo-comfyui.service     (127.0.0.1:8188  · по команде `ryo comfy`, выгружает LLM)
```

---

## Установка на Ryoku Linux

```bash
git clone https://github.com/outthiGOD/ryo.git
cd ryo
./install.sh
```

Опциональные флаги:
- `./install.sh --skip-model` — установить стек без скачивания 31.1 GB модели (скачаешь позже через `ryo pull`).
- `./install.sh --skip-comfy` — пропустить установку ComfyUI.
- `./install.sh --skip-sudoers` — не создавать `/etc/sudoers.d/90-ryo`.
- `./install.sh --full-sudo` — выдать `NOPASSWD: ALL` вместо точечного allowlist.

Удаление (вычищает хуки из `~/.freehand/config.json`, чтобы FreeHand остался полностью рабочим):
```bash
./uninstall.sh
```

Локальная проверка и тесты:
```bash
make lint && make test
```

---

## Команды `ryo`

| Команда | Назначение |
| :--- | :--- |
| `ryo` | Открыть **FreeHand Web** + загрузить модель (остановит ComfyUI если был запущен) |
| `ryo --no-model` | Открыть **FreeHand Web без автозагрузки модели** (ComfyUI не трогается) |
| `ryo freehand open\|start` | Запустить FreeHand **отдельно от модели** (без загрузки весов, без остановки ComfyUI) |
| `ryo freehand stop` | Закрыть **только FreeHand** (модель остаётся в VRAM) |
| `ryo freehand restart\|status` | Перезапуск / статус FreeHand (+ список подключений) |
| `ryo freehand use [local\|chatgpt\|имя]` | Какое подключение дефолтное для **новых** бесед (ChatGPT-подписка и локальная Qwen4 сосуществуют) |
| `ryo menu [--dmenu]` | Многоуровневое меню: FreeHand, модели (загрузка/скачивание/удаление), пресеты, ComfyUI, диагностика, обновления |
| `ryo models [list\|rm\|pull\|info\|load]` | Управление моделями: список с размерами на диске, **удаление** (`ryo models rm [id] [--yes]`), скачивание, инфо |
| `ryo start [id]` / `ryo model` | Загрузить модель с контекстом пресета (выбор через `fzf`) |
| `ryo stop` | Выгрузить **только модель** из видеопамяти (FreeHand продолжает работать) |
| `ryo pull <hf-repo[:quant]>` | Скачать GGUF-модель с Hugging Face в Magnitude (**с прогресс-баром и ожиданием завершения**) |
| `ryo preset [имя\|list\|edit]` | Список пресетов (с эффективным порогом compaction), переключение или редактирование |
| `ryo set <param> <val>` | Быстро сменить `vram` (`2G`), `ctx` (`64k`/`128k`/`256k`/`auto`), `temp` (`0.0..2.0`), `effort` (`off`/`low`/`high`/`xhigh`), `idle` |
| `ryo comfy [stop]` | **Авто-арбитраж VRAM:** выгрузить LLM → поднять ComfyUI (`127.0.0.1:8188`) |
| `ryo off` / `ryo game` | Выгрузить всё (LLM + ComfyUI) — 100% свободная RTX 5070 под игры |
| `ryo status [--json\|--waybar]` | Состояние GPU (устойчиво к `[N/A]`), сервисов и моделей; JSON-вывод для **Waybar** |
| `ryo bench [id]` | Замер TTFT и decode-скорости (**tok/s**) на RTX 5070 |
| `ryo audit [--blocked] [-n N]` | История команд агента и срабатываний `ryo-guard` |
| `ryo guard [test "<cmd>"\|edit]` | Проверить команду фильтром без запуска или добавить/провалидировать regex-правила |
| `ryo logs [magnitude\|freehand\|comfy\|audit]` | Потоковый просмотр логов |
| `ryo restart [all\|mag\|fh]` | Перезапуск фоновых сервисов с корректным закрытием сессий |
| `ryo update` | Обновить Magnitude, FreeHand и ComfyUI (+ ComfyUI-Manager) |
| `ryo doctor [--json]` | Полная диагностика (работает даже при отсутствии/поломке `presets.toml`) |

> **Примечание (ChatGPT):** вход по аккаунту ChatGPT (`freehand login`) хранится отдельным подключением и **не перетирается** ryo: `ryo preset`/`ryo start` обновляют только локальный профиль «ryo · Magnitude», а дефолтным остаётся выбранное тобой подключение (`ryo freehand use local|chatgpt`).
>
> **Примечание:** смена пресета или параметров FreeHand (`temp`/`effort`/`ctx`) применяется к **новым** беседам в FreeHand Web; открытые беседы сохраняют свой снимок настроек. Личные инструкции пользователя в `~/.freehand/AGENTS.md`, сторонние хуки (`post_turn`, `on_session_start`), `compaction.model_overrides` и бэкап `config.json.bak` сохраняются автоматически.

---

## Интеграция с Ryoku Linux (Hyprland / Waybar)

- **Ярлыки лаунчера:** `ryo FreeHand` и `ryo ComfyUI` ставятся в `~/.local/share/applications/`.
- **Хоткеи Hyprland:** `desktop/hyprland-example.conf`.
- **Виджет Waybar:** `desktop/waybar-example.jsonc`.
- **Автодополнение по Tab:** Bash, Zsh и Fish (включая все алиасы CLI).
