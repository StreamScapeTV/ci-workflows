#!/usr/bin/env bash
# The screenshots stage of flutter, xcode and gradle (Agent State NS-55), in the project's checkout: screenshots_job.py
# runs the drawing script ($2 for a project with tools/screenshots/app.dart, else tools/screenshots.sh), uploads the pictures and, with CI_SCREENSHOT_JOB, AGENT_STATE_URL and
# AGENT_STATE_KEY, reads and reports the job. The target is CI_PRODUCT_TARGET, else $1. Exit 78 without a drawing script,
# 124 when the stage runs into its time limit.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# The limit needs process groups, which Windows has not; there only the job's own time limit ends it.
case "$(uname -s)" in MINGW*|MSYS*|CYGWIN*) exec python3 "${here}/screenshots_job.py" "$@" ;; esac
# Under the job's 180 minutes and above a whole app's 95 (ASS#1056), so the stage ends itself and says why.
PYTHONUNBUFFERED=1 exec python3 "${here}/xcode/time_limit.py" --seconds "${SCREENSHOTS_LIMIT_SECONDS:-9000}" \
  --name "the screenshots stage" --keep-stderr -- python3 "${here}/screenshots_job.py" "$@"
