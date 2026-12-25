#!/usr/bin/env bash
# The screenshots stage of flutter, xcode and gradle (Agent State NS-55), in the project's checkout: screenshots_job.py
# runs the project's tools/screenshots.sh, uploads the pictures and, with CI_SCREENSHOT_JOB, AGENT_STATE_URL and
# AGENT_STATE_KEY, reads and reports the job. The target is CI_PRODUCT_TARGET, else $1. Exit 78 without the script.
set -euo pipefail
exec python3 "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/screenshots_job.py" "$1"
