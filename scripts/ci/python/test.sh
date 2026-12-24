#!/usr/bin/env bash
# Python tests in the job's one .venv (python-venv.sh): the build's venv is reused when present, else it is created.
set -euo pipefail
read -r -a selectors <<< "${CI_TEST_SELECTORS:-}"
test -n "${CI_TEST_SELECTORS:-}" || git ls-files | grep -Eq '(^|/)(test_[^/]*|[^/]*_test)\.py$' || { echo "no tracked test files: nothing to test"; exit 78; }
. "$(dirname "$0")/../python-venv.sh"
. "$(dirname "$0")/../report-common.sh"
ci_venv pytest
if test -f requirements-dev.txt; then pip install --quiet -r requirements-dev.txt
elif test -f requirements-test.txt; then pip install --quiet -r requirements-test.txt
elif test -f requirements.txt; then pip install --quiet -r requirements.txt
elif test -f pyproject.toml || test -f setup.py; then pip install --quiet -e ".[dev]" || pip install --quiet -e .
fi
run_tool python -m pytest -q -o junit_family=xunit1 "--junitxml=${report_dir}/pytest.xml" ${selectors[0]+--} "${selectors[@]+"${selectors[@]}"}"
report junit "${report_dir}/pytest.xml" --tool pytest
exit "${tool_code}"
