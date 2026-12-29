#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

echo "=================================================="
echo "  PRISM - One-Click Setup & Launch (macOS)"
echo "=================================================="
echo

if [[ ! -f "app.py" || ! -f "requirements.txt" ]]; then
  echo "[ERROR] Put run.command inside the project folder next to app.py and requirements.txt."
  read -r -p "Press Enter to close..." _ || true
  exit 1
fi

find_python() {
  for cmd in \
    /opt/homebrew/bin/python3.12 \
    /opt/homebrew/bin/python3.11 \
    /opt/homebrew/bin/python3 \
    /usr/local/bin/python3.12 \
    /usr/local/bin/python3.11 \
    /usr/local/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \
    python3.12 python3.11 python3.13 python3.10 python3
  do
    if command -v "$cmd" >/dev/null 2>&1 || [[ -x "$cmd" ]]; then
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
  echo "[1/4] Python 3.10-3.13 not found."
  if command -v brew >/dev/null 2>&1; then
    echo "      Installing Python 3.12 via Homebrew..."
    brew install python@3.12
    PY_CMD="$(find_python || true)"
  else
    echo "      Downloading official Python 3.12.8 macOS universal2 installer..."
    PKG_PATH="/tmp/python-3.12.8-macos11.pkg"
    curl -fL "https://www.python.org/ftp/python/3.12.8/python-3.12.8-macos11.pkg" -o "$PKG_PATH"
    echo "      Opening installer (macOS may ask for your password)..."
    sudo installer -pkg "$PKG_PATH" -target / || open -W "$PKG_PATH"
    rm -f "$PKG_PATH"
    PY_CMD="$(find_python || true)"
  fi
fi

if [[ -z "$PY_CMD" ]]; then
  echo "[ERROR] Python 3.10-3.13 was not found. Install it from https://www.python.org/downloads/macos/ and run again."
  read -r -p "Press Enter to close..." _ || true
  exit 1
fi

echo "[1/4] Using Python: $PY_CMD ($("$PY_CMD" --version))"

if [[ ! -x ".venv/bin/python" ]]; then
  echo "[2/4] Creating virtual environment .venv..."
  "$PY_CMD" -m venv .venv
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
echo "      Keep this Terminal window open. Press Ctrl+C to stop."
echo
"$VENV_PY" -m streamlit run app.py
