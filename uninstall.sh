#!/bin/sh
set -eu
exec python3 -I "$(dirname "$(realpath "$0")")/runtime.py" uninstall "$@"
