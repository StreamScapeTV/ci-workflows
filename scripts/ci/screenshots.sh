#!/usr/bin/env bash
# The screenshots stage of flutter, xcode and gradle (Agent State NS-55): the project's tools/screenshots.sh draws
# OUT_DIR/<device>/<route>.png with made-up data, then screenshots_upload.py puts the pictures into the bucket. The
# routes asked for are CI_TEST_SELECTORS, the target CI_PRODUCT_TARGET (else $1). A screen that fails fails the stage,
# and the pictures that worked are uploaded all the same. Exit 78 without the project's script. With
# options.screenshot_steps (NS-55.8) the project's script gets them as the JSON file SCREENSHOT_STEPS names and draws
# those steps instead of every screen.
# shellcheck disable=SC2154  # report_dir comes from report-common.sh
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "${here}/report-common.sh"
target="${CI_PRODUCT_TARGET:-$1}"
if ! test -x tools/screenshots.sh; then echo "the project has no executable tools/screenshots.sh"; exit 78; fi
# A bucket that takes no picture is known now, not after half an hour of drawing.
python3 "${here}/screenshots_upload.py" --check
read -r -a routes <<< "${CI_TEST_SELECTORS:-}"
out="${CI_OUT:?}/screenshots"
rm -rf -- "${out:?}"
mkdir -p "${out}"
steps="${CI_OUT}/screenshot-steps.json"
rm -f -- "${steps:?}"
python3 -c 'import json, os, sys
options = json.loads(os.environ.get("CI_OPTIONS_JSON") or "{}")
# An issue without a step that has a route draws nothing: an empty list, not every screen.
if options.get("screenshot_issue") or options.get("screenshot_steps"):
    json.dump(options.get("screenshot_steps") or [], open(sys.argv[1], "w"))' "${steps}"
if test -f "${steps}"; then export SCREENSHOT_STEPS="${steps}"; else unset SCREENSHOT_STEPS; fi

# The bucket's key is for the upload alone, never for the project's code.
code=0
env -u S3_ENDPOINT -u S3_BUCKET -u S3_REGION -u S3_GITHUB_TRANSPORT_ACCESS_KEY \
  -u S3_GITHUB_TRANSPORT_SECRET_KEY tools/screenshots.sh "${target}" "${out}" ${routes[@]+"${routes[@]}"} 2>&1 |
  tee "${report_dir}/screenshots.log" || code=$?
# Every "FAIL <screen>: <why>" line is a failure of the job's result.
while IFS= read -r line; do
  report line error --rule screenshots "${line#FAIL }"
done < <(grep '^FAIL ' "${report_dir}/screenshots.log" || true)

# A whole run that drew everything also moves away the pictures of screens that are gone.
whole=""
if test "${#routes[@]}" = 0 && test ! -f "${steps}" && test "${code}" = 0; then whole=--whole; fi
python3 "${here}/screenshots_upload.py" "${out}" ${whole:+"${whole}"} 2>&1 |
  tee "${report_dir}/upload.log" || code=1
# So is every picture that could not be uploaded.
while IFS= read -r line; do
  report line error --rule screenshots "${line#FAIL }"
done < <(grep '^FAIL upload ' "${report_dir}/upload.log" || true)
exit "${code}"
