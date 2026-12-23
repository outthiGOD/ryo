"""Terminal controls for the same commands available in the CLI."""
import json
import select
import sys
import urllib.parse
import urllib.request

from . import config, engine

MODES = {"eco": "fast", "balanced": "chat", "coding": "agent", "deep": "deep"}
SETTINGS = {
    "ctx": "Контекст (64k, 128k, auto)",
    "vram": "Резерв VRAM (2G)",
    "temp": "Температура (0..2)",
    "effort": "Размышление (off, low, high, xhigh)",
    "idle": "Простой (минуты)",
    "security": "Защита (low, medium, high)",
    "preset": "Пресет",
}


def settings(cfg, args):
    from . import cli
    current = engine.current()
    local = current != "off"
    available = (SETTINGS if current == "magnitude" else
                 {k: SETTINGS[k] for k in ("temp", "effort", "security", "preset")} if local else
                 {"security": SETTINGS["security"]})
    if not args:
        print("Защита:", config.security_level(), "  Пресеты:", ", ".join(cfg["presets"]) if local else "локальные отключены")
        for key, label in available.items():
            print(f"{key:10} {label}")
        if not sys.stdin.isatty():
            return 0
        key = input("Параметр (Enter — назад): ").strip()
        if not key:
            return 0
        if key not in available:
            raise ValueError("Параметр недоступен в текущем режиме")
        value = input(SETTINGS[key] + ": ").strip()
        if not value:
            return 0
        args = [key, value]
    if len(args) != 2 or args[0] not in available:
        raise ValueError("ryo settings [параметр значение]; локальные параметры требуют выбора движка")
    key, value = args
    if key == "security":
        return cli.cmd_freehand(cfg, ["security", value])
    if key == "preset":
        return cli.cmd_preset(cfg, [value])
    return cli.cmd_set(cfg, args)


def mode(cfg, args):
    from . import cli
    if len(args) == 1:
        if args[0] == "gaming":
            return cli.cmd_off(cfg, [])
        if args[0] == "image":
            return cli.cmd_comfy(cfg, [])
        if args[0] in MODES:
            return cli.cmd_preset(cfg, [MODES[args[0]]])
    print("ryo mode eco | balanced | coding | deep | gaming | image")
    return int(bool(args))


def search(query):
    if not query.strip():
        raise ValueError("ryo models search <название>")
    params = urllib.parse.urlencode(dict(search=query, filter="gguf", sort="downloads", direction=-1, limit=12))
    with urllib.request.urlopen("https://huggingface.co/api/models?" + params, timeout=10) as response:
        rows = json.loads(response.read(1024 * 1024))
    if not isinstance(rows, list):
        raise ValueError("Неожиданный ответ Hugging Face")
    print("Загрузки  Репозиторий GGUF")
    for row in rows:
        if isinstance(row, dict) and isinstance(row.get("id"), str):
            print(f"{row.get('downloads', 0)!s:>8}  {clean(row['id'])}")
    if not rows:
        print("Совпадений нет.")
    return 0


def clean(value):
    return "".join(c if c.isprintable() else "?" for c in str(value))


def meter(label, used, total, unit):
    if used is None or not total:
        return f"{label:5} нет данных"
    n = min(20, max(0, round(20 * used / total)))
    return f"{label:5} {'█' * n}{'░' * (20-n)}  {used:.1f} / {total:.1f} {unit}"


def render(data, resources):
    gpu = data["gpu"] or {}
    local = data.get("engine", "magnitude") != "off"
    engine_name = data.get("engine", "magnitude") if local else "Только FreeHand"
    preset = clean(data["preset"]) if local else "Без локального пресета"
    print("RYO  / ", data["version"], engine_name, "  •  ", preset, "  •  Защита:", data["security_level"])
    print("─" * 54)
    print(clean(gpu.get("name", "GPU недоступен")), " ", gpu.get("temp_c") or "—", "°C")
    print(meter("VRAM", gpu.get("vram_used_mib"), gpu.get("vram_total_mib"), "MiB"))
    ram, avail = resources["ram_total_gb"], resources["ram_avail_gb"]
    print(meter("RAM", ram - avail if None not in (ram, avail) else None, ram, "GiB"))
    print("   ".join(("● " if active else "○ ") + name for name, active in data["services"].items()))
    print("Модель:", clean(data["loaded_model"] or "не загружена") if local else "Локальный движок отключён")


def dashboard(cfg, args):
    from . import cli
    if args not in ([], ["--once"]):
        raise ValueError("ryo dashboard [--once]")
    live = not args and sys.stdin.isatty() and sys.stdout.isatty()
    while True:
        data = cli.collect_status(cfg)
        if live:
            print("\033[2J\033[H", end="")
        render(data, config.system_resources())
        if not live:
            return 0
        print("\n1  Меню    2  Настройки    3  Диагностика    q  Выход")
        print("Введи номер и нажми Enter › ", end="", flush=True)
        if not select.select([sys.stdin], [], [], 3)[0]:
            continue
        choice = sys.stdin.readline()
        if not choice or choice.strip().lower() == "q":
            return 0
        action = {"1": ["menu", "--plain"], "2": ["settings"], "3": ["doctor", "--deep"]}.get(choice.strip())
        if action:
            try:
                cli.main(action)
            except SystemExit:
                pass
            input("Enter — назад ")
