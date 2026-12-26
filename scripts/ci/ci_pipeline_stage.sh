#!/usr/bin/env bash
# One stage of a pipeline job (.github/workflows/ci-pipeline.yml), run as the step of that stage:
#   ci_pipeline_stage.sh run <stage>     run the stage script now, write the result to the step output (result=passed|failed|skipped)
#   ci_pipeline_stage.sh start <stage>   run it in the background (lint, beside the build); returns at once
#   ci_pipeline_stage.sh wait <stage>    wait for a started stage and write its result to the step output
#   ci_pipeline_stage.sh own build       before the image build of a release: run only the project's own script, if it has one
# CI_IMAGE_BUILD=success|failure (run build): the image and chart build of a release decides the build (NS-51.8): the
# project's own script has run before it (own build), and no script runs.
# The stage script is the project's own tracked executable .ci/<stage>.sh, else <central>/scripts/ci/<kind>/<stage>.sh, run in
# the source checkout. Its output goes only to $RUNNER_TEMP/ci-work/stage-<stage>.log (streamed to Loki by its own stream), never
# to the Actions log; its report lines go to report-<stage>.log (CI_REPORT_FILE). Exit 78 is skipped, which counts as passed for the later stages (Agent State NS-47.6). This script
# exits 0 whatever the stage did: the verdict steps and the last step of the job decide the job. The stage environment
# (CI_PRODUCT_TARGET, CI_SCHEME, CI_VERSION, ...) is already exported by the workflow; KIND names the kind.
# Env: KIND, RUNNER_TEMP, GITHUB_WORKSPACE (checkout of central at central-ci, source at source), GITHUB_OUTPUT, AUTH_HOME, GIT_CONFIG_PATH.
set -uo pipefail
mode="${1:-}"; stage="${2:-}"
[[ "${mode}" =~ ^(run|start|wait|own)$ && "${stage}" =~ ^(lint|build|test|release)$ ]] || { echo "usage: ci_pipeline_stage.sh run|start|wait <stage> | own build" >&2; exit 2; }
[[ "${KIND:-}" =~ ^(flutter|xcode|swiftpm|gradle|node|python|dotnet)$ ]] || { echo "unknown kind" >&2; exit 2; }
work="${RUNNER_TEMP}/ci-work"; log="${work}/stage-${stage}.log"; result="${work}/result-${stage}"
workspace="${GITHUB_WORKSPACE:-$(pwd)}"; central="${workspace}/central-ci"; source_dir="${workspace}/source"
mkdir -p "${work}" "${RUNNER_TEMP}/ci-out"; touch "${log}" && chmod 600 "${log}"

report() { echo "${stage}: $1"; echo "result=$1" >> "${GITHUB_OUTPUT}"; }

run_stage() {
  local script="${central}/scripts/ci/${KIND}/${stage}.sh" code
  if test "${stage}" = release && test "${RELEASE_CHECK:-}" = true; then
    # release-check (NS-50.16): the shared script that stops before the upload, never the project's .ci/release.sh
    script="${central}/scripts/ci/${KIND}/release-check.sh"
  elif git -C "${source_dir}" ls-files -s -- ".ci/${stage}.sh" | grep -q '^100755 '; then
    script="./.ci/${stage}.sh"; echo "the project's own .ci/${stage}.sh overrides the standard step" >> "${log}"
  fi
  if test "${mode}" = own && test "${script}" != "./.ci/${stage}.sh"; then script=true; fi  # the image build is the build
  export CI_OUT="${RUNNER_TEMP}/ci-out"
  # The report lines of the step go to their own file, a stream of its own (NS-37.6); a release step writes none. The
  # project's own script calls CI_REPORT_TOOL (NS-37.8).
  unset CI_REPORT_FILE
  export CI_REPORT_TOOL="${central}/scripts/ci/report_lines.py"
  if test "${stage}" != release; then export CI_REPORT_FILE="${work}/report-${stage}.log"; fi
  (
    cd "${source_dir}" || exit 2
    if test -n "${AUTH_HOME:-}"; then export HOME="${AUTH_HOME}"; fi
    if test -n "${GIT_CONFIG_PATH:-}"; then export GIT_CONFIG_GLOBAL="${GIT_CONFIG_PATH}" GIT_TERMINAL_PROMPT=0; fi
    export NSUnbufferedIO=YES
    # ci.yaml (docs/convention-ci.md): a file that cannot be read, or a secret it names that this stage needs and lacks, fails
    # the stage before its script. The release's secrets are checked by the workflow's own step, before any release step.
    if test "${stage}" != release; then
      python3 "${central}/scripts/ci/ci_yaml.py" require --github --kind "${KIND}" --stage "${stage}" || exit 1
    fi
    "${script}"
  ) >> "${log}" 2>&1
  code=$?
  # A register of secrets that cannot be read means the log is not sent: the stage did not pass (NS-37.12).
  if test -n "${CI_LOG_SECRETS_FILE:-}"; then python3 "${central}/scripts/ci/log_redact.py" check >> "${log}" 2>&1 || code=1; fi
  case "${code}" in 0) echo passed ;; 78) echo skipped ;; *) echo failed ;; esac > "${result}.tmp"
  mv "${result}.tmp" "${result}"
}

image_build() {
  if test -n "${CI_IMAGE_REFUSED:-}"; then
    echo "no image or chart was built: ${CI_IMAGE_REFUSED}" >> "${log}"
  else
    echo "the image and chart build above is part of this build: no script runs here" >> "${log}"
  fi
  if test "${CI_IMAGE_BUILD}" = success; then echo passed; else echo failed; fi > "${result}"
}

case "${mode}" in
  run|own)
    rm -f "${result}"
    if [[ "${stage}" = build && "${CI_IMAGE_BUILD:-}" =~ ^(success|failure)$ ]]; then image_build; else run_stage; fi
    report "$(cat "${result}")" ;;
  start) rm -f "${result}"; trap "" HUP; (run_stage) > /dev/null 2>&1 < /dev/null & echo "$!" > "${work}/pid-${stage}"; echo "${stage}: started in the background" ;;
  wait)
    pid="$(cat "${work}/pid-${stage}" 2>/dev/null || true)"
    # A started stage writes its result when it ends; one that died without a result is a failed stage.
    while test ! -f "${result}"; do
      if test -z "${pid}" || ! kill -0 "${pid}" 2>/dev/null; then test -f "${result}" || echo failed > "${result}"; break; fi
      sleep 1
    done
    report "$(cat "${result}")" ;;
esac
exit 0
