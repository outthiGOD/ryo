"""Pinned Basalt Linux x64 release and opt-in Qwen4 STQ model packs."""
from __future__ import annotations

import hashlib
import json
import platform
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path

from . import config, systemd

VERSION = "0.10.0"
RELEASE = f"basalt-v{VERSION}-linux-x64"
URL = f"https://github.com/jesdga95/basalt/releases/download/v{VERSION}/{RELEASE}.tar.gz"
SHA256 = "9770620da927d1cb6e6d3e0a5235f04f3cd12d49457ae837060ded0833251392"
REPO = "florian862-art/Qwen4-35B-A3B-STQ-Basalt"
REV = "91bb6f10b43a20f6213676041b0e9dcf84c738d4"
# Minimum card class (GiB), upstream file suffix, size in bytes, Git LFS SHA-256.
PACKS = {
    6: ("2.000bpw-6GB-8GB", 24484660676, "41ad456ae5041dcb445e7176f10ad5f04c5b05e569d8eaa1a2ee0eee07662985"),
    8: ("2.500bpw-8GB", 26497926593, "2b43b76944a5e5f2f2403db5a8868b5981d1a39c7733f8aa27f47525dae49d87"),
    12: ("2.750bpw-12GB", 27504559555, "59da9b6fe58703615bb3c912536e3465d3b95000a357cabf30a267a2c9f8cfbf"),
    16: ("3.000bpw-16GB", 28511192485, "14b16ffb561d76d23ea2adb5700294f5392e88f6ac3ac967667fb97207a6457b"),
    24: ("4.000bpw-24GB", 32537724296, "c9ae003c1aac2af2afe771a63830e9cc8651805addd3cf2baf85a521e4a517cd"),
}
UNIT = "ryo-basalt.service"
HOST = "127.0.0.1"
PORT = 18080
BASE = f"http://{HOST}:{PORT}/v1"
MODEL = "qwen4"
CONTEXT = 32768


def root():
    return Path.home() / ".local/share/ryo-basalt"


def binary():
    return root() / RELEASE / "bin/basalt"


def settings():
    return config.config_dir() / "basalt.json"


def marker():
    return config.config_dir() / "basalt-selected"


def selected():
    return not config.engine_disabled() and marker().is_file()


def hardware():
    # Basalt uses GPU 0. Do not mix the memory of different GPUs.
    result = config.run_cmd(["nvidia-smi", "-i", "0", "--query-gpu=name,memory.total,compute_cap,driver_version",
                             "--format=csv,noheader,nounits"], timeout=5)
    fields = [s.strip() for s in result.stdout.strip().split(",")]
    if result.returncode or len(fields) != 4:
        return {}
    try:
        return dict(name=fields[0], vram_mib=int(fields[1]), capability=fields[2], driver=int(fields[3].split(".")[0]))
    except ValueError:
        return {}


def recommend(mib):
    # Allow for driver-reserved memory (e.g. 12227 MiB on the 12 GB 5070).
    return max((tier for tier in PACKS if tier * 1024 <= mib + 256), default=None)


def filename(tier):
    return f"Qwen4-35B-A3B-STQ-{PACKS[tier][0]}.basalt"


def check_hash(path, expected):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == expected


def download(url, dest, digest, size=None):
    """Resume interrupted pulls. Never publish an incomplete pack or replace a foreign file."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        if check_hash(dest, digest):
            return
        raise ValueError(f"Другая контрольная сумма у {dest}. Файл оставлен без изменений.")
    part = dest.with_name(dest.name + ".part")
    if part.is_symlink():
        raise ValueError(f"Недопустимая ссылка: {part}")
    have = part.stat().st_size if part.exists() else 0
    if size and shutil.disk_usage(dest.parent).free < size - have:
        raise ValueError("Недостаточно места для модели Basalt.")
    if not size or have < size:
        subprocess.run(["curl", "--fail", "--location", "--proto", "=https", "--retry", "3",
                        "--continue-at", "-", "--output", str(part), url], check=True)
    if not check_hash(part, digest):
        part.unlink()
        raise ValueError(f"Ошибка SHA-256 при загрузке {dest.name}")
    part.replace(dest)


def cuda_lib():
    return root() / "cuda/nvidia/cu13/lib"


def _ensure_cublas(uv):
    """Supply private CUDA libraries only when the vendor's check reports them missing."""
    try:
        check_runtime(configured=False)
    except ValueError as exc:
        if "cublas 13 did not load" not in str(exc).lower():
            raise
        if "nvml" in str(exc).lower() or "no nvidia driver" in str(exc).lower():
            raise
        config.info("Не найден cuBLAS 13. Скачиваю cuBLAS и NVRTC для Basalt (~440 МиБ)…")
        subprocess.run([uv, "pip", "install", "--python", str(root() / RELEASE / ".venv/bin/python"),
                        "--only-binary=:all:", "--target", str(root() / "cuda"),
                        "nvidia-cublas==13.11.0.59", "nvidia-cuda-nvrtc==13.5.79"], check=True)
        check_runtime(configured=False)


def install(*, complete=False):
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise ValueError("Поддерживается установка Basalt на Linux x86_64.")
    if systemd.is_active(UNIT):
        raise ValueError("Останови Basalt перед переустановкой: ryo stop")
    root().mkdir(parents=True, exist_ok=True)
    dest = root() / RELEASE
    if not binary().is_file():
        with tempfile.TemporaryDirectory(prefix="ryo-tmp-", dir=root()) as tmp:
            archive = Path(tmp) / "basalt.tar.gz"
            download(URL, archive, SHA256)
            with tarfile.open(archive) as tar:
                if not hasattr(tarfile, "data_filter"):
                    raise ValueError("Обнови Python до 3.11.4 или новее для безопасной распаковки.")
                tar.extractall(tmp, filter="data")
            (Path(tmp) / RELEASE).rename(dest)
    uv = config.find_bin("uv")
    if not uv:
        import venv
        tools = root() / "tools"
        uv = str(tools / "bin/uv")
        if not Path(uv).is_file():
            config.info("Устанавливаю uv в каталог Basalt…")
            venv.EnvBuilder(with_pip=True).create(tools)
            subprocess.run([tools / "bin/python", "-m", "pip", "install", "--only-binary=:all:", "uv"], check=True)
    subprocess.run([uv, "sync", "--frozen", "--no-dev"], cwd=dest, check=True)
    subprocess.run([binary(), "--version"], check=True)
    if complete:
        _ensure_cublas(uv)
    cuda = 'Environment="LD_LIBRARY_PATH=%h/.local/share/ryo-basalt/cuda/nvidia/cu13/lib"\n' if cuda_lib().is_dir() else ""
    units = Path.home() / ".config/systemd/user"
    write(units / UNIT, f"""[Unit]
Description=Basalt inference server for ryo
ConditionPathExists=%h/.config/ryo/basalt-selected
ConditionPathExists=!%h/.config/ryo/engine-off
After=magnitude.service

[Service]
Type=simple
WorkingDirectory=%h/.local/share/ryo-basalt/{RELEASE}
{cuda}ExecStart="%h/.local/share/ryo-basalt/{RELEASE}/bin/basalt" serve --config "%h/.config/ryo/basalt.json"
TimeoutStopSec=45
""")
    # Also covers 1.7 installations where FreeHand still Wants=magnitude.service.
    write(units / "magnitude.service.d/90-ryo-engine.conf",
          "[Unit]\nConditionPathExists=!%h/.config/ryo/basalt-selected\n")
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    if not complete:
        print("Движок Basalt установлен. Для полной настройки: ryo engine setup basalt")


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ryo-tmp-", dir=path.parent) as tmp:
        stage = Path(tmp) / "new"
        stage.touch(mode=0o600)
        stage.write_text(text, encoding="utf-8")
        stage.replace(path)


def pack_path():
    if not settings().exists():
        return None
    data = json.loads(settings().read_text(encoding="utf-8"))
    try:
        return Path(data["models"][0]["model"])
    except (KeyError, TypeError, IndexError):
        raise ValueError(f"Повреждён конфиг {settings()}") from None


def check_pack(path):
    if not path or not path.is_file() or path.suffix != ".basalt":
        raise ValueError("Укажи .basalt через ryo engine configure basalt ПУТЬ или ryo engine pull basalt")
    with path.open("rb") as stream:
        if stream.read(8) != b"BASALTMF" or path.stat().st_size < 65536:
            raise ValueError("Некорректный заголовок .basalt")


def configure(path):
    if systemd.is_active(UNIT):
        raise ValueError("Сначала выполни ryo stop, чтобы сменить пакет.")
    if not binary().is_file():
        raise ValueError("Сначала выполни ryo engine install basalt")
    path = path.expanduser().resolve()
    check_pack(path)
    gpu = hardware()
    entry = {"model": str(path), "alias": MODEL, "gpu": 0, "kv": "int8", "max-context": CONTEXT,
             "vram-reserve-mib": 2048 if gpu.get("vram_mib", 12288) >= 12000 else 768,
             "ram-reserve-mib": 4096, "ple-io": "direct", "vision": "dynamic", "drafter": "mtp"}
    data = {"version": 2, "models": [entry], "server": {"host": HOST, "port": PORT}}
    text = json.dumps(data, indent=2) + "\n"
    with tempfile.TemporaryDirectory(prefix="ryo-tmp-", dir=config.temporary_dir()) as tmp:
        pending = Path(tmp) / "basalt.json"
        pending.write_text(text)
        subprocess.run([binary(), "config", "check", pending], check=True)
    write(settings(), text)
    print(f"Настроен {path.name}. Запуск: ryo engine use basalt")


def check_runtime(*, configured):
    """Check CUDA, cuBLAS and the serving environment before stopping anything or fetching weights."""
    args = ["--config", str(settings())] if configured else ["--host", HOST, "--port", str(PORT)]
    prefix = ["env", f"LD_LIBRARY_PATH={cuda_lib()}"] if cuda_lib().is_dir() else []
    result = config.run_cmd([*prefix, str(binary()), "doctor", *args], timeout=30)
    if result.returncode:
        detail = "\n".join(filter(None, (result.stderr, result.stdout))).strip()
        if "NVML" in detail:
            detail += "\nПроверь nvidia-smi. После обновления драйвера перезагрузи компьютер и повтори установку."
        raise ValueError(f"Basalt не готов к запуску. {detail}")


def _require_gpu(*, configured):
    gpu = hardware()
    if not gpu:
        # Surface the runtime diagnosis (e.g. NVML) before inferring incompatibility.
        check_runtime(configured=configured)
        raise ValueError("Не удалось прочитать данные GPU 0. Проверь nvidia-smi.")
    return gpu


def pull(tier):
    if not binary().is_file():
        raise ValueError("Сначала выполни ryo engine install basalt")
    if systemd.is_active(UNIT):
        raise ValueError("Сначала выполни ryo stop.")
    if tier == "auto":
        gpu = _require_gpu(configured=False)
        if gpu.get("capability") != "12.0" or gpu.get("driver", 0) < 580:
            raise ValueError("Автоподбор требует Blackwell sm_120 с драйвером R580+.")
        tier = recommend(gpu.get("vram_mib", 0))
        check_runtime(configured=False)
    elif tier in map(str, PACKS):
        tier = int(tier)
    if tier not in PACKS:
        raise ValueError("Укажи класс карты: ryo engine pull basalt 6|8|12|16|24")
    name = filename(tier)
    path = root() / "models" / name
    _, size, digest = PACKS[tier]
    print(f"{name} · {size / 2**30:.2f} GiB", flush=True)
    download(f"https://huggingface.co/{REPO}/resolve/{REV}/{name}", path, digest, size)
    configure(path)


def ready():
    try:
        with urllib.request.urlopen(f"http://{HOST}:{PORT}/health", timeout=1) as resp:
            body = json.load(resp)
        return (isinstance(body, dict) and body.get("service") == "basalt"
                and body.get("loaded") is True and not body.get("loading"))
    except (OSError, ValueError):
        return False


def preflight():
    if not binary().is_file():
        raise ValueError("Сначала выполни ryo engine install basalt")
    check_pack(pack_path())
    gpu = _require_gpu(configured=True)
    if gpu["capability"] != "12.0" or gpu["driver"] < 580:
        raise ValueError("Basalt требует Blackwell sm_120, драйвер R580+ и cuBLAS 13. Проверь nvidia-smi.")
    if not systemd.is_active(UNIT) and systemd.port_open(HOST, PORT):
        raise ValueError(f"Порт {PORT} уже занят.")
    if not systemd.is_active(UNIT):
        check_runtime(configured=True)


def start():
    config.require_local_engine()
    if systemd.is_active(UNIT) and ready():
        return
    systemd.start(UNIT)
    end = time.monotonic() + 300
    while time.monotonic() < end and systemd.is_active(UNIT):
        if ready():
            return
        time.sleep(1)
    raise ValueError("Basalt не загрузил модель. Проверь ryo logs basalt и наличие cuBLAS 13.")
