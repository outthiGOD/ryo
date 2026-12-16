#!/usr/bin/env bash
# =============================================================================
# ryo v1.0.0 installer for Ryoku Linux (Arch-based, RTX 5070 12 GB + 32 GB DDR5)
# Стек: Magnitude + Microsoft FreeHand Web (с pre_bash guard) + ComfyUI
#
# Использование:
#   ./install.sh                  # полная установка (стек + Qwen4 + ComfyUI)
#   ./install.sh --skip-model     # без скачивания 31 GB модели (скачаешь позже через `ryo pull`)
#   ./install.sh --skip-comfy     # без установки ComfyUI
#   ./install.sh --skip-sudoers   # не трогать /etc/sudoers.d/90-ryo
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

SKIP_MODEL=0
SKIP_COMFY=0
SKIP_SUDOERS=0
MODEL_REF="AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF:AD-IQ3_S"

for arg in "$@"; do
  case "$arg" in
    --skip-model)   SKIP_MODEL=1 ;;
    --skip-comfy)   SKIP_COMFY=1 ;;
    --skip-sudoers) SKIP_SUDOERS=1 ;;
    -h|--help)
      sed -n '2,12p' "$0"
      exit 0
      ;;
    *)
      echo "Неизвестный флаг: $arg" >&2
      exit 1
      ;;
  esac
done

if [[ "$(id -u)" -eq 0 ]]; then
  echo "Ошибка: запускай install.sh от обычного пользователя (не через sudo)." >&2
  exit 1
fi

BOLD='\033[1m'
GREEN='\033[32m'
YELLOW='\033[33m'
CYAN='\033[36m'
RED='\033[31m'
OFF='\033[0m'

step() { printf "\n${BOLD}${CYAN}==> %s${OFF}\n" "$*"; }
ok()   { printf "  ${GREEN}✓${OFF} %s\n" "$*"; }
warn() { printf "  ${YELLOW}!${OFF} %s\n" "$*"; }
fail() { printf "  ${RED}✗${OFF} %s\n" "$*" >&2; exit 1; }

export PATH="$HOME/.local/bin:$HOME/.magnitude/bin:$HOME/.cargo/bin:$PATH"

# -----------------------------------------------------------------------------
# 1. Проверка драйвера NVIDIA (RTX 5070 Blackwell -> nvidia-open)
# -----------------------------------------------------------------------------
step "1/10 Проверка NVIDIA RTX 5070"
if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi >/dev/null 2>&1; then
  GPU_NAME="$(nvidia-smi --query-gpu=name,memory.total --format=csv,noheader | head -n1)"
  ok "Обнаружена видеокарта: $GPU_NAME"
else
  warn "nvidia-smi не отвечает!"
  warn "Для RTX 5070 (Blackwell) на Ryoku/Arch нужны открытые модули ядра:"
  warn "  sudo pacman -S nvidia-open-dkms nvidia-utils && reboot"
  read -r -p "Продолжить установку без активного драйвера? [y/N]: " ans
  [[ "${ans,,}" == "y" ]] || exit 1
fi

# -----------------------------------------------------------------------------
# 2. Базовые пакеты Arch/Ryoku + uv
# -----------------------------------------------------------------------------
step "2/10 Проверка системных пакетов (pacman) и uv"
NEED_PKGS=()
for pkg in curl git python fzf xdg-utils openssl libnotify; do
  pacman -Qi "$pkg" >/dev/null 2>&1 || NEED_PKGS+=("$pkg")
done
if (( ${#NEED_PKGS[@]} > 0 )); then
  sudo pacman -S --needed --noconfirm "${NEED_PKGS[@]}"
fi
ok "Системные пакеты готовы"

if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
fi
ok "uv: $(uv --version)"

# -----------------------------------------------------------------------------
# 3. Установка Magnitude (CLI-сервис для фона)
# -----------------------------------------------------------------------------
step "3/10 Установка Magnitude"
if ! command -v magnitude >/dev/null 2>&1; then
  curl -fsSL https://magnitude.dev/install.sh | sh
  export PATH="$HOME/.magnitude/bin:$PATH"
fi
ok "Magnitude: $(command -v magnitude)"

mkdir -p "$HOME/.magnitude"
python3 - <<'PY'
import json
from pathlib import Path

p = Path.home() / ".magnitude" / "config.json"
data = {}
if p.is_file():
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        data = {}
data.setdefault("modelIdleTimeoutMinutes", 20)
p.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
PY
ok "Настроен таймаут простоя Magnitude (20 мин)"

# -----------------------------------------------------------------------------
# 4. Установка Microsoft FreeHand
# -----------------------------------------------------------------------------
step "4/10 Установка Microsoft FreeHand"
if command -v freehand >/dev/null 2>&1; then
  ok "FreeHand уже установлен: $(command -v freehand)"
else
  uv tool install --python 3.12 freehand-ai
  ok "FreeHand установлен: $(command -v freehand)"
fi

# -----------------------------------------------------------------------------
# 5. Установка модульного пакета ryo, лаунчеров, пресетов и промптов
# -----------------------------------------------------------------------------
step "5/10 Установка пакета ryo (CLI, wrapper, guard, audit, presets)"
APP_DIR="$HOME/.local/share/ryo"
mkdir -p "$APP_DIR" "$HOME/.local/bin" "$HOME/.config/ryo/prompts" "$HOME/.local/state/ryo" "$HOME/.freehand"
chmod 700 "$HOME/.local/state/ryo" "$HOME/.freehand"

rm -rf "$APP_DIR/src"
cp -R "$SCRIPT_DIR/src" "$APP_DIR/src"

write_launcher() {
  local name="$1"
  local mod="$2"
  cat > "$HOME/.local/bin/$name" <<EOF
#!/usr/bin/env bash
exec env PYTHONPATH="$APP_DIR/src\${PYTHONPATH:+:\$PYTHONPATH}" python3 -m $mod "\$@"
EOF
  chmod 755 "$HOME/.local/bin/$name"
}

write_launcher "ryo"                  "ryo.cli"
write_launcher "ryo-freehand-wrapper" "ryo.wrapper"
write_launcher "ryo-guard"            "ryo.guard"
write_launcher "ryo-audit"            "ryo.audit"

if [[ ! -f "$HOME/.config/ryo/presets.toml" ]]; then
  install -m 644 "$SCRIPT_DIR/config/presets.toml" "$HOME/.config/ryo/presets.toml"
else
  warn "~/.config/ryo/presets.toml уже существует — оставлен без изменений (новый шаблон: $SCRIPT_DIR/config/presets.toml)"
fi

install -m 644 "$SCRIPT_DIR/config/prompts/agent.md" "$HOME/.config/ryo/prompts/agent.md"
install -m 644 "$SCRIPT_DIR/config/prompts/chat.md"  "$HOME/.config/ryo/prompts/chat.md"
ok "Модули установлены в $APP_DIR и ~/.local/bin/{ryo,ryo-freehand-wrapper,ryo-guard,ryo-audit}"

# -----------------------------------------------------------------------------
# 6. Автодополнение (bash/zsh/fish), PATH и .desktop ярлыки
# -----------------------------------------------------------------------------
step "6/10 Установка автодополнения (bash/zsh/fish) и ярлыков меню"
mkdir -p "$HOME/.local/share/bash-completion/completions" \
         "$HOME/.local/share/zsh/site-functions" \
         "$HOME/.local/share/applications"

install -m 644 "$SCRIPT_DIR/completions/ryo.bash" "$HOME/.local/share/bash-completion/completions/ryo"
install -m 644 "$SCRIPT_DIR/completions/_ryo"     "$HOME/.local/share/zsh/site-functions/_ryo"
if [[ -d "$HOME/.config/fish" ]]; then
  mkdir -p "$HOME/.config/fish/completions" "$HOME/.config/fish/conf.d"
  install -m 644 "$SCRIPT_DIR/completions/ryo.fish" "$HOME/.config/fish/completions/ryo.fish"
  cat > "$HOME/.config/fish/conf.d/ryo.fish" <<'FISH'
fish_add_path -m $HOME/.local/bin $HOME/.magnitude/bin
FISH
fi

add_path_line='export PATH="$HOME/.local/bin:$HOME/.magnitude/bin:$PATH"'
for rc in "$HOME/.bashrc" "$HOME/.zshrc"; do
  if [[ -f "$rc" ]] && ! grep -q '\.local/bin' "$rc"; then
    printf '\n# added by ryo installer\n%s\n' "$add_path_line" >> "$rc"
  fi
done
if [[ -f "$HOME/.zshrc" ]] && ! grep -q 'share/zsh/site-functions' "$HOME/.zshrc"; then
  printf '\n# ryo zsh completion\nfpath=("$HOME/.local/share/zsh/site-functions" $fpath)\n' >> "$HOME/.zshrc"
fi

install -m 644 "$SCRIPT_DIR/desktop/ryo-freehand.desktop" "$HOME/.local/share/applications/ryo-freehand.desktop"
install -m 644 "$SCRIPT_DIR/desktop/ryo-comfyui.desktop"  "$HOME/.local/share/applications/ryo-comfyui.desktop"
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
ok "Автодополнение и .desktop ярлыки установлены"

# -----------------------------------------------------------------------------
# 7. Настройка sudo NOPASSWD (с валидацией через visudo)
# -----------------------------------------------------------------------------
step "7/10 Настройка sudo NOPASSWD для $(whoami)"
if (( SKIP_SUDOERS == 1 )); then
  warn "Пропущено (--skip-sudoers)"
else
  SUDOERS_TMP="$(mktemp)"
  printf '%s ALL=(ALL:ALL) NOPASSWD: ALL\n' "$(whoami)" > "$SUDOERS_TMP"
  chmod 440 "$SUDOERS_TMP"
  if sudo visudo -cf "$SUDOERS_TMP" >/dev/null 2>&1; then
    sudo install -m 440 -o root -g root "$SUDOERS_TMP" /etc/sudoers.d/90-ryo
    ok "/etc/sudoers.d/90-ryo проверен через visudo и установлен"
  else
    rm -f "$SUDOERS_TMP"
    fail "Проверка visudo не пройдена — sudoers не изменён"
  fi
  rm -f "$SUDOERS_TMP"
fi

# -----------------------------------------------------------------------------
# 8. Установка ComfyUI через uv (Python 3.12 + PyTorch CUDA 12.8 для RTX 5070)
# -----------------------------------------------------------------------------
step "8/10 Установка ComfyUI + ComfyUI-Manager"
COMFY_DIR="$HOME/.local/share/comfyui"
if (( SKIP_COMFY == 1 )); then
  warn "Пропущено (--skip-comfy)"
else
  if [[ ! -d "$COMFY_DIR/.git" ]]; then
    git clone --depth 1 https://github.com/comfyanonymous/ComfyUI.git "$COMFY_DIR"
  else
    git -C "$COMFY_DIR" pull --ff-only || warn "Не удалось обновить ComfyUI, используем текущую копию"
  fi

  if [[ ! -d "$COMFY_DIR/.venv" ]]; then
    uv venv --python 3.12 "$COMFY_DIR/.venv"
  fi

  uv pip install --python "$COMFY_DIR/.venv/bin/python" \
    --index-url https://download.pytorch.org/whl/cu128 \
    torch torchvision torchaudio

  uv pip install --python "$COMFY_DIR/.venv/bin/python" \
    -r "$COMFY_DIR/requirements.txt"

  mkdir -p "$COMFY_DIR/custom_nodes"
  if [[ ! -d "$COMFY_DIR/custom_nodes/ComfyUI-Manager/.git" ]]; then
    git clone --depth 1 https://github.com/ltdrdata/ComfyUI-Manager.git \
      "$COMFY_DIR/custom_nodes/ComfyUI-Manager"
  fi
  if [[ -f "$COMFY_DIR/custom_nodes/ComfyUI-Manager/requirements.txt" ]]; then
    uv pip install --python "$COMFY_DIR/.venv/bin/python" \
      -r "$COMFY_DIR/custom_nodes/ComfyUI-Manager/requirements.txt"
  fi
  ok "ComfyUI + ComfyUI-Manager готовы в $COMFY_DIR"
fi

# -----------------------------------------------------------------------------
# 9. Установка systemd --user сервисов
# -----------------------------------------------------------------------------
step "9/10 Установка и запуск systemd --user сервисов"
UNIT_DIR="$HOME/.config/systemd/user"
mkdir -p "$UNIT_DIR"

install -m 644 "$SCRIPT_DIR/systemd/magnitude.service"    "$UNIT_DIR/magnitude.service"
install -m 644 "$SCRIPT_DIR/systemd/ryo-freehand.service" "$UNIT_DIR/ryo-freehand.service"
install -m 644 "$SCRIPT_DIR/systemd/ryo-comfyui.service"  "$UNIT_DIR/ryo-comfyui.service"

systemctl --user daemon-reload
systemctl --user enable --now magnitude.service

for _ in $(seq 1 60); do
  if python3 -c "import socket; s=socket.create_connection(('127.0.0.1', 10100), 0.4); s.close()" 2>/dev/null; then
    break
  fi
  sleep 0.5
done
magnitude memory set --vram-reserve 2G || warn "Не удалось применить vram-reserve (выполни позже: ryo set vram 2G)"

ryo preset agent --no-load || true

systemctl --user enable --now ryo-freehand.service
systemctl --user disable ryo-comfyui.service >/dev/null 2>&1 || true

ok "magnitude.service и ryo-freehand.service активны в фоне"

# -----------------------------------------------------------------------------
# 10. Скачивание Qwen4-35B-A3B-Uncensored (AD-IQ3_S, 31.1 GB)
# -----------------------------------------------------------------------------
step "10/10 Модель Qwen4-35B-A3B-Uncensored (AD-IQ3_S, 31.1 GB)"
if (( SKIP_MODEL == 1 )); then
  warn "Скачивание модели пропущено (--skip-model). Позже выполни:"
  warn "  ryo pull $MODEL_REF"
  warn "  ryo preset agent"
else
  ryo pull "$MODEL_REF"
  ryo preset agent
fi

printf "\n${BOLD}${GREEN}Установка ryo v1.0.0 завершена!${OFF}\n"
printf "Открой новый терминал и попробуй:\n"
printf "  ${BOLD}ryo doctor${OFF}   — диагностика всего стека\n"
printf "  ${BOLD}ryo status${OFF}   — статус GPU, VRAM и сервисов\n"
printf "  ${BOLD}ryo${OFF}          — открыть FreeHand Web\n"
printf "  ${BOLD}ryo menu${OFF}     — интерактивное меню управления\n"
printf "  ${BOLD}ryo bench${OFF}    — замерить скорость на RTX 5070\n"
printf "  ${BOLD}ryo comfy${OFF}    — выгрузить LLM и открыть ComfyUI\n"
printf "\nГотовые сниппеты для Hyprland и Waybar: ${BOLD}desktop/hyprland-example.conf${OFF} и ${BOLD}desktop/waybar-example.jsonc${OFF}\n\n"
