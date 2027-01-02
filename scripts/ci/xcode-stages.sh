#!/usr/bin/env bash
# The build and test stages of the kind xcode (scripts/ci/xcode/{build,test}.sh); source xcode-common.sh and report-common.sh
# first. With ci.yaml xcode.build one build per line of it; with xcode.packages a Debug build also compiles the package
# tests, and the test stage runs those in place of the scheme's.
# shellcheck disable=SC2154  # report_dir and tool_code come from report-common.sh, xcode_tests from xcode-common.sh

# build_one <name of the result bundle> <destination> [configuration]
build_one() {
  local signing=(CODE_SIGNING_ALLOWED=NO)
  # The installed simulator app needs its Keychain entitlements. The same stage can also build macOS.
  if [[ -n ${WALK_LAB_FILE:-} && ${CI_BUILD_CONFIGURATION:-} == debug ]]; then
    case "${2#generic/}," in
      "platform=iOS Simulator,"*) signing=(CODE_SIGNING_ALLOWED=YES CODE_SIGN_IDENTITY=- DEVELOPMENT_TEAM=) ;;
    esac
  fi
  run_tool xcodebuild_run build -resultBundlePath "${report_dir}/$1.xcresult" -scheme "${s}" ${3:+-configuration "$3"} -destination "$2" -derivedDataPath "${CI_OUT}/dd" "${signing[@]}" ${CI_COMPILATION_CACHE_DIR:+COMPILATION_CACHE_ENABLE_CACHING=YES "COMPILATION_CACHE_CAS_PATH=${CI_COMPILATION_CACHE_DIR}"}
  report xcresult "${report_dir}/$1.xcresult" --tool xcodebuild
}

xcode_build_stage() {
  local packages builds debug="" s dest number configuration
  xcode_setup
  packages="$(xcode_yaml get xcode.packages)"
  builds="$(xcode_yaml builds --configuration "${CI_BUILD_CONFIGURATION:-}")"
  debug=""
  if test -n "${builds}"; then
    case $'\n'"${builds}" in *$'\n'[Dd]ebug$'\t'*) debug=1 ;; esac
  elif test "${CI_BUILD_CONFIGURATION:-}" != release; then
    debug=1
  fi
  # before anything is built: a package that cannot be tested fails the stage at its start
  test -z "${packages}" || test -z "${debug}" || xcode_packages_prepare
  xcode_hook build.before
  xcode_enter
  s="$(xcode_scheme)"

  if test -z "${builds}"; then
    case "${CI_PRODUCT_TARGET:-ios}" in ios) dest="generic/platform=iOS Simulator" ;; tvos) dest="generic/platform=tvOS Simulator" ;; *) dest="platform=macOS" ;; esac
    build_one build "${dest}"
  else
    number=0
    while IFS=$'\t' read -r -u 3 configuration dest; do
      number=$((number + 1))
      echo "build ${number}: ${configuration}, ${dest}"
      build_one "build-${number}" "${dest}" "${configuration}"
      test "${tool_code}" = 0 || break
    done 3<<< "${builds}"
  fi
  if test "${tool_code}" = 0 && test -n "${packages}" && test -n "${debug}"; then
    xcode_packages_run build-for-testing "${report_dir}/packages.xcresult"
    report xcresult "${report_dir}/packages.xcresult" --tool xcodebuild
  fi
  exit "${tool_code}"
}

xcode_test_stage() {
  local selected=() only=() target s d
  xcode_setup
  if test -n "$(xcode_yaml get xcode.packages)"; then
    read -r -a selected <<< "${CI_TEST_SELECTORS:-}" || true
    xcode_packages_prepare "${selected[@]+"${selected[@]}"}"
    while IFS=$'\t' read -r _ target; do only+=("-only-testing:${target}"); done <<< "${xcode_tests}"
    xcode_packages_run build-for-testing "${report_dir}/build.xcresult"
    test "${tool_code}" != 0 || xcode_packages_run test-without-building "${report_dir}/test.xcresult" "${only[@]+"${only[@]}"}" -parallel-testing-enabled NO
    test "${tool_code}" != 0 || xcode_packages_ran "${report_dir}/test.xcresult" ${selected[@]+--each}
  else
    xcode_enter
    s="$(xcode_scheme)"; d="$(xcode_destination)"
    run_tool xcodebuild_run build-for-testing -resultBundlePath "${report_dir}/build.xcresult" -scheme "${s}" -destination "${d}" -derivedDataPath "${CI_OUT}/dd" CODE_SIGNING_ALLOWED=NO ${CI_COMPILATION_CACHE_DIR:+COMPILATION_CACHE_ENABLE_CACHING=YES "COMPILATION_CACHE_CAS_PATH=${CI_COMPILATION_CACHE_DIR}"}
    test "${tool_code}" != 0 || run_tool xcodebuild_run test-without-building -resultBundlePath "${report_dir}/test.xcresult" -scheme "${s}" -destination "${d}" -derivedDataPath "${CI_OUT}/dd" ${CI_TEST_SELECTORS:+$(printf -- " -only-testing:%s" ${CI_TEST_SELECTORS})}
  fi
  report xcresult "${report_dir}"/*.xcresult --tool xcodebuild
  exit "${tool_code}"
}
