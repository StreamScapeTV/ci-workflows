"""ci.yaml of an Xcode project (Agent State NS-50.17): the folder, the builds, the hooks, the lint and the reader."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import unittest

from tests.xcode_fixture import ROOT, XcodeCase

sys.path.insert(0, str(ROOT / "scripts/ci"))
import ci_yaml  # noqa: E402

THREE = """xcode:
  build:
    - Debug, generic/platform=iOS Simulator
    - Debug, generic/platform=macOS
    - Release, generic/platform=iOS
"""
CACHE = {"CI_COMPILATION_CACHE_DIR": ""}


def plain(action: str, bundle: str, *more: str) -> list:
    """The call of a build or build-for-testing as it was before ci.yaml."""
    return [action, "-resultBundlePath", f"REPORT/{bundle}.xcresult", "-scheme", "One", *more, "-derivedDataPath",
            "OUT/dd", "CODE_SIGNING_ALLOWED=NO"]


class WithoutTheFile(XcodeCase):
    """A project without ci.yaml runs the same commands, argument for argument."""

    def setUp(self) -> None:
        super().setUp()
        self.files(self.xcode_project())

    def test_build(self) -> None:
        self.passed(self.run_script("xcode/build.sh", **CACHE))
        self.assertEqual(self.calls(), [plain("build", "build", "-destination", "generic/platform=iOS Simulator")])

    def test_test(self) -> None:
        self.passed(self.run_script("xcode/test.sh", **CACHE))
        where = ["-destination", "platform=macOS"]
        self.assertEqual(self.calls(), [
            plain("build-for-testing", "build", *where),
            ["test-without-building", "-resultBundlePath", "REPORT/test.xcresult", "-scheme", "One", *where,
             "-derivedDataPath", "OUT/dd"]])

    def test_release(self) -> None:
        self.passed(self.run_script("xcode/release.sh build", **CACHE))
        self.assertEqual(self.calls(), [
            ["archive", "-scheme", "One", "-configuration", "Release", "-destination", "generic/platform=iOS",
             "-archivePath", "OUT/App.xcarchive", "MARKETING_VERSION=1.0"],
            ["-exportArchive", "-archivePath", "OUT/App.xcarchive", "-exportOptionsPlist", "ExportOptions.plist",
             "-exportPath", "OUT/dist"]])

    def test_lint_and_swiftpm_build(self) -> None:
        for kind in ("xcode", "swiftpm"):
            self.passed(self.run_script(f"{kind}/lint.sh", **self.swiftlint_env()))
            self.assertEqual(self.calls("swiftlint"), [["lint", "--strict"]])
            self.assertEqual(self.calls("swift"), [])
        self.passed(self.run_script("swiftpm/build.sh"))
        self.assertEqual(self.calls("swift"), [["build"]])


class Folder(XcodeCase):
    def test_the_one_folder_with_a_project_is_found_by_every_stage(self) -> None:
        self.files(self.xcode_project("App"))
        for script in ("xcode/build.sh", "xcode/test.sh", "xcode/release.sh build"):
            self.passed(self.run_script(script))
            self.assertEqual(set(self.folders()), {"App"}, script)

    def test_several_are_refused_with_their_names_and_one_is_named(self) -> None:
        self.files({**self.xcode_project("App"), **self.xcode_project("Demo")})
        for script in ("xcode/build.sh", "xcode/test.sh"):
            done = self.run_script(script)
            self.assertNotEqual(done.returncode, 0, script)
            self.assertIn("name one (ci.yaml xcode.folder): App, Demo", done.stderr)
            self.assertEqual(self.calls(), [])
        self.files({"ci.yaml": "xcode:\n  folder: Demo\n"})
        self.passed(self.run_script("xcode/build.sh"))
        self.assertEqual(set(self.folders()), {"Demo"})

    def test_a_folder_that_is_not_there_fails(self) -> None:
        self.files({**self.xcode_project(), "ci.yaml": "xcode:\n  folder: Apps\n"})
        done = self.run_script("xcode/build.sh")
        self.assertIn("xcode.folder names Apps", done.stderr)
        self.assertEqual((done.returncode != 0, self.calls()), (True, []))


class ReleaseFolder(XcodeCase):
    """Without xcode.folder the release takes the folder it took before ci.yaml: the one with ExportOptions.plist."""

    def released_in(self, files: dict) -> set:
        self.files(files)
        self.passed(self.run_script("xcode/release.sh build"))
        return set(self.folders())

    def test_a_package_at_the_root_beside_the_app_folder(self) -> None:
        self.assertEqual(self.released_in({**self.xcode_project("App"), "Package.swift": ""}), {"App"})

    def test_another_project_in_another_folder(self) -> None:
        other = {"Tools/Gen.xcodeproj/project.pbxproj": ""}
        self.assertEqual(self.released_in({**self.xcode_project("App"), **other}), {"App"})

    def test_the_named_folder(self) -> None:
        both = {**self.xcode_project("App"), **self.xcode_project("Demo"), "ci.yaml": "xcode:\n  folder: Demo\n"}
        self.assertEqual(self.released_in(both), {"Demo"})


class Swiftpm(XcodeCase):
    """A machine starts the stage script itself, so the script checks ci.yaml."""

    def test_an_xcode_section_and_an_unknown_key_fail_every_stage(self) -> None:
        cases = {"xcode:\n  build_minutes: 5\n": "xcode: is for", "test:\n  nope: x\n": "'nope' is not a key"}
        for text, message in cases.items():
            self.files({"ci.yaml": text})
            for script in ("swiftpm/build.sh", "swiftpm/test.sh"):
                with self.subTest(script=script, text=text):
                    done = self.run_script(script)
                    self.assertNotEqual(done.returncode, 0)
                    self.assertIn(message, done.stderr)
                    self.assertEqual(self.calls("swift"), [])


class Builds(XcodeCase):
    def setUp(self) -> None:
        super().setUp()
        self.files({**self.xcode_project("App"), "ci.yaml": THREE + "  package_plugins: trusted\n",
                    "App/One.xcodeproj/project.xcworkspace/xcshareddata/swiftpm/Package.resolved": "{}"})

    def built(self, **env: str) -> list:
        self.passed(self.run_script("xcode/build.sh", **env))
        return [(c[c.index("-configuration") + 1], c[c.index("-destination") + 1]) for c in self.calls()]

    def test_every_line_is_built_in_order_with_one_derived_data_and_its_own_bundle(self) -> None:
        self.assertEqual(self.built(), [("Debug", "generic/platform=iOS Simulator"),
                                        ("Debug", "generic/platform=macOS"), ("Release", "generic/platform=iOS")])
        calls = self.calls()
        self.assertEqual([c[2] for c in calls], [f"REPORT/build-{n}.xcresult" for n in (1, 2, 3)])
        self.assertEqual({c[c.index("-derivedDataPath") + 1] for c in calls}, {"OUT/dd"})
        self.assertTrue(all(c[-1] == "-skipPackagePluginValidation" for c in calls))

    def test_the_one_job_of_a_project_builds_every_platform(self) -> None:
        self.assertEqual(self.built(CI_PRODUCT_TARGET="ios"), [("Debug", "generic/platform=iOS Simulator"),
                         ("Debug", "generic/platform=macOS"), ("Release", "generic/platform=iOS")])

    def test_only_the_walk_lab_debug_simulator_is_signed(self) -> None:
        self.built(CI_BUILD_CONFIGURATION="debug", WALK_LAB_FILE="facts")
        simulator, mac = self.calls()
        self.assertIn("CODE_SIGN_IDENTITY=-", simulator)
        self.assertIn("CODE_SIGNING_ALLOWED=NO", mac)
        self.assertNotIn("CODE_SIGN_IDENTITY=-", mac)
        self.built(CI_BUILD_CONFIGURATION="debug")
        self.assertTrue(all("CODE_SIGNING_ALLOWED=NO" in call for call in self.calls()))
        self.built(CI_BUILD_CONFIGURATION="release", WALK_LAB_FILE="facts")
        self.assertIn("CODE_SIGNING_ALLOWED=NO", self.calls()[0])

    def test_a_configuration_keeps_its_lines(self) -> None:
        self.assertEqual(self.built(CI_BUILD_CONFIGURATION="release"), [("Release", "generic/platform=iOS")])
        done = self.run_script("xcode/build.sh", CI_BUILD_CONFIGURATION="profile")
        self.assertIn("xcode.build has no line for configuration profile", done.stderr)
        self.assertEqual((done.returncode != 0, self.calls()), (True, []))

    def test_a_failed_build_fails_the_stage_and_ends_it(self) -> None:
        done = self.run_script("xcode/build.sh", STUB_FAIL="platform=macOS")
        self.assertEqual(done.returncode, 65, done.stderr)
        self.assertEqual(len(self.calls()), 2)


class Hooks(XcodeCase):
    CHECK = '#!/bin/sh\necho "check ran" \n"$CI_REPORT_TOOL" line error --rule app-config "wrong entitlement"\nexit %d\n'

    def test_before_runs_in_the_root_before_the_build_and_its_failure_stops_it(self) -> None:
        self.files({**self.xcode_project("App"), "ci.yaml": "build:\n  before: tools/check.sh\n",
                    "tools/check.sh": "#!/bin/sh\ntest -f ci.yaml && echo hook >> \"$CALLS.order\"\n"})
        self.passed(self.run_script("xcode/build.sh"))
        self.assertEqual((Path(f"{self.calls_file}.order").read_text(), len(self.calls())), ("hook\n", 1))
        report = self.tmp / "report"
        self.files({"tools/check.sh": self.CHECK % 1})
        done = self.run_script("xcode/build.sh", CI_REPORT_FILE=str(report))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("build.before (tools/check.sh) failed with exit 1", done.stderr)
        self.assertEqual(self.calls(), [])
        self.assertIn('level=error rule="app-config" msg="wrong entitlement"', report.read_text())

    def test_a_script_that_is_not_tracked_fails_the_stage(self) -> None:
        self.files({**self.xcode_project(), "ci.yaml": "build:\n  before: tools/none.sh\n"})
        done = self.run_script("xcode/build.sh")
        self.assertIn("build.before names tools/none.sh", done.stderr)
        self.assertEqual((done.returncode != 0, self.calls()), (True, []))


class Lint(XcodeCase):
    ALSO = "#!/bin/sh\necho also >> \"$CALLS.also\"\nexit ${ALSO_EXIT:-0}\n"
    FORMAT = "lint:\n  swift_format: App Packages\n  also: tools/rules.sh\n"

    def setUp(self) -> None:
        super().setUp()
        self.files({"ci.yaml": self.FORMAT, "tools/rules.sh": self.ALSO, "App/A.swift": "", "Packages/B.swift": ""})

    def test_swift_format_takes_swiftlints_place_and_the_script_runs_after_it(self) -> None:
        for kind in ("xcode", "swiftpm"):
            self.passed(self.run_script(f"{kind}/lint.sh", **self.swiftlint_env()))
            self.assertEqual(self.calls("swift"), [["format", "lint", "--strict", "--recursive", "App", "Packages"]])
            self.assertEqual(self.calls("swiftlint"), [])
        self.assertEqual(Path(f"{self.calls_file}.also").read_text(), "also\nalso\n")

    def test_with_a_swiftlint_configuration_both_run(self) -> None:
        self.files({".swiftlint.yml": ""})
        self.passed(self.run_script("xcode/lint.sh", **self.swiftlint_env()))
        self.assertEqual((len(self.calls("swiftlint")), len(self.calls("swift"))), (1, 1))

    def test_a_format_finding_fails_with_a_report_line_and_the_script_still_runs(self) -> None:
        report = self.tmp / "report"
        finding = f"{self.project}/App/A.swift:2:1: error: [Indentation] unindent by 4 spaces\n"
        done = self.run_script("xcode/lint.sh", STUB_FORMAT=finding, CI_REPORT_FILE=str(report))
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn('level=error rule="Indentation" file="App/A.swift" line=2 msg="unindent by 4 spaces"',
                      report.read_text())
        self.assertIn('report="swift-format" errors=1', report.read_text())
        self.assertTrue(Path(f"{self.calls_file}.also").exists())

    def test_a_failing_script_fails_the_stage(self) -> None:
        done = self.run_script("xcode/lint.sh", ALSO_EXIT="78")
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn("lint.also (tools/rules.sh) failed with exit 78", done.stderr)

    def test_a_folder_without_swift_files_fails(self) -> None:
        self.files({"ci.yaml": "lint:\n  swift_format: Docs\n", "Docs/a.md": ""})
        done = self.run_script("xcode/lint.sh")
        self.assertIn("lint.swift_format names Docs, which holds no tracked .swift file", done.stderr)
        self.assertEqual((done.returncode, self.calls("swift")), (1, []))

    def test_a_folder_that_is_not_there_fails(self) -> None:
        self.files({"ci.yaml": "lint:\n  swift_format: Sources\n"})
        done = self.run_script("xcode/lint.sh")
        self.assertIn("lint.swift_format names Sources", done.stderr)
        self.assertEqual((done.returncode, self.calls("swift")), (1, []))


class Reader(unittest.TestCase):
    def test_what_is_refused(self) -> None:
        cases = {
            "xcode:\n  folders: App\n": "'folders' is not a key of xcode:",
            "xcode:\n  build: Debug\n": "xcode.build is a list",
            "xcode:\n  build:\n": "xcode.build needs at least one",
            "xcode:\n  build:\n    - Debug\n": "CONFIGURATION, DESTINATION",
            "xcode:\n  packages:\n    - ../other\n": "needs the path of a package folder",
            "xcode:\n  packages:\n    - a\n      - b\n": "wrong indentation",
            "xcode:\n  package_plugins: yes\n": "needs the word trusted",
            "xcode:\n  build_minutes: 0\n": "whole number of minutes",
            "xcode:\n  test_seconds: 5m\n": "whole number of seconds",
            "lint:\n  swift_format: /tmp\n": "needs the path of folders",
            "build:\n  after: x\n": "'after' is not a key of build:",
        }
        for text, message in cases.items():
            with self.subTest(text=text), self.assertRaisesRegex(ci_yaml.CiYamlError, message):
                ci_yaml.parse(text)

    def test_a_section_is_refused_on_another_kind(self) -> None:
        document = ci_yaml.parse(THREE)
        for kind, stage, refused in (("xcode", "build", False), ("flutter", "build", True),
                                     ("swiftpm", "test", True), ("", "test", False)):
            with self.subTest(kind=kind, stage=stage):
                try:
                    ci_yaml._refuse_other_kinds(document, kind, stage)
                    self.assertFalse(refused)
                except ci_yaml.CiYamlError:
                    self.assertTrue(refused)

    def test_the_schema_lists_the_same_sections_and_keys(self) -> None:
        schema = json.loads((ROOT / "docs/ci.schema.json").read_text())
        for section, keys in ci_yaml.SECTIONS.items():
            self.assertEqual(set(schema["properties"][section]["properties"]), set(keys), section)

    def test_the_documented_block_is_read(self) -> None:
        page = (ROOT / "docs/ci.example.yaml").read_text()
        block = [line[4:] for line in page.splitlines() if line.startswith("#   ")]
        start = block.index("xcode:")
        parsed = ci_yaml.parse("\n".join(block[start:block.index("test_server:")]))  # a second file: not beside walk_lab
        self.assertEqual(parsed["xcode"]["packages"], ["Packages/Modules/*"])


if __name__ == "__main__":
    unittest.main()
