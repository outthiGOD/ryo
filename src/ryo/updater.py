"""Upgrade an install.sh installation, retaining the previous source package."""
import fcntl
import shutil
import tempfile
import tomllib
from pathlib import Path

from . import __version__, config, maintenance

ORIGIN = "https://github.com/outthiGOD/ryo.git"


def version(folder):
    with (folder / "pyproject.toml").open("rb") as stream:
        project = tomllib.load(stream).get("project", {})
    if project.get("name") != "ryo" or not isinstance(project.get("version"), str):
        raise ValueError("Ожидался пакет ryo")
    return project["version"]


def install(folder):
    expected = version(folder)
    result = config.run_cmd(["uv", "tool", "install", "--force", "--python", "python3", str(folder)],
                            capture=False)
    if result.returncode:
        return False
    binary = Path.home() / ".local/bin/ryo"
    check = config.run_cmd([str(binary), "--version"], timeout=10)
    return check.returncode == 0 and check.stdout.strip() == f"ryo {expected}"


def update(rollback=False):
    base = Path.home() / ".local/share"
    app, previous = base / "ryo", base / "ryo.previous"
    if not shutil.which("uv") or not app.is_dir() or version(app) != __version__:
        raise ValueError("Нужна стандартная установка через install.sh и uv")
    with (base / ".ryo-update.lock").open("a") as lock, tempfile.TemporaryDirectory(prefix="ryo-tmp-update-", dir=base) as tmp:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        work = Path(tmp)
        stage = work / "staged"
        if rollback:
            if not previous.is_dir():
                raise ValueError("Нет предыдущей версии")
            shutil.copytree(previous, stage)
        else:
            repo = work / "repo"
            if config.run_cmd(["git", "clone", "--depth", "1", "--branch", "main", ORIGIN, str(repo)],
                              capture=False).returncode:
                raise ValueError("Не удалось получить main")
            if version(repo) == __version__:
                print("Уже установлена версия", __version__)
                return 0
            shutil.copytree(repo / "src", stage / "src")
            for name in ("README.md", "pyproject.toml"):
                shutil.copy2(repo / name, stage)
        print(f"ryo {__version__} → {version(stage)}")
        print("Копия настроек:", maintenance.snapshot())
        old = base / "ryo.recovery"
        if old.exists():
            raise ValueError(f"Сохранилась незавершённая установка: {old}")
        app.rename(old)
        try:
            stage.rename(app)
            if not install(app):
                raise ValueError("Ошибка установки или проверки версии")
        except (Exception, KeyboardInterrupt):
            if app.exists():
                app.rename(work / "failed")
            old.rename(app)
            if not install(app):
                config.err(f"Не удалось переустановить старую версию. Исходники сохранены в {app}")
            else:
                config.warn("Восстановлена версия " + __version__)
            raise
        if previous.exists():
            previous.rename(work / "discard")
        old.rename(previous)
    return 0
