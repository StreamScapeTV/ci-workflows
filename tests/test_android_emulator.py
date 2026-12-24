"""The Android emulator of a flutter ui-test on a GitHub-hosted Linux runner (scripts/ci/android-emulator.sh): the script runs
with stub SDK tools that log their arguments; the workflow starts it for the android target only."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/ci/android-emulator.sh"
IMAGE = "system-images;android-34;google_apis;x86_64"

STUB = """#!/usr/bin/env bash
tool="$(basename "$0")"
printf '%s %s\\n' "${tool}" "$*" >> "${STUB_LOG}"
case "${tool} $*" in
  "sudo tee"*) cat >> "${STUB_LOG}" ;;
  *"getprop sys.boot_completed") printf '%s\\r\\n' "${STUB_BOOTED:-1}" ;;
  "emulator "*) test -n "${STUB_DIES:-}" || exec sleep 30 ;;
esac
"""


class AndroidEmulatorScriptTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.log, self.output, self.state = self.root / "log", self.root / "output", self.root / "android-emulator"
        sdk, bin_dir = self.root / "sdk", self.root / "bin"
        for path in (sdk / "cmdline-tools/latest/bin/sdkmanager", sdk / "cmdline-tools/latest/bin/avdmanager",
                     sdk / "emulator/emulator", sdk / "platform-tools/adb", bin_dir / "sudo"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(STUB)
            path.chmod(0o755)
        self.env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "ANDROID_HOME": str(sdk),
                    "RUNNER_TEMP": str(self.root), "GITHUB_OUTPUT": str(self.output), "STUB_LOG": str(self.log),
                    "CI_EMULATOR_POLL_SECONDS": "0.1"}
        self.addCleanup(self.run_script, "stop")

    def run_script(self, command: str, **env: str) -> subprocess.CompletedProcess:
        bash = "/bin/bash" if Path("/bin/bash").exists() else shutil.which("bash")  # macOS: Bash 3.2
        # output to a file, as in the workflow: the emulator keeps it open after the script has ended
        with (self.root / "stage.log").open("a") as out:
            done = subprocess.run([bash, str(SCRIPT), command], env={**self.env, **env}, stdout=out, stderr=out, timeout=60)
        return subprocess.CompletedProcess(done.args, done.returncode, (self.root / "stage.log").read_text())

    def calls(self) -> list[str]:
        return self.log.read_text().splitlines()

    def alive(self, pid: int) -> bool:
        return subprocess.run(["bash", "-c", f"ps -o stat= -p {pid} | grep -qv Z"]).returncode == 0

    def test_start_boots_one_headless_emulator_and_names_its_serial(self):
        result = self.run_script("start")
        self.assertEqual(result.returncode, 0, result.stdout)
        calls = self.calls()
        self.assertTrue(any('KERNEL=="kvm"' in line for line in calls))
        self.assertIn(f"sdkmanager --install platform-tools emulator {IMAGE}", calls)
        self.assertIn(f"avdmanager create avd --force --name ci --package {IMAGE}", calls)
        emulator = next(line for line in calls if line.startswith("emulator "))
        for option in ("-port 5554", "-memory 3072", "-cores 2", "-no-window", "-no-snapshot"):
            self.assertIn(option, emulator)
        animations = [line for line in calls if "settings put global" in line]
        self.assertEqual(len(animations), 3)
        self.assertTrue(all(line.endswith("_scale 0") for line in animations), animations)
        self.assertEqual(self.output.read_text(), "serial=emulator-5554\n")

    def test_stop_ends_the_emulator(self):
        self.assertEqual(self.run_script("start").returncode, 0)
        pid = int((self.state / "pid").read_text())
        self.assertTrue(self.alive(pid))
        self.assertEqual(self.run_script("stop").returncode, 0)
        self.assertIn("adb -s emulator-5554 emu kill", self.calls())
        self.assertFalse(self.alive(pid))
        self.assertFalse(self.state.exists())

    def test_an_emulator_that_never_boots_fails_the_start(self):
        for env, message in (({"STUB_BOOTED": "0", "CI_EMULATOR_BOOT_SECONDS": "1"}, "did not boot in time"),
                             ({"STUB_BOOTED": "0", "STUB_DIES": "1"}, "ended before it had booted")):
            with self.subTest(message=message):
                result = self.run_script("start", **env)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(message, result.stdout)
                self.assertFalse(self.output.exists())
                self.assertEqual(self.run_script("stop").returncode, 0)

    def test_stop_without_a_start_does_nothing(self):
        self.assertEqual(self.run_script("stop").returncode, 0)
        self.assertFalse(self.log.exists())


class AndroidEmulatorWorkflowTests(unittest.TestCase):
    def setUp(self):
        document = yaml.safe_load((ROOT / ".github/workflows/ci-kind-stage.yml").read_text())
        self.steps = document["jobs"]["stage"]["steps"]
        self.names = [step.get("name", "") for step in self.steps]

    def step(self, name: str) -> dict:
        return self.steps[self.names.index(name)]

    def test_only_a_flutter_android_ui_test_on_a_github_linux_runner_starts_it(self):
        condition = self.step("Start the Android emulator")["if"]
        self.assertEqual(condition, "${{ inputs.kind == 'flutter' && inputs.stage == 'ui-test' && "
                                    "(fromJSON(inputs.options).product_target || 'android') == 'android' && "
                                    "runner.os == 'Linux' && runner.environment == 'github-hosted' }}")

    def test_the_script_gets_its_serial_and_it_is_stopped_also_after_a_failure(self):
        order = ["Start live log stream to Loki", "Start the Android emulator", "Run the stage script",
                 "Stop the Android emulator", "Stop live log stream and flush the rest"]
        self.assertEqual([name for name in self.names if name in order], order)
        self.assertEqual(self.step("Run the stage script")["with"]["device"], "${{ steps.emulator.outputs.serial }}")
        self.assertIn("always()", self.step("Stop the Android emulator")["if"])
        for name in ("Start the Android emulator", "Stop the Android emulator"):
            self.assertIn('>> "${RUNNER_TEMP}/ci-work/stage.log" 2>&1', self.step(name)["run"])
        action = (ROOT / "actions/ci-run-script/action.yml").read_text()
        self.assertIn("CI_DEVICE: ${{ inputs.device || fromJSON(inputs.options).device || '' }}", action)


if __name__ == "__main__":
    unittest.main()
