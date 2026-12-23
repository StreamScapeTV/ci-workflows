#!/usr/bin/env bash
# Python distribution build, with the build tool in a venv (a machine's python3 may have no pip).
set -euo pipefail
test -f pyproject.toml || test -f setup.py || { echo "no pyproject.toml or setup.py: not a distribution, nothing to build"; exit 78; }
python3 -m venv .venv && . .venv/bin/activate
pip install --quiet build
python -m build
