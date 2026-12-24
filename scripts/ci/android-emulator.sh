#!/usr/bin/env bash
# The Android emulator of a flutter ui-test on a GitHub-hosted Linux runner (docs/convention-ci.md, "Flutter targets").
#   android-emulator.sh start   KVM, one x86_64 system image, one headless emulator that has booted, with animations off; its
#                               serial is the step output `serial`
#   android-emulator.sh stop    ends that emulator
# The workflow sends all output to the stage log. The emulator takes 3 GB and 2 processors: the rest of the machine stays
# free for the build and for containers a test starts, which the emulator reaches at 10.0.2.2.
set -euo pipefail
image="system-images;android-34;google_apis;x86_64"
serial=emulator-5554
state="${RUNNER_TEMP:?}/android-emulator"
sdk="${ANDROID_HOME:?ANDROID_HOME is not set}"
adb="${sdk}/platform-tools/adb"
tools="${sdk}/cmdline-tools/latest/bin"

case "${1:-}" in
  start)
    # the runner's user may not open /dev/kvm until this rule is in place
    echo 'KERNEL=="kvm", GROUP="kvm", MODE="0666", OPTIONS+="static_node=kvm"' | sudo tee /etc/udev/rules.d/99-kvm4all.rules >/dev/null
    sudo udevadm control --reload-rules
    sudo udevadm trigger --name-match=kvm
    sudo udevadm settle
    export ANDROID_AVD_HOME="${state}/avd"
    mkdir -p "${ANDROID_AVD_HOME}"
    "${tools}/sdkmanager" --install platform-tools emulator "${image}" < <(yes) >/dev/null
    echo no | "${tools}/avdmanager" create avd --force --name ci --package "${image}"
    "${adb}" start-server
    "${sdk}/emulator/emulator" -avd ci -port "${serial#emulator-}" -memory 3072 -cores 2 -no-window -no-audio -no-boot-anim \
      -no-snapshot -camera-back none -camera-front none -gpu swiftshader_indirect &
    pid=$!
    echo "${pid}" > "${state}/pid"
    # booted: Android says so and its package manager answers, so an app can be installed
    end=$((SECONDS + ${CI_EMULATOR_BOOT_SECONDS:-600}))
    until test "$("${adb}" -s "${serial}" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = 1 \
        && "${adb}" -s "${serial}" shell pm path android >/dev/null 2>&1; do
      kill -0 "${pid}" 2>/dev/null || { echo "the emulator ended before it had booted" >&2; exit 1; }
      test "${SECONDS}" -lt "${end}" || { echo "the emulator did not boot in time" >&2; exit 1; }
      sleep "${CI_EMULATOR_POLL_SECONDS:-3}"
    done
    for scale in window_animation_scale transition_animation_scale animator_duration_scale; do
      "${adb}" -s "${serial}" shell settings put global "${scale}" 0
    done
    echo "serial=${serial}" >> "${GITHUB_OUTPUT:?}"
    echo "the Android emulator ${serial} has booted"
    ;;
  stop)
    test -f "${state}/pid" || exit 0
    pid="$(cat "${state}/pid")"
    "${adb}" -s "${serial}" emu kill || true
    for _ in $(seq 30); do
      kill -0 "${pid}" 2>/dev/null || break
      sleep "${CI_EMULATOR_POLL_SECONDS:-1}"
    done
    kill -9 "${pid}" 2>/dev/null || true
    rm -rf -- "${state:?}"
    ;;
  *) echo "usage: android-emulator.sh start|stop" >&2; exit 2 ;;
esac
