#!/usr/bin/env bash
# 用正確的 Python 執行 Skill 腳本：TW_PYTHON 環境變數 > 專案作者的 conda 環境 > python3
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
if [[ -n "${TW_PYTHON:-}" ]]; then PY="$TW_PYTHON"
elif [[ -x "$HOME/miniforge3/envs/stock/bin/python" ]]; then PY="$HOME/miniforge3/envs/stock/bin/python"
else PY="python3"; fi
script="$1"; shift
exec "$PY" "$DIR/$script" "$@"
