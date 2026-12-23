#!/usr/bin/env bash
# =============================================================================
# Безопасное удаление ryo с Ryoku Linux
# 1) Вычищает хуки ryo из ~/.freehand/config.json и маркерный блок из AGENTS.md
#    (чтобы FreeHand продолжал работать без ошибок!).
# 2) Останавливает и удаляет systemd --user сервисы, пакет, автодополнения и ярлыки.
# 3) Убирает PATH-блоки `# >>> ryo >>> ... # <<< ryo <<<` из ~/.bashrc / ~/.zshrc.
# 4) О конфигах, ComfyUI и /etc/sudoers.d/90-ryo спрашивает отдельно.
# =============================================================================
set -euo pipefail

if [[ "$(id -u)" -eq 0 ]]; then
  echo "Ошибка: запускай uninstall.sh от обычного пользователя (не через sudo)." >&2
  exit 1
fi

ask() {
  local prompt="$1"
  read -r -p "$prompt [y/N]: " ans
  [[ "${ans,,}" == "y" ]]
}

if command -v ryo >/dev/null 2>&1 && [[ -f "$HOME/.config/ryo/freehand-addons.json" ]]; then
  if ryo fh addons remove; then
    rm -f "$HOME/.config/ryo/freehand-addons.json"
  else
    echo "Проверь оставшиеся дополнения FreeHand вручную." >&2
  fi
fi

echo "==> Очистка хуков ryo из ~/.freehand/config.json и блока ryo из AGENTS.md..."
python3 - <<'PY'
import json, os, re, shlex, tempfile
from pathlib import Path

fh_dir = Path.home() / ".freehand"
cfg_path = fh_dir / "config.json"
if cfg_path.is_file():
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        data = None
    if isinstance(data, dict) and isinstance(data.get("hooks"), dict):
        hooks = data["hooks"]
        markers = ("ryo-guard", "ryo.guard", "ryo-audit", "ryo.audit")

        def is_ryo(entry):
            command = entry.get("command") if isinstance(entry, dict) else entry
            try:
                parts = shlex.split(command) if isinstance(command, str) else []
            except ValueError:
                return False
            if len(parts) == 1:
                return Path(parts[0]).name in markers
            if len(parts) >= 2 and parts[0] == "env" and parts[1].startswith("PYTHONPATH="):
                parts = parts[2:]
            return (len(parts) >= 3 and parts[-2] == "-m" and parts[-1] in markers
                    and parts[1:-2] in ([], ["-P"])
                    and bool(re.fullmatch(r"python(?:3(?:\.\d+)?)?", Path(parts[0]).name)))

        changed = False
        for ev in ("pre_bash", "post_bash"):
            val = hooks.get(ev)
            if isinstance(val, list):
                kept = [it for it in val if not is_ryo(it)]
                if len(kept) != len(val):
                    changed = True
                    if kept:
                        hooks[ev] = kept
                    else:
                        hooks.pop(ev, None)
            elif val is not None and is_ryo(val):
                hooks.pop(ev, None)
                changed = True
        if changed:
            if not hooks:
                data.pop("hooks", None)
            with tempfile.TemporaryDirectory(dir=fh_dir) as folder:
                tmp = Path(folder) / "config.json"
                tmp.touch(mode=0o600)
                tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                os.replace(tmp, cfg_path)

agents_path = fh_dir / "AGENTS.md"
if agents_path.is_file():
    txt = agents_path.read_bytes().decode("utf-8", "surrogateescape")
    begin, end = "<!-- ryo:begin -->", "<!-- ryo:end -->"
    if txt.count(begin) == txt.count(end) == 1 and txt.index(begin) < txt.index(end):
        cleaned = re.sub(r"(?:(?<!\r)\n)?<!-- ryo:begin -->.*?<!-- ryo:end -->(?:\r?\n\Z)?", "", txt, flags=re.DOTALL)
        if cleaned:
            agents_path.write_bytes(cleaned.encode("utf-8", "surrogateescape"))
        else:
            agents_path.unlink(missing_ok=True)
PY

echo "==> Остановка и удаление systemd --user сервисов..."
for unit in ryo-basalt.service ryo-freehand.service ryo-comfyui.service magnitude.service; do
  systemctl --user disable --now "$unit" 2>/dev/null || true
  rm -f "$HOME/.config/systemd/user/$unit"
done
rm -f "$HOME/.config/systemd/user/magnitude.service.d/90-ryo-engine.conf" "$HOME/.config/ryo/basalt-selected" \
  "$HOME/.config/ryo/engine-off" "$HOME/.config/systemd/user/magnitude.service.d/91-ryo-engine-off.conf" \
  "$HOME/.config/systemd/user/ryo-basalt.service.d/91-ryo-engine-off.conf"
systemctl --user daemon-reload 2>/dev/null || true

echo "==> Удаление пакета ryo, автодополнений, PATH-блоков и ярлыков..."
if command -v uv >/dev/null 2>&1; then
  uv tool uninstall ryo 2>/dev/null || true
fi
rm -f "$HOME/.local/bin/ryo" \
      "$HOME/.local/bin/ryo-freehand-wrapper" \
      "$HOME/.local/bin/ryo-guard" \
      "$HOME/.local/bin/ryo-audit" \
      "$HOME/.local/share/bash-completion/completions/ryo" \
      "$HOME/.local/share/zsh/site-functions/_ryo" \
      "$HOME/.config/fish/completions/ryo.fish" \
      "$HOME/.config/fish/conf.d/ryo.fish" \
      "$HOME/.local/share/applications/ryo-freehand.desktop" \
      "$HOME/.local/share/applications/ryo-comfyui.desktop"
rm -rf "$HOME/.local/share/ryo"
if [[ -d "$HOME/.local/share/ryo-basalt" ]]; then
  echo "Файлы Basalt и модели сохранены в ~/.local/share/ryo-basalt"
fi

# Аккуратно удалить только маркерные блоки `# >>> ryo >>> ... # <<< ryo <<<` из shell rc
python3 - <<'PY'
import re
from pathlib import Path

for rc in (Path.home() / ".bashrc", Path.home() / ".zshrc"):
    if not rc.is_file():
        continue
    txt = rc.read_text(encoding="utf-8", errors="replace")
    new_txt = re.sub(r"\n*# >>> ryo >>>.*?# <<< ryo <<<\n*", "\n", txt, flags=re.DOTALL)
    if new_txt != txt:
        rc.write_text(new_txt, encoding="utf-8")
PY

if [[ -f /etc/sudoers.d/90-ryo ]] && ask "Удалить /etc/sudoers.d/90-ryo?"; then
  sudo rm -f /etc/sudoers.d/90-ryo
fi

if [[ -d "$HOME/.config/ryo" || -d "$HOME/.local/state/ryo" ]] && ask "Удалить конфиги (~/.config/ryo) и журнал аудита (~/.local/state/ryo)?"; then
  rm -rf "$HOME/.config/ryo" "$HOME/.local/state/ryo"
fi

if [[ -d "$HOME/.local/share/comfyui" ]] && ask "Удалить ComfyUI (~/.local/share/comfyui)?"; then
  rm -rf "$HOME/.local/share/comfyui"
fi

echo ""
echo "ryo удалён. FreeHand полностью работоспособен (хуки ryo вычищены). Модели Magnitude (~/.magnitude) не тронуты."
