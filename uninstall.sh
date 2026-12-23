#!/usr/bin/env bash
# Safe, scoped removal of ryo; the standalone helper needs no installed package.
set -euo pipefail
if [[ "$(id -u)" -eq 0 ]]; then
  echo "Ошибка: запускай uninstall.sh от обычного пользователя (не через sudo)." >&2
  exit 1
fi
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
exec python3 -I "$SCRIPT_DIR/src/ryo/uninstall.py" "$@"
