#!/usr/bin/env bash
# Python quality (docs/convention-ci.md, "Quality stage"): the common analyzers, ruff and vulture with the
# project's pyproject.toml (ruff skips the git-ignored paths itself, vulture reads the tracked files), and import-linter when the project has an import-linter configuration.
set -euo pipefail
. "$(dirname "$0")/../quality-common.sh"
quality_common python
python3 -m venv .venv && . .venv/bin/activate
pip install --quiet ruff vulture import-linter || echo "quality: could not install ruff, vulture, import-linter"
quality_run ruff sarif "0" ruff -- check --output-format sarif --exit-zero .
quality_run_tracked vulture vulture "0 3" '*.py' vulture -- --exclude '*/.venv/*,*/node_modules/*,*/build/*' @files
if test -f .importlinter || grep -Eqs '^\[(tool\.)?importlinter' pyproject.toml setup.cfg; then
  quality_run import-linter import-linter "0 1" lint-imports --
fi
quality_finish
