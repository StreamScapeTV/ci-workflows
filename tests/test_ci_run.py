"""ci_kind.py detection and the ci_run.py ladder (docs/convention-ci.md), with fake tools on PATH."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci"))
import ci_kind  # noqa: E402


def repo(files: dict, executable=()) -> Path:
    directory = Path(tempfile.mkdtemp())
    subprocess.run(["git", "init", "-q", str(directory)], check=True)
    for name, content in files.items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        if name in executable:
            path.chmod(0o755)
    subprocess.run(["git", "add", "."], cwd=directory, check=True)
    return directory


# A fake tool: records "<tool> <args>" and runs the shell snippet given for its first argument (to create outputs).
FAKE = """#!/bin/sh
echo "$(basename "$0") $*" >> "$CALLS"
case "$1" in
%s
esac
exit 0
"""


def tools(**snippets) -> tuple:
    directory = Path(tempfile.mkdtemp())
    calls = directory / "calls"
    calls.touch()
    for tool, cases in snippets.items():
        path = directory / tool
        path.write_text(FAKE % cases)
        path.chmod(0o755)
    return directory, calls


def ci_run(op, source, bin_dir, calls, *extra):
    out = Path(tempfile.mkdtemp()) / "out"
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", CALLS=str(calls), CI_SECRET_X="supersecretvalue")
    env.pop("GITHUB_OUTPUT", None)
    done = subprocess.run([sys.executable, str(ROOT / "scripts/ci/ci_run.py"), op, "--source", str(source),
                           "--out", str(out), *extra], env=env, capture_output=True, text=True)
    result = json.loads((out / "result.json").read_text()) if (out / "result.json").exists() else {}
    return done, {k: v["result"] for k, v in result.get("stages", {}).items()}, out, calls.read_text().splitlines()


class KindTests(unittest.TestCase):
    def test_detection_first_match_wins_and_ci_kind_decides(self):
        cases = {
            "flutter": {"pubspec.yaml": "name: a\n", "android/build.gradle": ""},
            "xcode": {"App.xcodeproj/project.pbxproj": "", "Package.swift": ""},
            "swiftpm": {"Package.swift": ""},
            "gradle": {"gradlew": "", "build.gradle.kts": ""},
            "node": {"package.json": "{}", "package-lock.json": "{}"},
            "python": {"pyproject.toml": ""},
            "dotnet": {"App.sln": ""},
        }
        for kind, files in cases.items():
            self.assertEqual(ci_kind.detect(repo(files)), kind)
        mixed = repo({"App.sln": "", "package.json": "{}", "pnpm-lock.yaml": ""})
        with self.assertRaisesRegex(ci_kind.KindError, "set ci_kind"):
            ci_kind.detect(mixed)
        self.assertEqual(ci_kind.resolve(mixed, "dotnet"), "dotnet")


class LadderTests(unittest.TestCase):
    def test_swiftpm_test_builds_once_and_tests_without_building(self):
        bin_dir, calls = tools(swift="")
        done, results, _out, seen = ci_run("test", repo({"Package.swift": ""}), bin_dir, calls)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(results, {"build": "passed", "test": "passed"})
        self.assertEqual([line.split()[:2] for line in seen], [["swift", "build"], ["swift", "test"]])
        self.assertIn("--skip-build", seen[1])

    def test_xcode_build_for_testing_then_test_without_building_on_the_same_xctestrun(self):
        bin_dir, calls = tools(xcodebuild='build-for-testing) d="$(echo "$*" | sed "s/.*-derivedDataPath \\([^ ]*\\).*/\\1/")"; '
                                          'mkdir -p "$d/Build/Products"; touch "$d/Build/Products/App_macosx.xctestrun";;')
        source = repo({"App.xcodeproj/project.pbxproj": ""})
        done, results, out, seen = ci_run("test", source, bin_dir, calls, "--options",
                                          json.dumps({"scheme": "App", "product_target": "macos"}))
        self.assertEqual(results, {"build": "passed", "test": "passed"}, done.stdout)
        self.assertEqual([line.split()[1] for line in seen], ["build-for-testing", "test-without-building"])
        self.assertIn(str(out / "dd/Build/Products/App_macosx.xctestrun"), seen[1])

    def test_a_failed_build_fails_the_rest_and_skip_is_honoured(self):
        bin_dir, calls = tools(dotnet="build) exit 1;;")
        source = repo({"App.sln": ""})
        done, results, _out, _seen = ci_run("ui-test", source, bin_dir, calls)
        self.assertEqual(done.returncode, 1)
        self.assertEqual(results, {"build": "failed", "test": "failed", "ui-test": "failed"})
        bin_dir, calls = tools(dotnet="")
        done, results, _out, seen = ci_run("test", source, bin_dir, calls, "--skip", "build")
        self.assertEqual(results, {"build": "skipped", "test": "passed"}, done.stdout)
        self.assertEqual(seen, ["dotnet restore", "dotnet test --no-restore -c Release"])

    def test_dotnet_test_reuses_the_build_of_the_same_process(self):
        bin_dir, calls = tools(dotnet="")
        _done, results, _out, seen = ci_run("test", repo({"App.sln": ""}), bin_dir, calls)
        self.assertEqual(results, {"build": "passed", "test": "passed"})
        self.assertEqual(seen, ["dotnet restore", "dotnet build --no-restore -c Release",
                                "dotnet test --no-build -c Release"])

    def test_flutter_build_keeps_the_app_in_out_and_test_needs_no_platform_build(self):
        bin_dir, calls = tools(flutter='build) mkdir -p build/app/outputs/flutter-apk; echo apk > build/app/outputs/flutter-apk/app-debug.apk;;')
        source = repo({"pubspec.yaml": "name: a\n", "android/build.gradle": "", "test/a_test.dart": ""})
        done, results, out, seen = ci_run("test", source, bin_dir, calls)
        self.assertEqual(results, {"build": "passed", "test": "passed"}, done.stdout)
        self.assertEqual(seen, ["flutter pub get", "flutter build apk --debug", "flutter test"])
        self.assertTrue((out / "flutter/android/app-debug.apk").is_file())

    def test_override_replaces_one_stage_and_can_call_the_standard_step(self):
        bin_dir, calls = tools(swift="")
        source = repo({"Package.swift": "", ".ci/test.sh": "#!/bin/sh\nci std test && echo extra-step-ran supersecretvalue\n"},
                      executable=(".ci/test.sh",))
        done, results, out, seen = ci_run("test", source, bin_dir, calls)
        self.assertEqual(results, {"build": "passed", "test": "passed"}, done.stdout)
        self.assertEqual([line.split()[:2] for line in seen], [["swift", "build"], ["swift", "test"]])
        log = (out / "logs/stage-test.log").read_text()
        self.assertIn("extra-step-ran", log)
        self.assertNotIn("supersecretvalue", log)

    def test_a_stage_the_kind_does_not_cover_is_skipped(self):
        bin_dir, calls = tools(swift="")
        _done, results, _out, _seen = ci_run("ui-test", repo({"Package.swift": ""}), bin_dir, calls)
        self.assertEqual(results, {"build": "passed", "test": "passed", "ui-test": "skipped"})


if __name__ == "__main__":
    unittest.main()
