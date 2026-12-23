#!/usr/bin/env bash
# =============================================================================
# ryo installer for Ryoku Linux (Arch-based, RTX 5070 12 GB + 32 GB DDR5) — версия берётся из pyproject.toml
# Стек: Magnitude + Microsoft FreeHand Web (с pre_bash guard) + ComfyUI
#
# Использование:
#   ./install.sh                  # установка без скачивания модели
#   ./install.sh --with-model     # также скачать Qwen4 (31.1 GB)
#   ./install.sh --skip-model     # без модели (по умолчанию)
#   ./install.sh --skip-comfy     # без установки ComfyUI
#   ./install.sh --skip-sudoers   # не создавать /etc/sudoers.d/90-ryo
#   ./install.sh --full-sudo      # выдать NOPASSWD: ALL вместо точечного списка (на свой риск)
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

EXPLICIT_SKIP=0
WITH_MODEL=0
SKIP_COMFY=0
SKIP_SUDOERS=0
FULL_SUDO=0
MODEL_REF="AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF:AD-IQ3_S"

for arg in "$@"; do
  case "$arg" in
    --with-model)   WITH_MODEL=1 ;;
    --skip-model)   EXPLICIT_SKIP=1 ;;
    --skip-comfy)   SKIP_COMFY=1 ;;
    --skip-sudoers) SKIP_SUDOERS=1 ;;
    --full-sudo)    FULL_SUDO=1 ;;
    -h|--help)
      sed -n '2,13p' "$0"
      exit 0
      ;;
    *)
      echo "Неизвестный флаг: $arg" >&2
      exit 1
      ;;
  esac
done

if (( WITH_MODEL && EXPLICIT_SKIP )); then
  echo "Флаги --with-model и --skip-model несовместимы." >&2
  exit 1
fi

if (( WITH_MODEL )) && { [[ -f "$HOME/.config/ryo/basalt-selected" ]] || [[ -f "$HOME/.config/ryo/engine-off" ]]; }; then
  echo "Для --with-model сначала переключись на Magnitude: ryo engine use magnitude" >&2
  exit 1
fi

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
for pkg in curl git python fzf xdg-utils openssl libnotify zenity; do
  pacman -Qi "$pkg" >/dev/null 2>&1 || NEED_PKGS+=("$pkg")
done
command -v node >/dev/null 2>&1 || NEED_PKGS+=(nodejs)
if (( ${#NEED_PKGS[@]} > 0 )); then
  sudo pacman -S --needed --noconfirm "${NEED_PKGS[@]}"
fi
node -e 'const [a,b]=process.versions.node.split(".").map(Number);process.exit(a>24||a===24&&b>=15?0:1)' || warn "Context Mode требует Node.js 24.15 или новее"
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
    except ValueError as exc:
        raise SystemExit(f"Некорректный JSON в {p}: {exc}")
    if not isinstance(data, dict):
        raise SystemExit(f"{p} должен содержать JSON-объект.")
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
# 5. Единая установка пакета ryo (pyproject.toml entrypoints через uv tool)
# -----------------------------------------------------------------------------
step "5/10 Установка пакета ryo (ryo, ryo-freehand-wrapper, ryo-guard, ryo-audit)"
APP_DIR="$HOME/.local/share/ryo"
mkdir -p "$APP_DIR" "$HOME/.local/bin" "$HOME/.config/ryo/prompts" "$HOME/.local/state/ryo" "$HOME/.freehand"
chmod 700 "$HOME/.local/state/ryo" "$HOME/.freehand"

rm -rf "$APP_DIR/src"
cp -R "$SCRIPT_DIR/src" "$APP_DIR/src"
install -m 644 "$SCRIPT_DIR/pyproject.toml" "$APP_DIR/pyproject.toml"
install -m 644 "$SCRIPT_DIR/README.md"      "$APP_DIR/README.md"

# Единственный механизм установки entrypoints из pyproject.toml
uv tool install --force --python python3 "$APP_DIR"
ryo fh addons sync

if [[ ! -f "$HOME/.config/ryo/presets.toml" ]]; then
  install -m 644 "$SCRIPT_DIR/config/presets.toml" "$HOME/.config/ryo/presets.toml"
else
  warn "~/.config/ryo/presets.toml уже существует — оставлен без изменений (шаблон: $SCRIPT_DIR/config/presets.toml)"
fi

for pfile in agent.md chat.md; do
  if [[ ! -f "$HOME/.config/ryo/prompts/$pfile" ]]; then
    install -m 644 "$SCRIPT_DIR/config/prompts/$pfile" "$HOME/.config/ryo/prompts/$pfile"
  else
    warn "~/.config/ryo/prompts/$pfile уже существует — оставлен без изменений (шаблон: $SCRIPT_DIR/config/prompts/$pfile)"
  fi
done
ok "Пакет ryo установлен через uv tool (entrypoints в ~/.local/bin)"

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

append_rc_block() {
  local rc="$1"
  local extra="${2:-}"
  [[ -f "$rc" ]] || return 0
  if ! grep -q '# >>> ryo >>>' "$rc"; then
    {
      printf '\n# >>> ryo >>>\n'
      printf 'export PATH="$HOME/.local/bin:$HOME/.magnitude/bin:$PATH"\n'
      [[ -n "$extra" ]] && printf '%s\n' "$extra"
      printf '# <<< ryo <<<\n'
    } >> "$rc"
  fi
}

append_rc_block "$HOME/.bashrc"
append_rc_block "$HOME/.zshrc" 'fpath=("$HOME/.local/share/zsh/site-functions" $fpath)'

install -m 644 "$SCRIPT_DIR/desktop/ryo-freehand.desktop" "$HOME/.local/share/applications/ryo-freehand.desktop"
install -m 644 "$SCRIPT_DIR/desktop/ryo-comfyui.desktop"  "$HOME/.local/share/applications/ryo-comfyui.desktop"
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
ok "Автодополнение и .desktop ярлыки установлены"

# -----------------------------------------------------------------------------
# 7. Настройка sudoers (точечный allowlist по умолчанию; --full-sudo опционально)
# -----------------------------------------------------------------------------
step "7/10 Настройка /etc/sudoers.d/90-ryo для $(whoami)"
if (( SKIP_SUDOERS == 1 )); then
  warn "Пропущено (--skip-sudoers)"
else
  mkdir -p -m 700 "$HOME/.cache/ryo/tmp"
  SUDOERS_TMP="$(mktemp "$HOME/.cache/ryo/tmp/ryo-tmp-sudoers.XXXXXX")"
  trap 'rm -f -- "$SUDOERS_TMP"' EXIT
  ME="$(whoami)"
  if (( FULL_SUDO == 1 )); then
    warn "Включён --full-sudo: NOPASSWD: ALL (используй на свой риск)"
    printf '%s ALL=(ALL:ALL) NOPASSWD: ALL\n' "$ME" > "$SUDOERS_TMP"
  else
    # Точечный список системных утилит Arch/Ryoku — без пароля для штатного администрирования,
    # без бессловесного root на rm/dd/mkfs/bash.
    cat > "$SUDOERS_TMP" <<EOF
Cmnd_Alias RYO_ADMIN = \\
    /usr/bin/pacman, \\
    /usr/bin/systemctl, \\
    /usr/bin/journalctl, \\
    /usr/bin/loginctl, \\
    /usr/bin/dmesg, \\
    /usr/bin/ip, \\
    /usr/bin/nmcli, \\
    /usr/bin/ufw, \\
    /usr/bin/sysctl, \\
    /usr/bin/modprobe, \\
    /usr/bin/nvidia-smi, \\
    /usr/bin/nvidia-settings
$ME ALL=(root) NOPASSWD: RYO_ADMIN
EOF
  fi
  chmod 440 "$SUDOERS_TMP"
  if sudo visudo -cf "$SUDOERS_TMP" >/dev/null 2>&1; then
    sudo install -m 440 -o root -g root "$SUDOERS_TMP" /etc/sudoers.d/90-ryo
    ok "/etc/sudoers.d/90-ryo проверен через visudo и установлен"
  else
    rm -f "$SUDOERS_TMP"
    fail "Проверка visudo не пройдена — sudoers не изменён"
  fi
  rm -f "$SUDOERS_TMP"
  trap - EXIT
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

  # Единый вызов с --extra-index-url cu128, чтобы requirements.txt не перетёр CUDA 12.8 сборку PyTorch
  uv pip install --python "$COMFY_DIR/.venv/bin/python" \
    --extra-index-url https://download.pytorch.org/whl/cu128 \
    --index-strategy unsafe-best-match \
    torch torchvision torchaudio -r "$COMFY_DIR/requirements.txt"

  # Верификация поддержки CUDA и Blackwell sm_120
  if "$COMFY_DIR/.venv/bin/python" -c "import torch; cap = torch.cuda.get_device_capability(0) if torch.cuda.is_available() else None; print(f'torch={torch.__version__} cuda={torch.version.cuda} avail={torch.cuda.is_available()} cap={cap}'); assert torch.version.cuda and torch.version.cuda.startswith(('12.8','12.9','13.'))"; then
    ok "PyTorch CUDA 12.8+ проверен в окружении ComfyUI"
  else
    warn "Проверь сборку PyTorch CUDA для RTX 5070 (sm_120) в $COMFY_DIR/.venv"
  fi

  mkdir -p "$COMFY_DIR/custom_nodes"
  if [[ ! -d "$COMFY_DIR/custom_nodes/ComfyUI-Manager/.git" ]]; then
    git clone --depth 1 https://github.com/ltdrdata/ComfyUI-Manager.git \
      "$COMFY_DIR/custom_nodes/ComfyUI-Manager"
  fi
  if [[ -f "$COMFY_DIR/custom_nodes/ComfyUI-Manager/requirements.txt" ]]; then
    uv pip install --python "$COMFY_DIR/.venv/bin/python" \
      --extra-index-url https://download.pytorch.org/whl/cu128 \
      --index-strategy unsafe-best-match \
      -r "$COMFY_DIR/custom_nodes/ComfyUI-Manager/requirements.txt"
  fi
  ok "ComfyUI + ComfyUI-Manager готовы в $COMFY_DIR"
fi

# -----------------------------------------------------------------------------
# 9. Установка systemd --user сервисов + lingering
# -----------------------------------------------------------------------------
step "9/10 Установка и запуск systemd --user сервисов"
UNIT_DIR="$HOME/.config/systemd/user"
mkdir -p "$UNIT_DIR"

install -m 644 "$SCRIPT_DIR/systemd/magnitude.service"    "$UNIT_DIR/magnitude.service"
install -m 644 "$SCRIPT_DIR/systemd/ryo-freehand.service" "$UNIT_DIR/ryo-freehand.service"
install -m 644 "$SCRIPT_DIR/systemd/ryo-comfyui.service"  "$UNIT_DIR/ryo-comfyui.service"

systemctl --user daemon-reload
if command -v loginctl >/dev/null 2>&1; then
  loginctl enable-linger "$(whoami)" 2>/dev/null || warn "Не удалось включить lingering (sudo loginctl enable-linger $(whoami) для автозапуска до входа)"
fi
if [[ -f "$HOME/.config/ryo/engine-off" ]]; then
  ok "Локальные движки отключены. Magnitude не запускается."
elif [[ -f "$HOME/.config/ryo/basalt-selected" ]]; then
  ok "Выбран Basalt. Magnitude не запускается."
else
  systemctl --user enable --now magnitude.service

  MAG_READY=0
  for _ in $(seq 1 60); do
    if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:10100/health', timeout=0.6)" 2>/dev/null \
       || python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:10100/inference/v1/models', timeout=0.6)" 2>/dev/null; then
      MAG_READY=1
      break
    fi
    sleep 0.5
  done
  if (( MAG_READY == 0 )); then
    warn "Magnitude не ответил за 30 секунд. Проверь логи: journalctl --user -u magnitude -n 40"
  else
    magnitude memory set --vram-reserve 2G || warn "Не удалось применить vram-reserve (выполни позже: ryo set vram 2G)"
  fi

fi
if [[ ! -f "$HOME/.config/ryo/engine-off" ]]; then
  ryo preset agent --no-load || true
fi

systemctl --user enable --now ryo-freehand.service
systemctl --user disable ryo-comfyui.service >/dev/null 2>&1 || true

ok "FreeHand настроен. Проверить локальный движок: ryo engine status"

# -----------------------------------------------------------------------------
# 10. Проверка ресурсов и скачивание Qwen4-35B-A3B-Uncensored (AD-IQ3_S, 31.1 GB)
# -----------------------------------------------------------------------------
step "10/10 Модель Qwen4-35B-A3B-Uncensored (AD-IQ3_S, 31.1 GB)"
if [[ -f "$HOME/.config/ryo/engine-off" ]]; then
  ok "Сохранён режим FreeHand без локальных движков. Модели не скачивались."
elif [[ -f "$HOME/.config/ryo/basalt-selected" ]]; then
  ok "Сохранён выбор Basalt. Модели не скачивались."
elif (( ! WITH_MODEL )); then
  ok "Модель не скачивалась. При необходимости выполни:"
  echo "  ryo pull $MODEL_REF"
  echo "  ryo preset agent"
else
  FREE_GB="$(python3 -c 'import shutil, pathlib; print(int(shutil.disk_usage(pathlib.Path.home()).free / (1024**3)))')"
  if (( FREE_GB < 38 )); then
    warn "На диске свободно только ${FREE_GB} GB (нужно >= 38 GB для Qwen4 AD-IQ3_S + кэша)."
    read -r -p "Всё равно продолжить скачивание? [y/N]: " ans
    if [[ "${ans,,}" != "y" ]]; then
      warn "Пропущено. Освободи место и выполни: ryo pull $MODEL_REF && ryo preset agent"
      WITH_MODEL=0
    fi
  fi
  if (( WITH_MODEL )); then
    ryo pull "$MODEL_REF"
    ryo preset agent
  fi
fi

printf "\n${BOLD}${GREEN}Установка ryo v%s завершена!${OFF}\n" "$(python3 -c 'import sys, tomllib; print(tomllib.load(open(sys.argv[1], "rb"))["project"]["version"])' "$SCRIPT_DIR/pyproject.toml" 2>/dev/null || echo '')"
printf "Открой новый терминал и попробуй:\n"
printf "  ${BOLD}ryo doctor${OFF}   — диагностика всего стека (GPU, RAM, диск, sudo, guard, ComfyUI)\n"
printf "  ${BOLD}ryo status${OFF}   — статус GPU, VRAM и сервисов\n"
printf "  ${BOLD}ryo${OFF}          — открыть FreeHand Web\n"
printf "  ${BOLD}ryo menu${OFF}     — интерактивное меню управления\n"
printf "  ${BOLD}ryo bench${OFF}    — замерить скорость на RTX 5070\n"
printf "  ${BOLD}ryo comfy${OFF}    — выгрузить LLM и открыть ComfyUI\n"
printf "\nГотовые сниппеты для Hyprland и Waybar: ${BOLD}desktop/hyprland-example.conf${OFF} и ${BOLD}desktop/waybar-example.jsonc${OFF}\n\n"
