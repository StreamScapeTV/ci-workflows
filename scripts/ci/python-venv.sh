#!/usr/bin/env bash
# Sourced helper: ONE .venv per job (docs/convention-ci.md, "One pipeline job"). The stages of a pipeline job (lint, build,
# test) share it: the first creates it, the others reuse it and only add the packages they need. Creation and installs are
# serialized, so two jobs that run at once in one folder never race. A stage run alone creates the venv as before. Activates the venv.
. "$(dirname "${BASH_SOURCE[0]}")/ci-lock.sh"
ci_venv() { # <pip install arguments>: create .venv unless there is one, install the arguments in it, activate it
  ci_lock venv || return 1
  local code=0
  { test -f .venv/bin/activate || python3 -m venv .venv; } && . .venv/bin/activate && pip install --quiet "$@" || code=$?
  ci_unlock venv; return "${code}"
}
