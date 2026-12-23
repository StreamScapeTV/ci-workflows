#!/usr/bin/env bash
# Python tests in a fresh venv with the project and its dev dependencies.
set -euo pipefail
git ls-files | grep -Eq '(^|/)(test_[^/]*|[^/]*_test)\.py$' || { echo "no tracked test files: nothing to test"; exit 78; }
python3 -m venv .venv && . .venv/bin/activate
if test -f requirements-dev.txt; then pip install --quiet -r requirements-dev.txt
elif test -f requirements-test.txt; then pip install --quiet -r requirements-test.txt
elif test -f requirements.txt; then pip install --quiet -r requirements.txt
elif test -f pyproject.toml || test -f setup.py; then pip install --quiet -e ".[dev]" || pip install --quiet -e .
fi
pip install --quiet pytest
python -m pytest -q
