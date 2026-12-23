#!/usr/bin/env bash
# Python lint, with ruff in a venv (a machine may have no pipx).
set -euo pipefail
python3 -m venv .venv && . .venv/bin/activate
pip install --quiet ruff
ruff check .
