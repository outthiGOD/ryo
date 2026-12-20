# `ryo` — Local AI Workstation Orchestrator for Ryoku Linux

Модульный оркестратор локального AI-стека на **Ryoku Linux (Arch + Wayland / Hyprland / niri)** и **RTX 5070 12 GB + Ryzen 5 7600X + 32 GB DDR5** (Python 3.11+ stdlib, без внешних зависимостей).

Объединяет в один короткий CLI, `systemd --user` сервисы, Waybar-виджет и лаунчер:
- **Magnitude** (`127.0.0.1:10100`, настраивается в `presets.toml`) — стриминг MoE-моделей по **VRAM + DDR5 + NVMe**, резерв **2 GB VRAM**, автовыгрузка через 20 мин простоя.
- **Basalt** (`127.0.0.1:18080/v1`, опционально) — локальный сервер Qwen4 в формате STQ.
- **Qwen4-35B-A3B-Uncensored (`AD-IQ3_S`, ~31.1 GB, v6)** — 3B активных параметров, Vision + Thinking, нативное окно модели **1M токенов** (по умолчанию пресеты задают **128K / 64K** с учётом 12 GB VRAM + 32 GB RAM; фактическое распределение памяти смотри через `magnitude memory show` и `ryo doctor`).
- **Microsoft FreeHand Web** (`127.0.0.1:8123`) — единый интерфейс для чата и системного агента с **Auto-Compaction**, точечной политикой **`sudo`**, токен-фильтром **`pre_bash` (`ryo-guard`)**, журналом аудита **`ryo-audit` (`0600`)** и уведомлениями (`notify-send`).
- **ComfyUI + ComfyUI-Manager** (`127.0.0.1:8188`) — изолированное `uv`-окружение (Python 3.12 + PyTorch CUDA 12.8 под Blackwell `sm_120`) с **автоматическим арбитражем 12 GB VRAM**.

## Движки в 1.8.0

По умолчанию работает Magnitude. [Basalt 0.10.0](https://github.com/jesdga95/basalt/releases/tag/v0.10.0) можно установить отдельно. Обновление ryo и установка движка **не скачивают веса модели**.

```bash
ryo update self                 # для существующей установки через install.sh
ryo engine list                 # звёздочкой отмечен выбранный движок
ryo engine recommend            # показать GPU 0, драйвер и размер пакета
ryo engine install basalt       # установить движок и пользовательскую службу
ryo engine status --json
```

Сборка Basalt рассчитана на Linux x86_64, AVX2, NVIDIA Blackwell (sm_120), драйвер R580+ и cuBLAS 13. Нужны systemd --user, uv, curl и быстрый NVMe. Автоподбор использует объём VRAM по данным nvidia-smi. Для карт 6 / 8 / 12 / 16 / 24 ГБ выбраны варианты STQ 2.0 / 2.5 / 2.75 / 3.0 / 4.0 бит на вес соответственно. Для RTX 5070 12 ГБ профиль резервирует 2 ГиБ VRAM и 4 ГиБ RAM, задаёт контекст 32 768 токенов, KV-кеш int8, MTP и динамическое подключение Vision.

**Модель для Basalt нужна отдельно.** GGUF из Magnitude не подходит. Если файл Qwen4 уже есть, выполни `ryo engine configure basalt /путь/к/Qwen4.basalt`. Для явной загрузки [Qwen4-35B-A3B STQ](https://huggingface.co/florian862-art/Qwen4-35B-A3B-STQ-Basalt) используй `ryo engine pull basalt` (25,62 ГиБ для RTX 5070). Для ручного выбора укажи класс карты, например `ryo engine pull basalt 12`. Перед автоматической загрузкой ryo вызывает `basalt doctor` для проверки среды, включая cuBLAS. Повторная команда продолжает прерванное скачивание. ryo сверяет SHA-256 архива и загруженных пакетов. Перед сменой пакета останови работающий Basalt через `ryo stop`.

```bash
ryo engine use basalt           # запустить и дождаться готовности модели
ryo fh use local                # если был выбран ChatGPT и нужен локальный чат
ryo bench                       # замер выбранного движка
ryo engine benchmark            # сравнение при наличии обеих моделей
ryo engine use magnitude        # вернуться к GGUF
```

Перед переключением заверши генерацию. ryo останавливает другой движок и работающий ComfyUI. Локальный профиль FreeHand меняется для новых чатов, выбранное внешнее подключение сохраняется. После перезагрузки выбор остаётся в силе. Для запуска выбранной модели выполни `ryo start`. Настройки `ryo set ctx|vram|idle` относятся к Magnitude. Конфигурация Basalt находится в `~/.config/ryo/basalt.json`, пакеты — в `~/.local/share/ryo-basalt/models`. Для диагностики используй `ryo logs basalt` и `ryo doctor`. Перед откатом ryo на 1.7 переключись на Magnitude.

### Как читать сравнение

Останови ComfyUI и закрой тяжёлые приложения. Команда `ryo engine benchmark [ID модели Magnitude]` по очереди прогревает оба движка и отправляет одинаковый запрос с лимитом 256 токенов. После замера или Ctrl+C ryo пытается восстановить прежние службы и модель. Профиль FreeHand остаётся прежним.

В таблице показаны задержка до первого фрагмента ответа, скорость генерации, наблюдаемые пики RAM и VRAM, средняя мощность и оценка расхода энергии GPU за запрос. Память учитывает другие процессы. Если сервер не сообщил число токенов, вместо скорости выводится прочерк. Результат зависит от моделей, квантизации и настроек каждого движка.

## FreeHand в 1.7.0

При установке `install.sh` подключает 12 навыков и 4 MCP-сервера. Они доступны в новых сессиях FreeHand. При обновлении с 1.5 или 1.6 через `ryo update self` набор установится при следующем запуске FreeHand через ryo или его systemd-обёртку. Чтобы применить изменения сразу без перезапуска сервиса, выполни `ryo fh addons sync` и открой новую сессию.

### Навыки

Используй `/skills` для просмотра. Вызывай по имени, например `/ryo-debug При запуске ComfyUI пропал GPU`. FreeHand также может выбрать навык по описанию задачи.

| Команда | Задача |
|---|---|
| `/unslop` | Доработать интерфейс сайта или приложения. Дополнительный видеорендер требует Playwright и ffmpeg |
| `/public-apis` | Найти API в локальном каталоге. В терминале попробуй `ryo apis weather --https --no-auth` или `ryo apis --categories` |
| `/ryo-context` | Проиндексировать документацию проекта и найти нужные фрагменты |
| `/ryo-debug` | Воспроизвести сбой и найти причину |
| `/ryo-tdd` | Написать тест, показать падение, исправить и проверить |
| `/ryo-review` | Проверить текущие изменения Git на регрессии |
| `/ryo-feedback` | Подтвердить или опровергнуть замечания из ревью |
| `/ryo-verify` | Сверить требования с результатами проверок |
| `/ryo-docs` | Проверить API по документации нужной версии |
| `/ryo-linux` | Разобрать проблемы systemd, Wayland и Arch Linux |
| `/ryo-gpu` | Сравнить потребление памяти, скорость и качество модели |
| `/ryo-comfy` | Найти ошибку workflow, узла ComfyUI или CUDA |

### MCP и конфиденциальность

Локальные инструменты запускаются по запросу. Для Context Mode нужен Node.js ≥ 24.15. Полный установщик добавляет Node.js при отсутствии. После `ryo update self` проверь `node -v` отдельно.

- **Context Mode** предоставляет `ctx_index` для текста или файла внутри текущего проекта, `ctx_search` и `ctx_stats`. Индекс сохраняется на диске. Работай из каталога проекта и не индексируй секреты. Используется адаптер OpenCode для определения рабочей папки. Хуки других агентов, запуск кода, загрузка URL и удаление базы через MCP отключены. Для отключения сервера выполни `ryo fh addons remove context-mode`, а сопровождающего навыка — `ryo fh addons remove ryo-context`.

- **ryo-system** показывает GPU, память, диск и состояния служб. Не передаёт URL авторизации FreeHand.
- **ryo-git** показывает статус, статистику изменений и восемь последних коммитов. Используй в доверенном репозитории. Имена файлов и заголовки коммитов попадают в контекст выбранной модели.
- **Context7** обращается к внешнему серверу `https://mcp.context7.com/mcp` при вызове. Установка только регистрирует URL. Запросы к серверу передают ему аргументы инструмента. Не используй секреты и частный код в запросах. Для работы без этого сервиса отключи его до начала сессии. Возможны ограничения запросов без ключа.

FreeHand вызывает MCP через shell. На высоком уровне ryo-guard блокирует эти вызовы и чтение навыков через shell. Установка дополнений не меняет уровень защиты. Доступность проверена с freehand-ai 0.1.6.

```bash
ryo fh addons list                 # что установлено
ryo fh addons remove context7      # оставить только локальные серверы набора
ryo fh addons install context7     # снова включить Context7
ryo fh addons sync                 # применить набор, сохранив отключения
ryo fh addons remove               # убрать все дополнения ryo
ryo fh addons install              # включить весь набор
freehand skills
freehand mcp
freehand mcp call ryo-system resources '{}'
```

Навыки находятся в `~/.freehand/skills/ryo-*/SKILL.md`, серверы в `mcp_servers` файла `~/.freehand/config.json`. Состояние установки и контрольные суммы хранятся в `~/.config/ryo/freehand-addons.json`. Существующие одноимённые записи и изменённые пользователем файлы сохраняются. Перед откатом на 1.5 убери набор через `ryo fh addons remove`, поскольку в 1.5 нет модуля локальных серверов.

### Источники и критерии отбора

Набор ориентирован на локальную разработку и диагностику Ryoku. Приоритет получили навыки с чётким назначением и инструменты без постоянных фоновых процессов. Сторонние команды и скрипты из сборников не загружаются при установке.

- [Unslop](https://github.com/heydamir/unslop/tree/7b01aa91a3f0074dadc00d6d4b3d098ab12dcbfd/skills/unslop) — оригинальный навык Damir Sokolovsky с материалами, CC BY 4.0.
- [Public APIs](https://github.com/public-apis/public-apis/tree/ba8e6b056c8314e8280e18198fdcf220f6a76325) — 2 618 записей из таблиц README в формате JSON, MIT. Доступность API проверяй у провайдера.
- [Context Mode](https://github.com/mksglu/context-mode/releases/tag/v2.2.22) — оригинальный npm-архив context-mode 2.2.22, Elastic License 2.0. Адаптер ryo проверяет SHA-256 и запускает только server.mjs.
- [Microsoft FreeHand](https://github.com/microsoft/FreeHand/blob/0b9b45f1f6372a1185579267121277062284df08/docs/usage.md#skills) и [Context7](https://github.com/upstash/context7) — форматы и подключение.
- [obra/superpowers](https://github.com/obra/superpowers/tree/522986dabe61efd8bee711a6ffe30df679cf6195/skills) — сокращённые русские адаптации systematic-debugging, test-driven-development, verification-before-completion и receiving-code-review. [Лицензия MIT](src/ryo/skills/LICENSE-superpowers.txt) включена в пакет.
- Хабр — [проектирование навыков](https://habr.com/ru/articles/1011524/) и [TDD с проверкой замечаний ревью](https://habr.com/ru/articles/1117546/).
- Reddit, r/LocalLLaMA — [квантизация GGUF](https://www.reddit.com/r/LocalLLaMA/comments/1jk0qjs/) и [сравнение движков](https://www.reddit.com/r/LocalLLaMA/comments/1pq2ry0/). Для ryo-gpu использованы пересказы обсуждений из [архива AI News](https://github.com/smol-ai/ainews-web-2025/tree/main/public/frozen-issues).

## Новое в 1.5.0

| Команда | Действие |
|---|---|
| `ryo dashboard` | Состояние сервисов, загруженная модель, RAM и VRAM. Обновление каждые три секунды после получения данных. Клавиши 1–3 и Enter открывают разделы, q и Enter закрывают панель. Для одного снимка добавь `--once`. |
| `ryo settings` | Выбор параметра в терминале. Также работает `ryo settings temp 0.4` или `ryo settings security medium`. Настройки модели применяются как в `ryo set`. Смена пресета может их заменить. |
| `ryo mode coding` | Быстрый выбор существующих пресетов. eco → fast, balanced → chat, coding → agent, deep → deep. gaming выгружает LLM и останавливает ComfyUI, image запускает ComfyUI. |
| `ryo models search qwen` | Поиск до 12 репозиториев GGUF по числу загрузок. Запрос отправляется на Hugging Face. |
| `ryo models verify` | Проверка первых 24 байт на минимальную длину и сигнатуру GGUF, проверка нумерации частей. Повреждение самих весов она не определяет. |
| `ryo doctor --deep --json` | Проверка каталога моделей, GGUF, параметров пресетов и утилит для защиты. |

### Подтверждение действий FreeHand

В среднем режиме после основных проверок ryo-guard запрашивает разовое разрешение через Zenity для слов sudo, sudoedit, doas, pkexec, rm, shred и truncate. Возможны срабатывания внутри строк. Без графической сессии, при отказе или через 30 секунд команда блокируется. Многострочные запросы и команды с каталогом суммарно длиннее 800 символов отклоняются. Запреты фильтра сохраняются даже при наличии диалога. Команда `ryo guard test "sudo pacman -S vlc"` выводит [CONFIRM] без запуска диалога.

При переходе с 1.4 установи zenity, повторно примени свой пресет через `ryo preset ИМЯ --no-load` и открой новую сессию FreeHand, чтобы обновить таймаут хука. Диалог защищает от случайных действий. Агент с теми же правами пользователя не изолирован от графической сессии.

### Восстановление и обновление

- `ryo backup create` сохраняет существующие обычные файлы presets.toml, guard-extra.txt, security-level, конфиги Magnitude и FreeHand и AGENTS.md в ~/.local/state/ryo/backups. Копии могут содержать секреты. Храни их локально. Модели и чаты в копию не входят.
- `ryo backup list` показывает ID. Останови затронутые сервисы и выполни `ryo backup restore ID --yes`. После проверки контрольных сумм ryo сохранит текущие файлы и заменит каждый файл из копии. Восстановление всего набора не является одной атомарной операцией.
- `ryo update` делает копию конфигурации и прекращает обновление стека при первой ошибке. Уже обновлённые сторонние программы сохраняют новые версии.
- Для стандартной установки через install.sh начиная с 1.5 используй `ryo update self`. Команда берёт пакет из main репозитория outthiGOD/ryo при смене номера версии. Запускай её только при доверии к коду этой ветки. При ошибке установки или проверки версии ryo пытается переустановить старый пакет через uv. Для ручного возврата используй `ryo update rollback`. Скрипт установки, службы и системные зависимости при этом не обновляются.
- В ~/.local/state/ryo/operations.log записываются названия основных операций и коды возврата без аргументов. Ротация при 1 МиБ, до трёх архивов.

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

По умолчанию установщик не скачивает Qwen4 (31,1 ГБ). Уже установленные модели сохраняются. Чтобы скачать модель позже, выполни

```bash
ryo pull AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF:AD-IQ3_S
ryo preset agent
```

- `./install.sh --with-model` — скачать Qwen4 во время установки.
- `./install.sh --skip-model` — прежний флаг для совместимости с существующими скриптами.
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
| `ryo engine list` / `ryo engine status` | Выбранный движок, службы, пакет Basalt и GPU |
| `ryo start [id]` / `ryo model` | Загрузить модель с контекстом пресета (выбор через `fzf`) |
| `ryo stop` | Выгрузить модель Magnitude или остановить Basalt. FreeHand продолжает работать |
| `ryo pull <hf-repo[:quant]>` | Скачать GGUF-модель с Hugging Face в Magnitude (**с прогресс-баром и ожиданием завершения**) |
| `ryo preset [имя\|list\|edit]` | Список пресетов (с эффективным порогом compaction), переключение или редактирование |
| `ryo set <param> <val>` | Быстро сменить `vram` (`2G`), `ctx` (`64k`/`128k`/`256k`/`auto`), `temp` (`0.0..2.0`), `effort` (`off`/`low`/`high`/`xhigh`), `idle` |
| `ryo comfy [stop]` | **Авто-арбитраж VRAM:** выгрузить LLM → поднять ComfyUI (`127.0.0.1:8188`) |
| `ryo off` / `ryo game` | Освободить память, занятую LLM и ComfyUI |
| `ryo status [--json\|--waybar]` | Состояние GPU (устойчиво к `[N/A]`), сервисов и моделей; JSON-вывод для **Waybar** |
| `ryo bench [id]` | Замер TTFT, токенов в секунду, памяти и мощности GPU |
| `ryo audit [--blocked] [-n N]` | История команд агента и срабатываний `ryo-guard` |
| `ryo guard [test "<cmd>"\|edit]` | Проверить команду фильтром без запуска или добавить/провалидировать regex-правила |
| `ryo logs [magnitude\|basalt\|freehand\|comfy\|audit]` | Потоковый просмотр логов |
| `ryo restart [all\|mag\|basalt\|fh]` | Перезапуск фоновых сервисов с корректным закрытием сессий |
| `ryo update` | Обновить Magnitude, FreeHand и ComfyUI (+ ComfyUI-Manager) |
| `ryo doctor [--json]` | Полная диагностика (работает даже при отсутствии/поломке `presets.toml`) |

> **Примечание (ChatGPT):** вход по аккаунту ChatGPT (`freehand login`) хранится отдельным подключением и **не перетирается** ryo: `ryo preset`/`ryo start` обновляют только профиль выбранного локального движка, а дефолтным остаётся выбранное тобой подключение (`ryo freehand use local|chatgpt`).
>
> **Примечание:** смена пресета или параметров FreeHand (`temp`/`effort`/`ctx`) применяется к **новым** беседам в FreeHand Web; открытые беседы сохраняют свой снимок настроек. Личные инструкции пользователя в `~/.freehand/AGENTS.md`, сторонние хуки (`post_turn`, `on_session_start`), `compaction.model_overrides` и бэкап `config.json.bak` сохраняются автоматически.

---

## Интеграция с Ryoku Linux (Hyprland / Waybar)

- **Ярлыки лаунчера:** `ryo FreeHand` и `ryo ComfyUI` ставятся в `~/.local/share/applications/`.
- **Хоткеи Hyprland:** `desktop/hyprland-example.conf`.
- **Виджет Waybar:** `desktop/waybar-example.jsonc`.
- **Автодополнение по Tab:** Bash, Zsh и Fish (включая все алиасы CLI).
