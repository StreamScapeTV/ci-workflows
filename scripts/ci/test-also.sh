#!/usr/bin/env bash
# The project's own script of ci.yaml test.also (Agent State NS-50.15), run by flutter/test.sh after the tests passed. Its
# failure fails the stage (78 included: it does not skip it) and is one failed test of the report. The script gets
# CI_REPORT_FILE and CI_REPORT_TOOL of the caller, so it can write its own lines (NS-37.8).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"  # absolute: the script changes the folder below
also="$(python3 "${here}/ci_yaml.py" get test.also)"
test -n "${also}" || exit 0
cd "$(git rev-parse --show-toplevel)"
echo "test.also: ${also}"
code=0
if test -x "${also}"; then "./${also}" || code=$?; else bash "./${also}" || code=$?; fi
test "${code}" != 0 || exit 0
message="test.also (${also}) failed with exit ${code}"
echo "${message}" >&2
python3 "${here}/report_lines.py" failed test.also "test.also (${also})" "${message}" || true
exit 1
