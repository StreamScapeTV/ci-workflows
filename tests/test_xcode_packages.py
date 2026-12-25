"""Package tests and time limits of ci.yaml (Agent State NS-50.17): scripts/ci/xcode/test.sh, package_workspace.py and
time_limit.py with stubbed xcodebuild."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import unittest

from tests.xcode_fixture import ROOT, XcodeCase, package

YAML = "xcode:\n  packages:\n    - Packages/Core\n    - Packages/Modules/*\n"


def pin(identity: str, version: str) -> str:
    return json.dumps({"version": 3, "pins": [{"identity": identity, "state": {"version": version}}]})


class Packages(XcodeCase):
    def setUp(self) -> None:
        super().setUp()
        self.files({**self.xcode_project("App"), "ci.yaml": YAML,
                    "Packages/Core/Package.swift": package("Core"),
                    "Packages/Core/Package.resolved": pin("alpha", "1.0.0"),
                    "Packages/Modules/Flux/Package.swift": package("Flux"),
                    "Packages/Modules/Flux/Package.resolved": pin("beta", "2.0.0")})
        self.workspace = self.out / "package-tests.xcworkspace"

    def tested(self, **env: str) -> list:
        self.passed(self.run_script("xcode/test.sh", CI_COMPILATION_CACHE_DIR="", **env))
        return self.calls()

    def test_one_build_and_one_run_on_macos_and_no_simulator(self) -> None:
        build, run = self.tested()
        common = ["-workspace", "OUT/package-tests.xcworkspace", "-scheme", "PackageTests", "-destination",
                  "platform=macOS", "-derivedDataPath", "OUT/dd", "CODE_SIGNING_ALLOWED=NO"]
        self.assertEqual(build, ["build-for-testing", "-resultBundlePath", "REPORT/build.xcresult", *common])
        self.assertEqual(run, ["test-without-building", "-resultBundlePath", "REPORT/test.xcresult", *common,
                               "-only-testing:CoreTests", "-only-testing:FluxTests",
                               "-parallel-testing-enabled", "NO"])
        self.assertEqual(self.calls("xcrun"), [])

    def test_the_workspace_lies_outside_the_checkout_and_pins_what_the_packages_pin(self) -> None:
        self.tested()
        contents = (self.workspace / "contents.xcworkspacedata").read_text()
        self.assertIn('location="group:../project/Packages/Modules/Flux"', contents)
        scheme = (self.workspace / "xcshareddata/xcschemes/PackageTests.xcscheme").read_text()
        self.assertIn('ReferencedContainer="container:../project/Packages/Core"', scheme)
        pins = json.loads((self.workspace / "xcshareddata/swiftpm/Package.resolved").read_text())
        self.assertEqual([p["identity"] for p in pins["pins"]], ["alpha", "beta"])
        status = subprocess.run(["git", "-C", str(self.project), "status", "--porcelain"], capture_output=True,
                                text=True, check=True)
        self.assertEqual(status.stdout, "")

    def test_a_selector_is_the_path_of_a_package(self) -> None:
        _, run = self.tested(CI_TEST_SELECTORS="Packages/Modules/Flux/")
        self.assertEqual([a for a in run if a.startswith("-only-testing")], ["-only-testing:FluxTests"])
        self.assertNotIn("Packages/Core", (self.workspace / "contents.xcworkspacedata").read_text())

    def refused(self, message: str, **env: str) -> None:
        for script in ("xcode/test.sh", "xcode/build.sh"):
            if "CI_TEST_SELECTORS" in env and script.endswith("build.sh"):
                continue
            done = self.run_script(script, **env)
            self.assertNotEqual(done.returncode, 0, script)
            self.assertIn(message, done.stderr, script)
            self.assertEqual(self.calls(), [], script)

    def test_an_unknown_selector_fails_with_its_name(self) -> None:
        self.refused("Packages/None is not a package of ci.yaml xcode.packages", CI_TEST_SELECTORS="Packages/None")

    def test_a_package_without_macos_or_tests_fails_with_its_name(self) -> None:
        self.files({"Packages/Modules/Flux/Package.swift": package("Flux", macos=False)})
        self.refused("Packages/Modules/Flux declares no macOS platform")
        self.files({"Packages/Modules/Flux/Package.swift": package("Flux", tests=False)})
        self.refused("Packages/Modules/Flux declares no .testTarget")

    def test_a_package_that_is_not_there_fails(self) -> None:
        self.files({"ci.yaml": YAML + "    - Packages/Gone\n"})
        self.refused("Packages/Gone is not a package of the repository")

    def test_a_debug_build_compiles_the_package_tests_and_a_release_build_does_not(self) -> None:
        self.passed(self.run_script("xcode/build.sh"))
        self.assertEqual([c[0] for c in self.calls()], ["build", "build-for-testing"])
        self.passed(self.run_script("xcode/build.sh", CI_BUILD_CONFIGURATION="release"))
        self.assertEqual([c[0] for c in self.calls()], ["build"])

    def test_a_failed_build_runs_no_test(self) -> None:
        done = self.run_script("xcode/test.sh", STUB_FAIL="build-for-testing")
        self.assertEqual((done.returncode, len(self.calls())), (65, 1), done.stderr)


class Limits(XcodeCase):
    def test_the_limit_of_one_test_is_passed_to_the_test_run_only(self) -> None:
        self.files({**self.xcode_project(), "ci.yaml": "xcode:\n  test_seconds: 300\n"})
        self.passed(self.run_script("xcode/test.sh"))
        build, run = self.calls()
        self.assertNotIn("-test-timeouts-enabled", build)
        self.assertEqual(run[run.index("-test-timeouts-enabled"):][:6],
                         ["-test-timeouts-enabled", "YES", "-default-test-execution-time-allowance", "300",
                          "-maximum-test-execution-time-allowance", "600"])

    def test_a_call_within_its_limit_keeps_its_arguments_and_exit_code(self) -> None:
        self.files(self.xcode_project())
        self.passed(self.run_script("xcode/build.sh"))
        unlimited = self.calls()
        self.files({"ci.yaml": "xcode:\n  build_minutes: 60\n"})
        self.passed(self.run_script("xcode/build.sh"))
        self.assertEqual(self.calls(), unlimited)
        self.assertEqual(self.run_script("xcode/build.sh", STUB_FAIL="build").returncode, 65)

    def limited(self, program: str, seconds: int) -> subprocess.CompletedProcess:
        report = self.tmp / "report"
        return subprocess.run([sys.executable, str(ROOT / "scripts/ci/xcode/time_limit.py"), "--seconds", str(seconds),
                               "--report", str(report), "--", "sh", "-c", program], capture_output=True, text=True,
                              timeout=60, env={k: v for k, v in os.environ.items() if k != "CI_REPORT_FILE"})

    def test_a_call_over_its_limit_is_stopped_and_names_the_last_test(self) -> None:
        program = ("echo \"Test Case '-[A first]' started.\"; echo '◇ Test second() started.'; "
                   "echo 'Test Suite X started'; echo waiting; sleep 40")
        began = time.monotonic()
        done = self.limited(program, 2)
        self.assertEqual(done.returncode, 124, done.stderr)
        self.assertLess(time.monotonic() - began, 30)  # the sleeping child was stopped too
        self.assertIn("waiting", done.stdout)
        report = (self.tmp / "report").read_text()
        self.assertIn('level=error rule="time-limit"', report)
        self.assertIn("last test started: ◇ Test second() started.; last output: waiting", report)

    def test_a_call_that_ends_in_time_is_not_reported(self) -> None:
        done = self.limited("echo done; exit 3", 30)
        self.assertEqual((done.returncode, done.stdout), (3, "done\n"))
        self.assertFalse((self.tmp / "report").exists())


if __name__ == "__main__":
    unittest.main()
