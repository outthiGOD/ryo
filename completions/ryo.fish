# Fish completions for ryo
complete -c ryo -f

set -l ryo_cmds menu start stop model pull preset set comfy off status bench audit guard logs restart update doctor help

complete -c ryo -n "not __fish_seen_subcommand_from $ryo_cmds" -a menu    -d "Интерактивное меню управления"
complete -c ryo -n "not __fish_seen_subcommand_from $ryo_cmds" -a start   -d "Загрузить модель"
complete -c ryo -n "not __fish_seen_subcommand_from $ryo_cmds" -a stop    -d "Выгрузить LLM из VRAM"
complete -c ryo -n "not __fish_seen_subcommand_from $ryo_cmds" -a model   -d "Переключить модель"
complete -c ryo -n "not __fish_seen_subcommand_from $ryo_cmds" -a pull    -d "Скачать GGUF с Hugging Face"
complete -c ryo -n "not __fish_seen_subcommand_from $ryo_cmds" -a preset  -d "Управление пресетами"
complete -c ryo -n "not __fish_seen_subcommand_from $ryo_cmds" -a set     -d "Настройки на лету"
complete -c ryo -n "not __fish_seen_subcommand_from $ryo_cmds" -a comfy   -d "Запустить/остановить ComfyUI"
complete -c ryo -n "not __fish_seen_subcommand_from $ryo_cmds" -a off     -d "Освободить GPU полностью"
complete -c ryo -n "not __fish_seen_subcommand_from $ryo_cmds" -a status  -d "Статус GPU и сервисов"
complete -c ryo -n "not __fish_seen_subcommand_from $ryo_cmds" -a bench   -d "Замер скорости (TTFT + tok/s)"
complete -c ryo -n "not __fish_seen_subcommand_from $ryo_cmds" -a audit   -d "Журнал команд агента"
complete -c ryo -n "not __fish_seen_subcommand_from $ryo_cmds" -a guard   -d "Проверка/редактирование guard"
complete -c ryo -n "not __fish_seen_subcommand_from $ryo_cmds" -a logs    -d "Логи сервисов"
complete -c ryo -n "not __fish_seen_subcommand_from $ryo_cmds" -a restart -d "Перезапустить сервисы"
complete -c ryo -n "not __fish_seen_subcommand_from $ryo_cmds" -a update  -d "Обновить весь стек"
complete -c ryo -n "not __fish_seen_subcommand_from $ryo_cmds" -a doctor  -d "Диагностика стека"

complete -c ryo -n "__fish_seen_subcommand_from preset"  -a "list edit agent deep chat fast"
complete -c ryo -n "__fish_seen_subcommand_from set"     -a "vram ctx temp effort idle"
complete -c ryo -n "__fish_seen_subcommand_from comfy"   -a "stop --no-open"
complete -c ryo -n "__fish_seen_subcommand_from logs"    -a "magnitude freehand comfy audit"
complete -c ryo -n "__fish_seen_subcommand_from restart" -a "all magnitude freehand"
complete -c ryo -n "__fish_seen_subcommand_from guard"   -a "test edit"
complete -c ryo -n "__fish_seen_subcommand_from status"  -a "--json --waybar"
complete -c ryo -n "__fish_seen_subcommand_from audit"   -a "--blocked -n"
complete -c ryo -n "__fish_seen_subcommand_from menu"    -a "--dmenu"
