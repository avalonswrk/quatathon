#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

echo "=================================================="
echo "  PRISM - One-Click Setup & Launch (Linux)"
echo "=================================================="
echo

if [[ ! -f "app.py" || ! -f "requirements.txt" ]]; then
  echo "[ERROR] Put run.sh inside the project folder next to app.py and requirements.txt."
  read -r -p "Press Enter to close..." _ || true
  exit 1
fi

find_python() {
  for cmd in python3.12 python3.11 python3.13 python3.10 python3 python; do
    if command -v "$cmd" >/dev/null 2>&1; then
      if "$cmd" -c "import sys; raise SystemExit(0 if (3, 10) <= sys.version_info[:2] <= (3, 13) else 1)" >/dev/null 2>&1; then
        echo "$cmd"
        return 0
      fi
    fi
  done
  return 1
}

PY_CMD="$(find_python || true)"

if [[ -z "$PY_CMD" ]]; then
  echo "[1/4] Python 3.10-3.13 not found. Trying to install Python + venv..."
  if command -v apt-get >/dev/null 2>&1; then
    sudo apt-get update && sudo apt-get install -y python3 python3-venv python3-pip
  elif command -v dnf >/dev/null 2>&1; then
    sudo dnf install -y python3 python3-pip
  elif command -v pacman >/dev/null 2>&1; then
    sudo pacman -Sy --noconfirm python python-pip
  elif command -v zypper >/dev/null 2>&1; then
    sudo zypper install -y python3 python3-pip
  fi
  PY_CMD="$(find_python || true)"
fi

if [[ -z "$PY_CMD" ]]; then
  echo "[ERROR] Python 3.10-3.13 was not found. Install python3 and python3-venv, then run ./run.sh again."
  read -r -p "Press Enter to close..." _ || true
  exit 1
fi

echo "[1/4] Using Python: $PY_CMD ($("$PY_CMD" --version))"

if [[ ! -x ".venv/bin/python" ]]; then
  echo "[2/4] Creating virtual environment .venv..."
  if ! "$PY_CMD" -m venv .venv; then
    echo "[WARN] venv failed, trying to install python3-venv..."
    if command -v apt-get >/dev/null 2>&1; then
      sudo apt-get update && sudo apt-get install -y python3-venv
      "$PY_CMD" -m venv .venv
    else
      echo "[ERROR] Could not create .venv. Install the venv package for your Python."
      read -r -p "Press Enter to close..." _ || true
      exit 1
    fi
  fi
else
  echo "[2/4] Virtual environment .venv already exists."
fi

VENV_PY=".venv/bin/python"

if [[ ! -f ".venv/.deps_installed" ]]; then
  echo "[3/4] Installing dependencies from requirements.txt..."
  "$VENV_PY" -m pip install --upgrade pip
  "$VENV_PY" -m pip install -r requirements.txt
  echo "ok" > ".venv/.deps_installed"
else
  echo "[3/4] Dependencies already installed (delete .venv/.deps_installed to reinstall)."
fi

echo "[4/4] Starting PRISM at http://localhost:8501 ..."
echo "      Press Ctrl+C to stop."
echo
"$VENV_PY" -m streamlit run app.py
