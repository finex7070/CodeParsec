#!/usr/bin/env bash
# Sourced by the scripts in this folder. Sets CP_PY to a usable Python and puts the engine on PYTHONPATH.
# Prefers the engine's own environment; falls back to a system Python 3.11 or newer.

# `pwd -W` gives the Windows form in Git Bash, which native Python needs on PYTHONPATH; elsewhere plain `pwd`.
cp_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && { pwd -W 2>/dev/null || pwd; })"
cp_home="${CODEPARSEC_HOME:-$HOME/.codeparsec}"

CP_PY=""
if [ -x "$cp_home/venv/Scripts/python.exe" ]; then
  CP_PY="$cp_home/venv/Scripts/python.exe"
elif [ -x "$cp_home/venv/bin/python" ]; then
  CP_PY="$cp_home/venv/bin/python"
else
  # `python3` on Windows can be the Store placeholder, which fails this version check.
  for candidate in python3 python py; do
    if "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1; then
      CP_PY="$candidate"
      break
    fi
  done
fi

export PYTHONPATH="$cp_root/lib"
export PYTHONUTF8=1
