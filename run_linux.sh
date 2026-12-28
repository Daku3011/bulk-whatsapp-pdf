#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ ! -x ".venv/bin/python" ]]; then
  echo "Environment is missing. Run ./setup_linux.sh first."
  exit 1
fi
exec .venv/bin/python app.py
