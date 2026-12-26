"""ci-workflows #1297: the convention workflows cache the Flutter SDK, the pub cache and the Xcode compilation cache."""
from __future__ import annotations

import datetime
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts/ci" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cache = load("ci_cache")
prune = load("ci_cache_prune")
DAY = datetime.date(2026, 12, 23)
HOME = Path("/runner/temp")


def git_repo(files: dict) -> Path:
    directory = Path(tempfile.mkdtemp())
    subprocess.run(["git", "init", "-q", str(directory)], check=True)
    for name, content in files.items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    subprocess.run(["git", "add", "."], cwd=directory, check=True)
    return directory


def identity(kind, root, repository="StreamScapeTV/example-a", ref="main", is_tag="false", integration="main",
             xcode="17C52"):
    return cache.identity(kind, root, repository, ref, is_tag, "Linux" if kind != "xcode-compilation" else "macOS",
                          "X64" if kind != "xcode-compilation" else "ARM64", HOME, DAY, integration,
                          xcode_build=lambda: xcode)


def steps(path: str) -> list:
    document = yaml.safe_load((ROOT / path).read_text())
    if "jobs" in document:
        return document["jobs"]["stage"]["steps"]
    return document["runs"]["steps"]


def step(path: str, name: str) -> dict:
    return next(s for s in steps(path) if s.get("name") == name)


def a_commit(folder: Path) -> None:
    """A release records the commit it built (release_artifact.py)."""
    subprocess.run("git init -q && git add -A && git -c user.name=t -c user.email=t@example.com commit -qm c", shell=True, cwd=folder, check=True)


# xcodebuild -exportArchive leaves the file it exported
EXPORT = 'while test $# -gt 0; do test "$1" != -exportPath || { mkdir -p "$2"; : > "$2/App.ipa"; }; shift; done\n'


class FlutterVersionTests(unittest.TestCase):
    def test_flutter_version_then_fvmrc_then_stable(self):
        self.assertEqual(cache.flutter_version(git_repo({".flutter-version": " 3.41.4\n"})), "3.41.4")
        self.assertEqual(cache.flutter_version(git_repo({".fvmrc": '{"flutter": "3.47.3"}'})), "3.47.3")
        self.assertEqual(cache.flutter_version(git_repo({".flutter-version": "beta", ".fvmrc": '{"flutter": "3.47.3"}'})),
                         "beta")
        self.assertEqual(cache.flutter_version(git_repo({"README.md": "x"})), "stable")
        self.assertEqual(cache.flutter_version(git_repo({".fvmrc": "not json"})), "stable")
        with self.assertRaises(SystemExit):
            cache.flutter_version(git_repo({".flutter-version": "3.41.4;rm"}))


class FlutterSdkCacheTests(unittest.TestCase):
    def test_one_entry_per_version_shared_by_every_project(self):
        root = git_repo({".flutter-version": "3.41.4\n"})
        a = identity("flutter-sdk", root, repository="StreamScapeTV/example-a")
        b = identity("flutter-sdk", root, repository="StreamScapeTV/example-b", ref="feature", integration="develop")
        self.assertEqual(a["key"], "flutter-sdk-v1-Linux-X64-3.41.4")
        self.assertEqual(a["key"], b["key"])
        self.assertEqual(a["restore_keys"], "", "another version is another SDK")
        self.assertEqual(a["paths"], "/runner/temp/streamscape-ci-flutter-sdk/3.41.4")
        self.assertEqual((a["save_allowed"], b["save_allowed"]), ("true", "false"))
        self.assertTrue(prune.member({"key": a["key"], "ref": "refs/heads/main"}).family.name == "flutter-sdk")

    def test_a_channel_is_never_cached(self):
        for pin in ("stable", "beta", "master"):
            self.assertEqual(identity("flutter-sdk", git_repo({".flutter-version": pin}))["enabled"], "false")
        self.assertEqual(identity("flutter-sdk", git_repo({".flutter-version": "3.38.0-0.2.pre"}))["enabled"], "true")

    def test_a_tag_or_unknown_integration_branch_never_saves(self):
        root = git_repo({".flutter-version": "3.41.4"})
        self.assertEqual(identity("flutter-sdk", root, ref="v1.0.0", is_tag="true")["save_allowed"], "false")
        self.assertEqual(identity("flutter-sdk", root, integration="none")["save_allowed"], "false")


class PubCacheTests(unittest.TestCase):
    def test_keyed_by_project_and_lockfile_with_a_cross_project_fallback(self):
        root = git_repo({"pubspec.lock": "packages: {}\n", "app/pubspec.lock": "packages: {a: 1}\n"})
        trusted = identity("flutter-pub", root)
        branch = identity("flutter-pub", root, ref="feature")
        repo = trusted["key"].split("-")[-2]
        shared = "ci-flutter-pub-v1-Linux-X64-"
        self.assertRegex(trusted["key"], rf"^{shared}[0-9a-f]{{16}}-[0-9a-f]{{32}}$")
        self.assertEqual(trusted["restore_keys"], "", "the saving run holds one lockfile's packages only")
        self.assertEqual(branch["restore_keys"], f"{shared}{repo}-\n{shared}")
        self.assertEqual(trusted["paths"], "/runner/temp/pub-cache")
        other = git_repo({"pubspec.lock": "packages: {b: 2}\n", "app/pubspec.lock": "packages: {a: 1}\n"})
        self.assertNotEqual(identity("flutter-pub", other)["key"], trusted["key"])
        self.assertEqual(prune.member({"key": trusted["key"], "ref": "refs/heads/main"}).family.name, "flutter-pub")

    def test_no_lockfile_no_cache(self):
        self.assertEqual(identity("flutter-pub", git_repo({"pubspec.yaml": "name: x"}))["enabled"], "false")


class XcodeCompilationCacheTests(unittest.TestCase):
    def test_keyed_by_project_xcode_dependencies_and_day(self):
        root = git_repo({"App.xcodeproj/project.pbxproj": "x", "Package.resolved": '{"pins": []}'})
        trusted = identity("xcode-compilation", root)
        branch = identity("xcode-compilation", root, ref="feature")
        self.assertRegex(trusted["key"],
                         r"^ci-xcode-compilation-v1-macOS-ARM64-[0-9a-f]{16}-x17C52-[0-9a-f]{32}-20261223$")
        prefix = trusted["key"].rsplit("-", 2)[0] + "-"
        self.assertEqual(trusted["restore_keys"], f"{prefix}{trusted['fingerprint']}-202612",
                         "the saving run starts fresh each month")
        self.assertEqual(branch["restore_keys"], f"{prefix}{trusted['fingerprint']}-\n{prefix}")
        self.assertNotEqual(identity("xcode-compilation", root, xcode="17E100")["key"], trusted["key"])
        self.assertEqual(trusted["paths"], "/runner/temp/xcode-compilation-cache")
        self.assertEqual(prune.member({"key": trusted["key"], "ref": "refs/heads/main"}).family.name,
                         "xcode-compilation")

    def test_without_xcode_or_packages(self):
        self.assertEqual(identity("xcode-compilation", git_repo({"a": "b"}), xcode=None)["enabled"], "false")
        self.assertEqual(identity("xcode-compilation", git_repo({"a": "b"}))["enabled"], "true")

    def test_the_sweep_keeps_the_newest_entry_per_project(self):
        base = "ci-xcode-compilation-v1-macOS-ARM64-" + "1" * 16 + "-x17C52-" + "a" * 32 + "-"
        pub = "ci-flutter-pub-v1-Linux-X64-" + "2" * 16 + "-"
        rows = [{"id": i, "key": key, "ref": "refs/heads/main", "created_at": f"2026-12-{day}T10:00:00Z",
                 "size_in_bytes": 1}
                for i, (key, day) in enumerate([(base + "20261221", "21"), (base + "20261222", "22"),
                                                (pub + "b" * 32, "21"), (pub + "c" * 32, "22")])]
        self.assertEqual([e["key"] for e in prune.sweep_plan(rows)], [pub + "b" * 32, base + "20261221"])


def env_without_job_options() -> dict:
    """This process's environment without the CI_* variables of the job that runs the suite: they steer the stage scripts."""
    return {name: value for name, value in os.environ.items() if not name.startswith("CI_")}


class XcodeScriptTests(unittest.TestCase):
    def run_script(self, name: str, cache_dir: str) -> list:
        fake = Path(tempfile.mkdtemp())
        log = fake / "args"
        (fake / "ExportOptions.plist").write_text("plist")
        (fake / "xcodebuild").write_text(f'#!/bin/sh\nfor a; do printf "%s\\n" "$a"; done >> "{log}"\n' + EXPORT)
        (fake / "xcodebuild").chmod(0o755)
        a_commit(fake)
        env = dict(env_without_job_options(), PATH=f"{fake}:{os.environ['PATH']}", CI_SCHEME="App", CI_OUT=str(fake),
                   CI_DESTINATION="platform=macOS", CI_TEST_PLAN="UI", CI_VERSION="1.0", CI_BUILD_NUMBER="1",
                   CI_COMPILATION_CACHE_DIR=cache_dir,
                   GITHUB_ACTIONS="true")  # release.sh build: the archive and export only
        script, *part = name.split()
        subprocess.run(["bash", str(ROOT / "scripts/ci/xcode" / script), *part], env=env, check=True, cwd=fake)
        return log.read_text().splitlines()

    def test_a_release_finds_the_project_in_its_subfolder(self):
        repo = Path(tempfile.mkdtemp())
        schemes = repo / "App/One.xcodeproj/xcshareddata/xcschemes"
        schemes.mkdir(parents=True)
        (schemes / "One.xcscheme").write_text("scheme")
        (repo / "App/ExportOptions.plist").write_text("plist")
        subprocess.run("git init -q && git add -A", shell=True, cwd=repo, check=True)
        a_commit(repo)
        (repo / "xcodebuild").write_text('#!/bin/sh\necho "$(basename "$PWD") $*" >> "$CI_OUT/args"\n' + EXPORT)
        (repo / "xcodebuild").chmod(0o755)
        env = dict(env_without_job_options(), PATH=f"{repo}:{os.environ['PATH']}", CI_OUT=str(repo), CI_SCHEME="", CI_BUILD_NUMBER="",
                   CI_VERSION="1.2.3_45", GITHUB_ACTIONS="true")
        subprocess.run(["bash", str(ROOT / "scripts/ci/xcode/release.sh"), "build"], env=env, check=True, cwd=repo)
        archive = (repo / "args").read_text().splitlines()[0]
        self.assertTrue(archive.startswith("App archive -scheme One "), archive)
        self.assertIn("MARKETING_VERSION=1.2.3 CURRENT_PROJECT_VERSION=45", archive)

    def test_compiling_scripts_pass_the_compilation_cache_when_given(self):
        for name in ("build.sh", "test.sh", "ui-test.sh", "release.sh build"):
            args = self.run_script(name, "/tmp/cas dir")
            self.assertIn("COMPILATION_CACHE_ENABLE_CACHING=YES", args, name)
            self.assertIn("COMPILATION_CACHE_CAS_PATH=/tmp/cas dir", args, name)
            args = self.run_script(name, "")
            self.assertFalse([a for a in args if a.startswith("COMPILATION_CACHE")], name)


DEVICES = """== Devices ==
-- iOS 18.2 --
    iPhone 16 (11111111-1111-1111-1111-111111111111) (Shutdown)
-- iOS 27.3 --
    shots-iphone (22222222-2222-2222-2222-222222222222) (Shutdown)
    iPad (A16) (33333333-3333-3333-3333-333333333333) (Shutdown)
    iPhone SE (3rd generation) (AAAAAAAA-4444-4444-4444-444444444444) (Shutdown)
    iPhone 18 (55555555-5555-5555-5555-555555555555) (Booted)
-- tvOS 26.5 --
    Apple TV 4K (3rd generation) (66666666-6666-6666-6666-666666666666) (Shutdown)
"""


class XcodeSchemeAndDestinationTests(unittest.TestCase):
    """A request that names no scheme or destination (ASS#860): scripts/ci/xcode-common.sh."""

    def run_script(self, name: str, schemes=("One",), devices=DEVICES, **env):
        repo = Path(tempfile.mkdtemp())
        folder = repo / "One.xcodeproj/xcshareddata/xcschemes"
        folder.mkdir(parents=True)
        for scheme in schemes:
            (folder / f"{scheme}.xcscheme").write_text("scheme")
        (repo / "ExportOptions.plist").write_text("plist")
        (repo / "devices").write_text(devices)
        (repo / "xcodebuild").write_text('#!/bin/sh\necho "$*" >> "$CI_OUT/args"\n' + EXPORT)
        (repo / "xcrun").write_text(f'#!/bin/sh\ncat "{repo}/devices"\n')
        a_commit(repo)
        for tool in ("xcodebuild", "xcrun"):
            (repo / tool).chmod(0o755)
        full = dict(env_without_job_options(), PATH=f"{repo}:{os.environ['PATH']}", CI_OUT=str(repo), CI_TEST_PLAN="UI", CI_VERSION="1.0",
                    CI_COMPILATION_CACHE_DIR="", GITHUB_ACTIONS="true", **env)
        script, *part = name.split()
        done = subprocess.run(["bash", str(ROOT / "scripts/ci/xcode" / script), *part], env=full, cwd=repo, capture_output=True, text=True)
        calls = (repo / "args").read_text().splitlines() if (repo / "args").exists() else []
        return done, calls

    def test_every_script_takes_the_only_shared_scheme(self):
        for name in ("build.sh", "test.sh", "ui-test.sh", "release.sh build"):
            done, calls = self.run_script(name)
            self.assertEqual(done.returncode, 0, (name, done.stderr))
            self.assertIn("-scheme One ", calls[0], name)

    def test_several_shared_schemes_without_a_name_end_with_their_names(self):
        for name in ("build.sh", "test.sh", "ui-test.sh", "release.sh build"):
            done, calls = self.run_script(name, schemes=("App", "Tool"))
            self.assertNotEqual(done.returncode, 0, name)
            self.assertIn("name one (options.scheme): App, Tool", done.stderr, name)
            self.assertEqual(calls, [], name)
        done, calls = self.run_script("build.sh", schemes=("App", "Tool"), CI_SCHEME="Tool")
        self.assertIn("-scheme Tool ", calls[0])

    def test_no_shared_scheme_is_said(self):
        done, calls = self.run_script("build.sh", schemes=())
        self.assertIn("no shared scheme", done.stderr)
        self.assertEqual((done.returncode != 0, calls), (True, []))

    def test_the_destination_of_a_request_that_names_none(self):
        cases = {"": "platform=iOS Simulator,id=AAAAAAAA-4444-4444-4444-444444444444",
                 "ios": "platform=iOS Simulator,id=AAAAAAAA-4444-4444-4444-444444444444",
                 "tvos": "platform=tvOS Simulator,id=66666666-6666-6666-6666-666666666666", "macos": "platform=macOS"}
        for name in ("test.sh", "ui-test.sh"):
            for target, expected in cases.items():
                with self.subTest(name=name, target=target):
                    done, calls = self.run_script(name, CI_PRODUCT_TARGET=target)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertEqual(len(calls), 2)
                    for call in calls:
                        self.assertIn(f"-destination {expected} -derivedDataPath", call)

    def test_a_runners_default_name_is_replaced_and_a_named_destination_is_kept(self):
        fixed = "platform=iOS Simulator,name=iPhone 16"
        _done, calls = self.run_script("test.sh", CI_DESTINATION=fixed, CI_OPTIONS_JSON="{}")
        self.assertIn("id=AAAAAAAA-", calls[0])
        _done, calls = self.run_script("test.sh", CI_DESTINATION="x", CI_OPTIONS_JSON='{"destination": "platform=macOS"}')
        self.assertIn("-destination platform=macOS ", calls[0])
        _done, calls = self.run_script("test.sh", CI_DESTINATION=fixed)  # by hand
        self.assertIn(f"-destination {fixed} ", calls[0])

    def test_no_simulator_of_the_platform_is_said(self):
        done, calls = self.run_script("test.sh", devices="== Devices ==\n")
        self.assertIn("no available iPhone simulator", done.stderr)
        self.assertEqual((done.returncode != 0, calls), (True, []))


class WorkflowTests(unittest.TestCase):
    STAGE = ".github/workflows/ci-kind-stage.yml"

    def test_setup_flutter_restores_both_and_saves_the_sdk_before_any_project_script(self):
        action = steps("actions/setup-flutter/action.yml")
        names = [s["name"] for s in action]
        self.assertLess(names.index("Restore the Flutter SDK"), names.index("Install the Flutter SDK"))
        self.assertLess(names.index("Install the Flutter SDK"), names.index("Save the Flutter SDK (integration branch only)"))
        save = action[names.index("Save the Flutter SDK (integration branch only)")]
        self.assertEqual((save["with"]["phase"], save["with"]["kind"]), ("save", "flutter-sdk"))
        for needed in ("save_allowed == 'true'", "exact_hit != 'true'", "inputs.save != 'false'"):
            self.assertIn(needed, save["if"])
        install = action[names.index("Install the Flutter SDK")]["run"]
        self.assertIn("ci_cache.py flutter-version", install)
        self.assertIn("PUB_CACHE=${RUNNER_TEMP}/pub-cache", install)

    def test_the_stage_passes_the_token_and_saves_only_after_a_passing_stage(self):
        setup = step(self.STAGE, "Set up Flutter (source .flutter-version, else .fvmrc, else stable)")
        self.assertEqual(setup["with"]["token"], "${{ steps.setup.outputs.token }}")
        names = [s.get("name") for s in steps(self.STAGE)]
        run = names.index("Run the stage script")
        for name in ("Save the pub cache (integration branch only)",
                     "Save the Xcode compilation cache (integration branch only)"):
            save = step(self.STAGE, name)
            self.assertGreater(names.index(name), run)
            self.assertIn("steps.run.outputs.result == 'passed'", save["if"])
            self.assertEqual(save["with"]["phase"], "save")
            self.assertEqual(save["with"]["save_partial"], "false")
        self.assertLess(names.index("Restore the Xcode compilation cache"), run)
        self.assertLess(names.index("Point xcodebuild at the compilation cache"), run)

    def test_ci_cache_saves_only_from_the_default_branch_of_ci_workflows(self):
        identity_step = next(s for s in steps("actions/ci-cache/action.yml") if s.get("id") == "identity")
        self.assertEqual(identity_step["env"]["WORKFLOW_REF"], "${{ github.ref }}")
        self.assertIn('"${WORKFLOW_REF}" != "refs/heads/${CENTRAL_DEFAULT_BRANCH}"', identity_step["run"])


if __name__ == "__main__":
    unittest.main()
