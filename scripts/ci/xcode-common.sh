#!/usr/bin/env bash
# Sourced by scripts/ci/xcode/{build,test,release}.sh: ci.yaml's settings (docs/convention-ci.md, "Xcode projects
# in ci.yaml"), the one call of xcodebuild, and which folder, scheme and destination, when the request names none.
# Without the keys of ci.yaml every command is the plain one.
xcode_ci_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
xcode_root="." xcode_plugins="" xcode_minutes="" xcode_test_seconds=""

# ci_yaml.py for the project's root.
xcode_yaml() { python3 "${xcode_ci_dir}/ci_yaml.py" "$@" --dir "${xcode_root}"; }

# Call in the project's root, before anything else: an unreadable ci.yaml fails here.
xcode_setup() {
  xcode_root="$(pwd)"
  xcode_plugins="$(xcode_yaml get xcode.package_plugins)"
  xcode_minutes="$(xcode_yaml get xcode.build_minutes)"
  xcode_test_seconds="$(xcode_yaml get xcode.test_seconds)"
  if test "${xcode_plugins}" = trusted && test -z "$(git ls-files -- '*Package.resolved')"; then
    echo "ci.yaml: xcode.package_plugins: trusted needs a tracked Package.resolved: only pinned packages run their plugins" >&2
    return 2
  fi
}

# Enter the folder of the project (ci.yaml xcode.folder, else found: ci_yaml_xcode.py).
xcode_enter() {
  local folder
  folder="$(xcode_yaml folder)" || return
  cd "${folder:-.}" || return
}

# The release's folder: xcode.folder, else as before ci.yaml: the root when it has ExportOptions.plist, else the folder of
# the one tracked ExportOptions.plist.
xcode_enter_release() {
  local given
  given="$(xcode_yaml get xcode.folder)" || return
  if test -n "${given}"; then xcode_enter; return; fi
  test -f ExportOptions.plist || cd "$(dirname "$(git ls-files '*/ExportOptions.plist')")"
}

# The tracked script a key of ci.yaml names, run in the project's root; nothing without the key. It may write report
# lines through CI_REPORT_TOOL. Needs report-common.sh.
xcode_hook() {
  local script code=0
  script="$(xcode_yaml get "$1")" || return
  test -n "${script}" || return 0
  echo "$1: ${script}"
  (
    cd "${xcode_root}" || exit 1
    export CI_REPORT_TOOL="${report_program}" CI_REPORT_FILE="${report_to}"
    unset SENTRY_AUTH_TOKEN
    if test -x "${script}"; then "./${script}"; else bash "./${script}"; fi
  ) || code=$?
  test "${code}" = 0 || { echo "$1 (${script}) failed with exit ${code}" >&2; return 1; }
}

# xcodebuild <action> <arguments...> with what ci.yaml adds: the plugins, the limit of one test and of the call.
xcodebuild_run() {
  local extra=()
  if test "${xcode_plugins}" = trusted && test "$1" != -exportArchive; then extra+=(-skipPackagePluginValidation); fi
  if test -n "${xcode_test_seconds}"; then
    case "$1" in
      test | test-without-building)
        extra+=(-test-timeouts-enabled YES -default-test-execution-time-allowance "${xcode_test_seconds}"
          -maximum-test-execution-time-allowance "$((xcode_test_seconds * 2))")
        ;;
    esac
  fi
  if test -z "${xcode_minutes}"; then
    xcodebuild "$@" ${extra[@]+"${extra[@]}"}
  else
    python3 "${xcode_ci_dir}/xcode/time_limit.py" --seconds "$((xcode_minutes * 60))" --report "${report_to:-}" -- \
      xcodebuild "$@" ${extra[@]+"${extra[@]}"}
  fi
}

# --- the local packages of ci.yaml xcode.packages: one workspace, one build, one test run on macOS (no simulator)

# The workspace of the packages named (default: all); sets xcode_workspace and xcode_tests (their test targets).
xcode_packages_prepare() {
  xcode_workspace="${CI_OUT}/package-tests.xcworkspace"
  xcode_tests="$(python3 "${xcode_ci_dir}/xcode/package_workspace.py" --root "${xcode_root}" \
    --workspace "${xcode_workspace}" "$@")" || return
}

# xcode_packages_ran <result> [--each]: fails the stage when the run executed no test (--each: none of a named package).
xcode_packages_ran() {
  local said
  said="$(python3 "${xcode_ci_dir}/xcode/tests_ran.py" "$@" <<< "${xcode_tests}")" && return
  echo "${said}" >&2
  report line error --rule no-test "${said}"
  tool_code=1
}

# xcode_packages_run <action> <result bundle> <arguments...>
xcode_packages_run() {
  local action="$1" bundle="$2"
  shift 2
  run_tool xcodebuild_run "${action}" -resultBundlePath "${bundle}" -workspace "${xcode_workspace}" -scheme PackageTests -destination platform=macOS -derivedDataPath "${CI_OUT}/dd" CODE_SIGNING_ALLOWED=NO "$@" ${CI_COMPILATION_CACHE_DIR:+COMPILATION_CACHE_ENABLE_CACHING=YES "COMPILATION_CACHE_CAS_PATH=${CI_COMPILATION_CACHE_DIR}"}
}

# CI_SCHEME, else the only shared scheme of the Xcode project in the current folder.
xcode_scheme() {
  if test -n "${CI_SCHEME:-}"; then printf '%s\n' "${CI_SCHEME}"; return; fi
  local file names=()
  for file in *.xcodeproj/xcshareddata/xcschemes/*.xcscheme; do
    if test -e "${file}"; then names+=("$(basename "${file}" .xcscheme)"); fi
  done
  if test "${#names[@]}" = 1; then printf '%s\n' "${names[0]}"; return; fi
  if test "${#names[@]}" = 0; then
    echo "no shared scheme in *.xcodeproj/xcshareddata/xcschemes: share one in Xcode, or name it (options.scheme)" >&2
  else
    echo "several shared schemes, name one (options.scheme): $(printf '%s, ' "${names[@]}" | sed 's/, $//')" >&2
  fi
  return 2
}

# The destination tests run on. A runner sets CI_DESTINATION to a fixed simulator name when the request names none, which
# the installed Xcode may not have, so with CI_OPTIONS_JSON (a runner's job) only options.destination counts as named;
# by hand CI_DESTINATION does. Else macOS for a macOS target, else the first iPhone (Apple TV for tvos) of the newest
# installed simulator runtime.
xcode_destination() {
  local given="${CI_DESTINATION:-}" os=iOS device=iPhone id
  if test -n "${CI_OPTIONS_JSON:-}"; then
    given="$(python3 -c 'import json, os; print(json.loads(os.environ["CI_OPTIONS_JSON"]).get("destination") or "")')"
  fi
  if test -n "${given}"; then printf '%s\n' "${given}"; return; fi
  case "${CI_PRODUCT_TARGET:-ios}" in
    ios) ;;
    tvos) os=tvOS; device="Apple TV" ;;
    *) echo "platform=macOS"; return ;;
  esac
  id="$(xcrun simctl list devices available | awk -v os="${os}" -v device="${device}" '
    /^-- / { on = ($2 == os); first = on; next }
    on && first && index($0, "    " device) == 1 && match($0, /\([0-9A-F]+-[0-9A-F-]+\)/) { id = substr($0, RSTART + 1, RLENGTH - 2); first = 0 }
    END { print id }')"
  test -n "${id}" || { echo "no available ${device} simulator on this machine" >&2; return 2; }
  printf 'platform=%s Simulator,id=%s\n' "${os}" "${id}"
}
