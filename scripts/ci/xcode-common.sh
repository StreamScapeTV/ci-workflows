#!/usr/bin/env bash
# Sourced by scripts/ci/xcode/{build,test,ui-test,release}.sh: which scheme and which destination, when the request names none.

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
