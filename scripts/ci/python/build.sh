#!/usr/bin/env bash
# Python distribution build, with the build tool in the job's one .venv (python-venv.sh; a machine's python3 may have no pip).
set -euo pipefail
test -f pyproject.toml || test -f setup.py || { echo "no pyproject.toml or setup.py: not a distribution, nothing to build"; exit 78; }
. "$(dirname "$0")/../python-venv.sh"
ci_venv build
python -m build
