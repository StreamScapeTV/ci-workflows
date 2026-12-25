#!/usr/bin/env bash
# The project's own script of ci.yaml test.also (Agent State NS-50.15), run by flutter/test.sh after the tests passed. Its
# failure fails the stage (78 included: it does not skip it).
set -euo pipefail
also="$(python3 "$(dirname "$0")/ci_yaml.py" get test.also)"
test -n "${also}" || exit 0
cd "$(git rev-parse --show-toplevel)"
echo "test.also: ${also}"
code=0
if test -x "${also}"; then "./${also}" || code=$?; else bash "./${also}" || code=$?; fi
test "${code}" = 0 || { echo "test.also (${also}) failed with exit ${code}" >&2; exit 1; }
