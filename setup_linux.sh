#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if ! command -v python3 >/dev/null 2>&1; then
  echo "Python 3.10+ is required. Install python3 and python3-venv with your distribution package manager."
  exit 1
fi
python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' || {
  echo "Python 3.10 or newer is required."
  exit 1
}
python3 -m venv .venv || {
  echo "Could not create .venv. On Ubuntu/Debian install python3-venv; on Fedora install python3-virtualenv or python3."
  exit 1
}
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m playwright install chromium
echo "Setup complete. Run ./run_linux.sh to start the dashboard."
echo "If Chromium reports missing shared libraries, run: .venv/bin/python -m playwright install-deps chromium"
