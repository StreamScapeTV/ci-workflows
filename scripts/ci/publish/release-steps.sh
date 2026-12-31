#!/usr/bin/env bash
# Sourced by release.sh: what ci.yaml's release: section adds (Agent State NS-50.15), the release check (NS-50.16) and the
# build and publish steps of each target. Uses release.sh's here, p, t, d, n, b and v, and release-part.sh.
# shellcheck disable=SC2034,SC2154  # set by release.sh, which sources this; hook_* are read by name in run_hook

fail() { echo "$*" >&2; exit 2; }
ci_yaml() { python3 "${here}/../ci_yaml.py" "$@"; }
# The request's options.release_check says it too, so a machine never publishes what GitHub would only check.
if printf '%s' "${CI_OPTIONS_JSON:-}" | jq -e '.release_check == true' >/dev/null 2>&1; then export CI_RELEASE_CHECK=1; fi

# A release check: the target is named, the version is pubspec.yaml's, and no store credential stays in the job.
start_release_check() {
  local line name names
  case "${CI_PRODUCT_TARGET:-}" in
    android) ;;
    ios|macos) test "${GITHUB_ACTIONS:-}" != true || fail "release-check of ${t} runs on a Mac only: on GitHub the signed build needs the App Store Connect key for its provisioning profile, and a release check is given no store credential" ;;
    *) fail "release-check needs the target android, ios or macos" ;;
  esac
  line="$(sed -nE "s/^version:[[:space:]]*[\"']?([0-9]+(\.[0-9]+)*(-[0-9A-Za-z.]+)?(\+[0-9]+)?)[\"']?[[:space:]]*(#.*)?\$/\1/p" pubspec.yaml | head -n 1)"
  test -n "${line}" || fail "pubspec.yaml has no version: line (1.2.3 or 1.2.3+45)"
  CI_VERSION="${line%%+*}"; CI_BUILD_NUMBER=1
  [[ "${line}" != *+* ]] || CI_BUILD_NUMBER="${line##*+}"
  names="$(ci_yaml store)"
  for name in ${names}; do unset "${name}"; done
}

load_release_settings() {
  root="$(git rev-parse --show-toplevel)"
  hook_before_build="$(ci_yaml get release.before_build)"
  hook_before_upload="$(ci_yaml get release.before_upload)"
  cocoapods="$(ci_yaml get release.cocoapods)"
  apple_sdk="$(ci_yaml get release.apple_sdk)"
  sentry_project="$(ci_yaml get release.sentry_project)"
  store_names="$(ci_yaml store)"
}

source_state() { (cd "${root}" && { git rev-parse HEAD; git status --porcelain --untracked-files=no; git diff HEAD; }) | git hash-object --stdin; }

# run_hook <key> [NAME=value...]: the project's script, without store credentials. It fails the release when it fails or
# changes a tracked file.
run_hook() {
  local key="$1" path before code=0 name
  shift
  name="hook_${key}"; path="${!name}"
  test -n "${path}" || return 0
  before="$(source_state)"
  echo "release.${key}: ${path}"
  (
    cd "${root}"
    for name in ${store_names}; do unset "${name}"; done
    if test -x "${path}"; then env "$@" "./${path}"; else env "$@" bash "./${path}"; fi
  ) || code=$?
  test "${code}" = 0 || { echo "release.${key} (${path}) failed with exit ${code}: nothing is uploaded" >&2; exit 1; }
  test "$(source_state)" = "${before}" || { echo "release.${key} (${path}) changed tracked files: nothing is uploaded" >&2; exit 1; }
}

# before_upload <built file> [archive]: the hook, the file is still the built one, then, for a release check, the end.
before_upload() {
  local evidence="${CI_OUT:?}/release-evidence"
  rm -rf -- "${evidence:?}"; mkdir -p "${evidence}"
  run_hook before_upload "CI_RELEASE_FILE=$1" "CI_RELEASE_ARCHIVE=${2:-}" "CI_RELEASE_EVIDENCE=${evidence}"
  still_the_file
  test -n "${CI_RELEASE_CHECK:-}" || return 0
  test -e "$1" || fail "the release built no file to check"
  echo "checked, nothing uploaded: a release would upload $(basename "$1") (${t} ${CI_VERSION}, build ${CI_BUILD_NUMBER})"
  exit 0
}

# Google Play is asked before the build; an already released build ends the job as passed, nothing built.
build_android() {
  local code=0
  if test -z "${CI_RELEASE_CHECK:-}"; then
    bash "${p}/play.sh" --check || code=$?
    case "${code}" in 0) ;; 10) exit 0 ;; *) exit "${code}" ;; esac
  fi
  # The upload key lasts for the hook and the build, google-services.json for the build alone.
  (
    source "${p}/android-upload-key.sh"
    run_hook before_build
    (source "${p}/google-services.sh"; flutter build appbundle "${v[@]}")
    cp build/app/outputs/bundle/release/*.aab "${d}/"
  )
  # the unstripped native libraries, kept in CI_OUT like the file for the publish part
  rm -rf -- "${CI_OUT:?}/symbols"
  if test -n "${sentry_project}" && test -d build/app/intermediates/merged_native_libs; then
    cp -R build/app/intermediates/merged_native_libs "${CI_OUT}/symbols" || echo "WARNING: the native symbols could not be kept"
  fi
  artifact record --path "$(find "${d}" -maxdepth 1 -name '*.aab' | sort | head -n 1)"
}

publish_android() {
  # the hook checks the signer with the upload key
  if test -n "${hook_before_upload}${CI_RELEASE_CHECK:-}"; then
    (source "${p}/android-upload-key.sh"; before_upload "${file}")
  fi
  # a release check ended inside the subshell
  test -z "${CI_RELEASE_CHECK:-}" || return 0
  bash "${p}/play.sh"
  bash "${p}/sentry-symbols.sh" "${CI_OUT}/symbols"
}

require_apple_sdk() {
  local sdk=iphoneos xcode version
  test -n "${apple_sdk}" || return 0
  test "${t}" = ios || sdk=macosx
  xcode="$(xcodebuild -version | awk 'NR == 1 {print $2}')"
  version="$(xcrun --sdk "${sdk}" --show-sdk-version)"
  [[ "${xcode%%.*}" =~ ^[0-9]+$ && "${version%%.*}" =~ ^[0-9]+$ && "${xcode%%.*}" -ge "${apple_sdk}" && "${version%%.*}" -ge "${apple_sdk}" ]] ||
    fail "release.apple_sdk ${apple_sdk}: this has Xcode ${xcode:-unknown} with the ${sdk} SDK ${version:-unknown}"
}

# The pinned CocoaPods from the first `gem` on PATH whose pod then says that version (CW#1318): a Ruby may start and still
# fail to install it. Each try has a folder of its own; what failed tries printed is shown only when none works.
install_cocoapods() {
  local gem folder found tried="" try=0
  while IFS= read -r gem; do
    [[ "${tried}:" != *":${gem}:"* ]] || continue
    tried="${tried}:${gem}"; try=$((try + 1)); folder="${pods}/${try}"
    mkdir -p "${folder}/path"
    if GEM_HOME="${folder}/gems" GEM_PATH="${folder}/gems" "${gem}" install cocoapods --version "${cocoapods}" \
      --install-dir "${folder}/gems" --bindir "${folder}/bin" --no-document > "${folder}/log" 2>&1 < /dev/null; then
      printf '#!/usr/bin/env bash\nGEM_HOME="%s" GEM_PATH="%s" exec "%s" "$@"\n' "${folder}/gems" "${folder}/gems" "${folder}/bin/pod" > "${folder}/path/pod"
      chmod +x "${folder}/path/pod"
      found="$("${folder}/path/pod" --version 2>> "${folder}/log" | tail -n 1)" || found=""
      if test "${found}" = "${cocoapods}"; then
        cat "${folder}/log"
        echo "release.cocoapods ${cocoapods}: installed with ${gem}"
        export PATH="${folder}/path:${PATH}"
        return 0
      fi
      echo "the installed pod is ${found:-unknown}" >> "${folder}/log"
    fi
    { echo "--- ${gem}"; cat "${folder}/log"; } >> "${pods}/failed"
  done < <(type -aP gem)
  test ! -f "${pods}/failed" || cat "${pods}/failed" >&2
  tried="${tried#:}"
  fail "release.cocoapods ${cocoapods}: no gem on PATH installed it, tried: ${tried//:/, }"
}

# Both release and release-check use the same job-local pod, including Flutter's own pod step.
# Check after pub get and before_build, and only for the target being built. A Podfile that is not committed was made by
# Flutter itself, in this job or an earlier one of the same folder: that stays Flutter's own pod step.
pinned_cocoapods() {
  git cat-file -e "HEAD:./${t}/Podfile" 2>/dev/null || return 0
  cocoapods="${cocoapods:-1.17.0}"
  local lock="${t}/Podfile.lock"
  if ! test -f "${lock}" || ! git cat-file -e "HEAD:./${lock}" 2>/dev/null || ! git diff --quiet HEAD -- "${lock}"; then
    fail "Commit ${lock} with CocoaPods ${cocoapods} before release. Deployment requires the unchanged lockfile."
  fi
  pods="$(mktemp -d)"
  trap 'rm -rf -- "${pods:?}"' EXIT
  trap 'exit 143' HUP INT TERM
  export LANG=en_US.UTF-8
  install_cocoapods
  flutter precache "--${t}"
  (cd "${t}" && pod install --deployment)
  git diff --quiet HEAD -- "${lock}" || fail "CocoaPods ${cocoapods} changed ${lock} during deployment"
}

# The file a release uploads: on GitHub the exported ipa or pkg, on a Mac the archive itself.
build_apple() {
  local destination=() built="${CI_OUT}/Runner.xcarchive"
  require_apple_sdk
  run_hook before_build
  pinned_cocoapods
  flutter build "${t}" --config-only "${v[@]}"
  test "${t}" != ios || destination=(-destination generic/platform=iOS)
  rm -rf -- "${built:?}"
  bash "${here}/archive-apple.sh" "${t}" "${d}" ${destination[@]+"${destination[@]}"}
  test "${GITHUB_ACTIONS:-}" != true || built="$(exported_file)"
  artifact record --path "${built}"
}

exported_file() {
  local found
  found="$(find "${d}" -maxdepth 1 \( -name '*.ipa' -o -name '*.pkg' \) | sort | head -n 1)"
  test -n "${found}" || fail "the export made no ipa or pkg"
  printf '%s\n' "${found}"
}

publish_apple() {
  local exported="${file}"
  if test -n "${hook_before_upload}${CI_RELEASE_CHECK:-}"; then
    # A machine's archive is only uploaded: the hook and the check get a file exported from it, never an upload.
    if test "${GITHUB_ACTIONS:-}" != true; then
      rm -f -- "${d:?}"/*.ipa "${d:?}"/*.pkg
      bash "${p}/apple-export.sh" export "${d}"
      exported="$(exported_file)"
    fi
    before_upload "${exported}" "${CI_OUT}/Runner.xcarchive"
  fi
  bash "${p}/testflight.sh"
  bash "${p}/sentry-symbols.sh" "${CI_OUT}/Runner.xcarchive/dSYMs"
}

# The registry holds one file per version, so a build number is part of the version there.
build_windows() {
  local pv="${CI_VERSION}${b:+.${b}}" f
  f="${d}/${n}_${pv}_x64.msix"
  bash "${p}/registry.sh" generic "${f}" --check
  run_hook before_build
  flutter build windows "${v[@]}"
  dart run msix:create --build-windows false --version "${CI_VERSION}.${b:-0}" --output-path "${d}" --output-name "${n}_${pv}_x64"
  artifact record --path "${f}"
}

publish_windows() { before_upload "${file}"; bash "${p}/registry.sh" generic "${file}"; }

build_linux() {
  local pv="${CI_VERSION}${b:+-${b}}" f
  f="${d}/${n}_${pv}_amd64.deb"
  bash "${p}/registry.sh" debian "${f}" --check
  run_hook before_build
  flutter build linux "${v[@]}"
  CI_VERSION="${pv}" bash "${here}/package-deb.sh" "${n}" "${f}"
  artifact record --path "${f}"
}

publish_linux() { before_upload "${file}"; bash "${p}/registry.sh" debian "${file}"; }

build_web() {
  bash "${p}/cloudflare.sh" --check
  run_hook before_build
  flutter build web --release
  # kept in CI_OUT: a repeat of the job has a new checkout
  cp -R build/web "${d}/web"
  artifact record --path "${d}/web"
}

publish_web() {
  before_upload "${file}"
  # cloudflare.sh (and a wrangler configuration) deploys build/web: the recorded folder is put there
  rm -rf -- build/web; mkdir -p build; cp -R "${file}" build/web
  bash "${p}/cloudflare.sh"
}
