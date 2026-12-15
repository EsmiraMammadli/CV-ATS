#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
python -m compileall -q .
python scripts/check_js.py
python -m pytest -q
