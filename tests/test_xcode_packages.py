"""Package tests of ci.yaml (Agent State NS-50.17): scripts/ci/xcode/test.sh and package_workspace.py with stubbed tools."""
from __future__ import annotations

import json
import subprocess
import unittest

from tests.xcode_fixture import XcodeCase, package

YAML = "xcode:\n  packages:\n    - Packages/Core\n    - Packages/Modules/*\n"


def pin(identity: str, version: str) -> str:
    return json.dumps({"version": 3, "pins": [{"identity": identity, "state": {"version": version}}]})


class Packages(XcodeCase):
    def setUp(self) -> None:
        super().setUp()
        self.files({**self.xcode_project("App"), "ci.yaml": YAML,
                    **package("Packages/Core", "Core", remote=("alpha",)),
                    "Packages/Core/Package.resolved": pin("alpha", "1.0.0"),
                    **package("Packages/Modules/Flux", "Flux"),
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
        self.files(package("Packages/Modules/Flux", "Flux", macos=False))
        self.refused("Packages/Modules/Flux declares no macOS platform")
        self.files(package("Packages/Modules/Flux", "Flux", tests=False))
        self.refused("Packages/Modules/Flux declares no test target")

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

    def test_the_targets_are_those_the_toolchain_reads_not_those_the_text_seems_to_name(self) -> None:
        manifest = ('// .testTarget(name: "GoneTests")\n.target(name: "Flux"),\n'
                    '.testTarget(name: base + "Tests"),\n.testTarget(/* c */ name: "OtherTests")\n.macOS(.v15)\n')
        dump = {"platforms": [{"platformName": "macos"}], "dependencies": [],
                "targets": [{"name": "Flux", "type": "regular"}, {"name": "FluxTests", "type": "test"},
                            {"name": "OtherTests", "type": "test"}]}
        self.files({"Packages/Modules/Flux/Package.swift": manifest,
                    "Packages/Modules/Flux/dump.json": json.dumps(dump)})
        _, run = self.tested(CI_TEST_SELECTORS="Packages/Modules/Flux")
        self.assertEqual([a for a in run if a.startswith("-only-testing")],
                         ["-only-testing:FluxTests", "-only-testing:OtherTests"])

    def test_a_package_whose_targets_cannot_be_read_fails_with_its_name(self) -> None:
        (self.project / "Packages/Modules/Flux/dump.json").unlink()
        self.files({})
        self.refused("Packages/Modules/Flux cannot be read")

    def test_a_run_that_executes_no_test_fails(self) -> None:
        done = self.run_script("xcode/test.sh", STUB_NO_TESTS="CoreTests FluxTests")
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn("no test ran", done.stdout + done.stderr)

    def test_each_selected_package_must_run_a_test(self) -> None:
        both = "Packages/Core Packages/Modules/Flux"
        done = self.run_script("xcode/test.sh", STUB_NO_TESTS="FluxTests", CI_TEST_SELECTORS=both)
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn("no test ran in Packages/Modules/Flux", done.stdout + done.stderr)
        self.tested(STUB_NO_TESTS="FluxTests")  # the whole suite ran tests

    def test_two_pins_of_one_dependency_fail_naming_both_files(self) -> None:
        self.files({"Packages/Modules/Flux/Package.resolved": pin("alpha", "2.0.0")})
        self.refused("alpha is pinned differently in Packages/Core/Package.resolved and "
                     "Packages/Modules/Flux/Package.resolved")

    def test_trusted_plugins_need_every_remote_dependency_pinned(self) -> None:
        self.files({"ci.yaml": YAML + "  package_plugins: trusted\n",
                    **package("Packages/Modules/Flux", "Flux", remote=("gamma",))})
        self.refused("Packages/Modules/Flux depends on gamma, which no Package.resolved pins")

    def test_trusted_plugins_need_a_package_resolved(self) -> None:
        for path in self.project.glob("Packages/**/Package.resolved"):
            path.unlink()
        self.files({"ci.yaml": "xcode:\n  package_plugins: trusted\n"})
        for script in ("xcode/build.sh", "xcode/test.sh", "xcode/release.sh"):
            done = self.run_script(script)
            self.assertNotEqual(done.returncode, 0, script)
            self.assertIn("needs a tracked Package.resolved", done.stderr, script)
            self.assertEqual(self.calls(), [], script)


if __name__ == "__main__":
    unittest.main()
