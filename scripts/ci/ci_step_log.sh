#!/usr/bin/env bash
# Sourced by a workflow step as: source "${CI_STEP_LOG_SH}" <stage> "<step name>"
# Re-runs the calling step script under scripts/ci/ci_step_log.py so its output, exit code and duration are
# appended to $CI_LOG as '===== <stage>/<step> =====' (ci-workflows #1280). Does nothing inside the re-run.
if [ -z "${CI_STEP_LOG_ACTIVE:-}" ] && [ -f "${CI_STEP_LOG_PY:-}" ]; then
  exec env CI_STEP_LOG_ACTIVE=1 python3 "${CI_STEP_LOG_PY}" run --stage "$1" --step "$2" -- bash -e -o pipefail "$0"
fi
