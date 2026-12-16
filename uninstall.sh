#!/usr/bin/env bash
# =============================================================================
# Безопасное удаление ryo с Ryoku Linux
# Удаляет сервисы, лаунчеры, автодополнения и ярлыки.
# О удалении конфигов, ComfyUI, sudoers и скачанных моделей спрашивает отдельно.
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

echo "==> Остановка и удаление systemd --user сервисов..."
for unit in ryo-freehand.service ryo-comfyui.service magnitude.service; do
  systemctl --user disable --now "$unit" 2>/dev/null || true
  rm -f "$HOME/.config/systemd/user/$unit"
done
systemctl --user daemon-reload 2>/dev/null || true

echo "==> Удаление лаунчеров, модулей, автодополнений и .desktop..."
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

if [[ -f /etc/sudoers.d/90-ryo ]] && ask "Удалить /etc/sudoers.d/90-ryo (sudo NOPASSWD)?"; then
  sudo rm -f /etc/sudoers.d/90-ryo
fi

if [[ -d "$HOME/.config/ryo" ]] && ask "Удалить конфиги и пресеты (~/.config/ryo) и журнал аудита (~/.local/state/ryo)?"; then
  rm -rf "$HOME/.config/ryo" "$HOME/.local/state/ryo"
fi

if [[ -d "$HOME/.local/share/comfyui" ]] && ask "Удалить ComfyUI (~/.local/share/comfyui)?"; then
  rm -rf "$HOME/.local/share/comfyui"
fi

echo ""
echo "ryo удалён. Модели Magnitude (~/.magnitude) и сессии FreeHand (~/.freehand) не тронуты."
