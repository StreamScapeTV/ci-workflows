#!/usr/bin/env bash
# Python lint, with ruff in the job's one .venv (python-venv.sh; a machine may have no pipx). Only a project with its own ruff configuration is linted
# (docs/convention-ci.md): ruff's default rule set changes with its releases, so without a configuration the stage is skipped.
set -euo pipefail
if ! { test -f ruff.toml || test -f .ruff.toml || grep -Eqs '^\[tool\.ruff' pyproject.toml; }; then
  echo "no ruff configuration (ruff.toml, .ruff.toml or [tool.ruff] in pyproject.toml): nothing to lint"; exit 78
fi
. "$(dirname "$0")/../python-venv.sh"
. "$(dirname "$0")/../report-common.sh"
ci_venv ruff
run_tool ruff check --output-format sarif --output-file "${report_dir}/ruff.sarif" .
report sarif "${report_dir}/ruff.sarif" --tool ruff
exit "${tool_code}"
