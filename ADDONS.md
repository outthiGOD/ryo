# FreeHand-only: проверка набора перед интеграцией

**Основание:** `outthiGOD/ryo` на коммите `7709ef2a4ca293304786189560475ac9e8677683`. Это анализ кандидатов, а не утверждение, что на пользовательском ПК уже нет других расширений. Реестр точных путей/SHA-256 и источник каждого Markdown-файла: `addons.lock.json`. Установка проверяется отдельно.

## Контракт FreeHand

Цель: [Microsoft FreeHand v0.1.6](https://github.com/microsoft/FreeHand/tree/e4bfb390e25f8eba3b4c84c55d342aa4ec1b617c), MIT. Это commit (сам tag object имеет другой SHA). [Форматы](https://github.com/microsoft/FreeHand/blob/e4bfb390e25f8eba3b4c84c55d342aa4ec1b617c/docs/usage.md#skills): навыки `skills/<name>/SKILL.md`, команды `commands/<name>.md`, MCP `mcp_servers` (stdio/HTTP). Реестр плагинов другого агента, Claude Marketplace и блоки хуков не являются форматом FreeHand. Плагин-команда в этом пакете — одна нативная команда-расширение, не npm-плагин.

Команды, навыки и встроенные слова используют общее пространство имён. На диск могут влиять пользовательские и доверенные проектные файлы и фронтматтер `name`, а не только имя каталога. Не перезаписывать или захватывать их; не удалять совпадающую ссылку/профиль/подключение. Источник: [usercommands.py](https://github.com/microsoft/FreeHand/blob/e4bfb390e25f8eba3b4c84c55d342aa4ec1b617c/src/freehand/usercommands.py), [session.py](https://github.com/microsoft/FreeHand/blob/e4bfb390e25f8eba3b4c84c55d342aa4ec1b617c/src/freehand/session.py). При другом trusted project повторно проверять обнаруженные расширения: нельзя доказать отсутствие дублей в будущих произвольных проектах.

## Матрица уникальных результатов

| Выбрать | Что получается | Что не дублировать |
|---|---|---|
| karpathy-guidelines | ограничения на простоту/масштаб изменения | не вторая реализация `/review`, не второй экземпляр из Marketplace |
| shellcheck-configuration | правила **статического** анализа ShellCheck | не запуск/исполнение тестовых сценариев |
| bats-testing-patterns | исполняемые тесты поведения shell-скрипта | не замена статическому анализу |
| python-packaging | структура пакета, sdist/wheel, точки входа | не создание pytest-набора; публикация отдельно от сборки |
| python-testing-patterns | Python unit/integration тесты и фикстуры | не пересобирать дистрибутив и CI-конвейер |
| javascript-testing-patterns | JS/TS unit/integration тесты | не вторая копия Python/Bash-тестов |
| github-actions-templates | настройка событий, job/matrix/permissions CI | тестам приложений принадлежат конкретные проверки, CI их только запускает |
| wcag-audit-patterns | проверка доступности интерфейса | не общий редизайн/функциональный тест |
| i18n-sync | синхронизация переводов, JSON-ключей и плейсхолдеров | не кросспроектная установка Locakit, хука или всего ECC |
| content-hash-cache-pattern | повторное использование результатов обработки по содержимому файла | не дублирует проверку целостности загрузок установщика |
| /ryo-handoff | краткая передача текущей работы человеку, без файлов | не новая сессия (`/fork`) и не экспортер истории (`/export`) |
| MCP Time | расчёт местного времени и перевод дат между IANA-зонами | не подключать вместе с `ryo-time`/другим time MCP |
| Context7, только opt-in | получение документации конкретной библиотеки | не подключать дубль сервера, CLI, отдельный автоматический lookup-hook |

**Источники навыков:** [Karpathy](https://github.com/multica-ai/andrej-karpathy-skills/tree/2c606141936f1eeef17fa3043a72095b4765b9c2/skills/karpathy-guidelines) — MIT по SKILL.md, README и manifest (автор manifest `forrestchang`), в дереве нет отдельного корневого LICENSE; не подставлять фиктивный URL. [wshobson/agents](https://github.com/wshobson/agents/tree/686b028124a874656895023872be5d02966b29bd/plugins) — корневой MIT © 2024 Seth Hobson. [ECC](https://github.com/affaan-m/ECC/tree/88e768f5966094ce7ee163d205ce61c0a566ae31/skills) — корневой MIT © 2026 Affaan Mustafa. Выбранные каталоги upstream содержат только Markdown: ни Python, ни shell-файлов, ни hooks. У i18n ссылки в «Related»/опциональной настройке на соседние материалы не являются зависимостями. Внутри самих Markdown есть текстовые примеры публикации, деплоя, установки инструментов и удаления тестовых файлов; это не шаги инсталлятора и не разрешение на их выполнение. И у cache-pattern пример не универсален: версию преобразования и параметры тоже учитывать при недетерминированном выводе.

**Команда:** исходная нативная ручная команда `ryo-handoff` определена в [ryo: src/ryo/addons.py::commands](https://github.com/outthiGOD/ryo/blob/7709ef2a4ca293304786189560475ac9e8677683/src/ryo/addons.py), собственная лицензия Ryo MIT. Переносится как Markdown, ничего не запускает при установке.

**Time:** [modelcontextprotocol/servers, src/time](https://github.com/modelcontextprotocol/servers/tree/27190e142ff46b7795382ebdb54bff916d751726/src/time), MIT; `mcp-server-time==2026.12.18` (Python ≥3.10), `mcp_server_time-2026.12.18-py3-none-any.whl`, SHA-256 `d640d8985bcc3611d0e56e68adc066739254316e20b5976e2463c43f9e96d547`. Прямое побайтовое сравнение четырёх .py в wheel с этим коммитом успешное. Граница гарантии: это не подпись, не аудит всей транзитивной цепочки. Включать в режиме stdio, без внешнего порта и без произвольного uvx при каждом вызове. Названия инструментов: `get_current_time`, `convert_time`, `get_time_ago`. FreeHand 0.1.6 при stdio отправляет initialize 2025-06-18; сервер официально описывает dual-era legacy+modern (не гарантия совместимости без настоящего smoke-теста через клиента).

**Context7:** [upstash/context7 README](https://github.com/upstash/context7/blob/3925157a3b3e931f5e8fc8538d2c6ba73568f2b8/README.md), MIT Upstash. Задокументированный endpoint `https://mcp.context7.com/mcp`, инструменты `resolve-library-id` и `query-docs`; бесплатный ключ рекомендован для повышенных лимитов. Версия **изученной документации** фиксирована, версия выполняемого удалённого сервиса не фиксируется. Передаёт текст запроса третьей стороне; только явное подключение, без сохранения секретов в открытых конфигурационных примерах и без пробного публичного запроса с приватными данными.

## Что исключено до подключения

- Полный ECC/Claude/marketplace, автозапускаемые хуки, команды `init` и схожие с `review`: не тот формат, конфликт имён/назначения, лишнее выполнение.
- `ryo-gpu`, `ryo-comfy`, `ryo-system`: относятся к удалённому из ветки стеку. `ryo-git`, filesystem/Git MCP не входят в минимальный набор: FreeHand уже даёт shell, diff и review, добавлять второй основной путь не нужно.
- `ryo-time` дублирует MCP Time. `ryo-docs`-обёртку и автоматический Context7-hook не ставить вторым слоем рядом с Context7.
- `metric-reconciliation` использует обязательный исполняемый `scripts/bridge_check.py`; оригинальный `database-migrations` ссылается на два выполняемых SQL-сценария. В такой Markdown-only набор лучше не включать неполные копии; допускается будущая отдельно проверенная адаптация.
- Полный пакет локального Ryo MCP не переносить: старый `mcp.py` импортирует Basalt, Magnitude и диагностические команды для их unit-файлов, тогда как FreeHand-only таких служб не должен содержать/создавать.

В анализе каталога не запускались сторонние скрипты и не использовались подписки/секреты. Установщик подключает проверенный локальный Time по умолчанию; Context7 остаётся явным выбором. Статическое совпадение имён/назначения не гарантирует идентификации всех произвольных сторонних алиасов на ПК.
