#!/usr/bin/env bash
# Python tests in a fresh venv with the project and its dev dependencies.
set -euo pipefail
python3 -m venv .venv && . .venv/bin/activate
if test -f requirements-dev.txt; then pip install --quiet -r requirements-dev.txt; elif test -f requirements.txt; then pip install --quiet -r requirements.txt; else pip install --quiet -e ".[dev]"; fi
pip install --quiet pytest
python -m pytest -q
