#!/usr/bin/env bash
# The lab of a walk (Agent State NS-54.25), sourced by scripts/ci/<kind>/walk-lab.sh and run in the project's checkout: build
# the app with the kind's build.sh, start the server of ci.yaml (test_server, or walk_lab.server) beside it, install the app
# fresh, open it.
# Gets WALK_LAB_FILE (the facts), _TARGET and _DEVICE (space-separated, in the same order), _NAME and _PORT (the server's),
# and _SERVER=none for the app alone.
# The sourcing script sets `kind` (its folder) and walk_lab_app <target>: the debug app(s) that build.sh left, and 2 for a
# target the kind has no app for.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fail() { echo "walk-lab: $*" >&2; exit 1; }
: "${WALK_LAB_FILE:?}"
read -r -a targets <<< "${WALK_LAB_TARGET:-}" || true
read -r -a devices <<< "${WALK_LAB_DEVICE:-}" || true
test "${#targets[@]}" = "${#devices[@]}" || fail "WALK_LAB_TARGET and WALK_LAB_DEVICE differ in length"
cd "$(git rev-parse --show-toplevel)"
work="${PWD}/.scratch/walk-lab"
# The build output stays in this folder, so it is still there when the next walk has nothing to build.
export CI_OUT="${work}/out" CI_BUILD_CONFIGURATION=debug
unset CI_OPTIONS_JSON
mkdir -p "${CI_OUT}" "$(dirname "${WALK_LAB_FILE}")"
rm -f "${WALK_LAB_FILE:?}" "${work:?}/server-facts"

# What the app is built from: the files of the checkout as they are (committed, changed or new) without documents, tests,
# tools and .ci. Prints nothing when that cannot be told, and then the app is built.
stamp() {
  local index="${work}/index" paths
  paths=(. ':(exclude,glob)*.md' ':(exclude)docs' ':(exclude)test' ':(exclude)tests' ':(exclude)integration_test'
    ':(exclude)test_driver' ':(exclude)tool' ':(exclude)tools' ':(exclude).ci' ':(exclude,glob)**/.scratch/**'
    ':(exclude,glob)**/src/test/**' ':(exclude,glob)**/src/androidTest/**' ':(exclude,glob)**/*Tests/**')
  rm -f "${index:?}"
  cp -p "$(git rev-parse --git-path index)" "${index}" || return 0  # -p: git trusts an entry older than its index
  # git add refuses a named path that is ignored, so it gets only this one, as a pattern
  GIT_INDEX_FILE="${index}" git add -A -- . ':(exclude,glob)**/.scratch/**' > /dev/null || return 0
  GIT_INDEX_FILE="${index}" git ls-files -s -- "${paths[@]}" > "${work}/sources" || return 0
  if grep -q '^160000 ' "${work}/sources"; then return 0; fi  # a submodule's own changes are not seen
  git hash-object --stdin < "${work}/sources"
}

# The one debug app of a target; nothing and 1 when there is none or more than one.
app_of() {
  local found
  found="$(walk_lab_app "$1")"
  test -n "${found}" && test "$(printf '%s\n' "${found}" | wc -l)" -eq 1 || return 1
  printf '%s\n' "${found}"
}

build() {
  local target old
  for target in "$@"; do
    rm -f "${work:?}/${target:?}.stamp"
    # an app of an earlier build (renamed since) is not taken for this one
    while IFS= read -r old; do test -z "${old}" || rm -rf -- "${old:?}"; done <<< "$(walk_lab_app "${target}")"
    CI_PRODUCT_TARGET="${target}" bash "${kind}/build.sh"
    test -z "${now}" || echo "${now}" > "${work}/${target}.stamp"
  done
}

serve() {
  if test -n "${standard}"; then  # test_server (NS-25.9): the same server the client's job test-server starts
    export COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-${WALK_LAB_NAME:?}}" TEST_SERVER_VARIANT=
    export TEST_SERVER_FIRST_PORT="${WALK_LAB_PORT:?}" TEST_SERVER_FACTS="${work}/server-facts"
    test -n "${TEST_SERVER_RESET:-}" || printf -v TEST_SERVER_RESET \
      'COMPOSE_PROJECT_NAME=%q TEST_SERVER_FIRST_PORT=%q TEST_SERVER_FACTS=%q python3 %q reset --dir %q' \
      "${COMPOSE_PROJECT_NAME}" "${TEST_SERVER_FIRST_PORT}" "${TEST_SERVER_FACTS}" "${here}/test_server.py" "${PWD}"
    export TEST_SERVER_RESET
    exec python3 "${here}/test_server.py" start
  fi
  export WALK_LAB_FILE="${work}/server-facts"
  if test -x "${server}"; then "./${server}"; else bash "./${server}"; fi
}

for target in ${targets[@]+"${targets[@]}"}; do
  walk_lab_app "${target}" > /dev/null || fail "no app for target ${target}"
done
server="$(python3 "${here}/ci_yaml.py" get walk_lab.server)"
standard="$(python3 "${here}/ci_yaml.py" get test_server.compose)$(python3 "${here}/ci_yaml.py" get test_server.start)"
ports=0  # the named ports of test_server, numbered from WALK_LAB_PORT
if test -n "${standard}"; then
  server=test_server
  ports="$(python3 "${here}/ci_yaml.py" get test_server.ports | grep -c . || true)"
fi
# The app for an agent on another machine: the server runs there.
if test "${WALK_LAB_SERVER:-}" = none; then server="" ports=0; fi

now="$(stamp)"
# An old source-only stamp may refer to an unsigned simulator app.
if test -n "${now}" && test "${kind##*/}" = xcode; then now="adhoc-${now}"; fi
changed=()
for target in ${targets[@]+"${targets[@]}"}; do
  if test -n "${now}" && test "$(cat "${work}/${target}.stamp" 2>/dev/null)" = "${now}" && app_of "${target}" > /dev/null; then
    echo "walk-lab: ${target}: the sources did not change, not built"
  else
    echo "walk-lab: ${target}: building (log ${work}/build.log)"
    changed+=("${target}")
  fi
done

# The build and the server each get a process group of their own, so the failure of one ends all of the other.
build_pid="" server_pid=""
end_group() { test -z "$1" || kill -- "-$1" 2>/dev/null || true; }
trap 'end_group "${build_pid}"; end_group "${server_pid}"' EXIT
trap 'exit 143' HUP INT TERM
set -m
if test "${#changed[@]}" -gt 0; then
  build "${changed[@]+"${changed[@]}"}" > "${work}/build.log" 2>&1 < /dev/null &
  build_pid=$!
fi
if test -n "${server}"; then
  echo "walk-lab: server ${server} (log ${work}/server.log)"
  serve > "${work}/server.log" 2>&1 < /dev/null &
  server_pid=$!
fi
set +m

# ended <pid> <log> <what failed>: false while it runs; a failure ends the operation with the last lines of its log.
ended() {
  if kill -0 "$1" 2>/dev/null; then return 1; fi
  wait "$1" || { tail -n 30 "$2" >&2; fail "$3, see $2"; }
}
building="${build_pid}" serving="${server_pid}"
while test -n "${building}${serving}"; do
  # a finished build's group is left alone: build daemons (Gradle) stay for the next build
  if test -n "${building}" && ended "${building}" "${work}/build.log" "the app did not build"; then building="" build_pid=""; fi
  # the server's group is ended with this script: what it leaves in the background ends with the job
  if test -n "${serving}" && ended "${serving}" "${work}/server.log" "the server (${server}) failed"; then serving=""; fi
  test -z "${building}${serving}" || sleep 1
done

# A device may still be starting. No activity resolves before user 0 is unlocked, which is after sys.boot_completed.
booted() {
  local waited=0
  until test "$(adb -s "$1" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = 1 \
    && test "$(adb -s "$1" shell am get-started-user-state 0 2>/dev/null | tr -d '\r')" = RUNNING_UNLOCKED; do
    test "${waited}" -lt 600 || fail "emulator $1 did not start or stayed locked"
    sleep 2; waited=$((waited + 2))
  done
}

# open_app <target> <app> <device>: removes, installs and opens it; sets id to the app id read from the built app.
open_app() {
  local component
  if test "$1" = ios; then
    id="$(python3 -c 'import plistlib, sys; print(plistlib.load(open(sys.argv[1], "rb"))["CFBundleIdentifier"])' "$2/Info.plist")"
    xcrun simctl bootstatus "$3" -b > /dev/null || fail "simulator $3 did not start"
    xcrun simctl uninstall "$3" "${id}" > /dev/null 2>&1 || true
    xcrun simctl install "$3" "$2" || fail "not installed on simulator $3"
    xcrun simctl launch "$3" "${id}" > /dev/null || fail "not opened on simulator $3"
  else
    id="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["applicationId"])' "$(dirname "$2")/output-metadata.json")"
    booted "$3"
    local port
    for ((port = ${WALK_LAB_PORT:-0}; port < ${WALK_LAB_PORT:-0} + ports; port++)); do
      adb -s "$3" reverse "tcp:${port}" "tcp:${port}" > /dev/null || fail "port ${port} not forwarded to emulator $3"
    done
    adb -s "$3" uninstall "${id}" > /dev/null 2>&1 || true  # not installed; a failed removal fails the install
    adb -s "$3" install "$2" > /dev/null || fail "not installed on emulator $3"
    component="$(adb -s "$3" shell cmd package resolve-activity --brief -a android.intent.action.MAIN \
      -c android.intent.category.LAUNCHER "${id}" | tr -d '\r' | tail -n 1)"
    [[ "${component}" == */* ]] || fail "${id} has no activity to open"
    # am exits 0 also when it could not start the activity
    [[ "$(adb -s "$3" shell am start -W -n "${component}")" == *"Status: ok"* ]] || fail "not opened on emulator $3"
  fi
}

: > "${work}/facts"
for ((i = 0; i < ${#targets[@]}; i++)); do
  target="${targets[$i]}" device="${devices[$i]}"
  app="$(app_of "${target}")" || fail "not one debug app of ${target} after the build: $(walk_lab_app "${target}" | tr '\n' ' ')"
  open_app "${target}" "${app}" "${device}"
  echo "App ${id} (${target}), installed fresh and open on device ${device}" >> "${work}/facts"
done
test ! -f "${work}/server-facts" || cat "${work}/server-facts" >> "${work}/facts"
cp "${work}/facts" "${WALK_LAB_FILE}"
echo "walk-lab: ready"
