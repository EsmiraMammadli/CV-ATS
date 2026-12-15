#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
python -m compileall -q .
python scripts/check_js.py
for script in deploy.sh scripts/*.sh scripts/prod/*.sh; do bash -n "$script"; done
python -m pytest -q
