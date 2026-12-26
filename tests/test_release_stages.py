"""A release builds once, tests, and publishes exactly that build (Agent State NS-51.8, CW#1326): the real stage scripts
run one after the other with stub tools, as a job's Build, Test and Release steps do."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests.release_fixture import Project, STORE, git, machine
from tests.test_flutter_targets import IDENTITIES, PUBLISH_STUB, TARGETS, Sandbox
from tests.xcode_fixture import XcodeCase

ROOT = Path(__file__).resolve().parents[1]
RELEASE = json.dumps({"stages": ["build", "test", "release"]})
NO_RELEASE = json.dumps({"stages": ["build", "test"]})
# the upload of a stub also writes the SHA-256 of what lies in CI_OUT
HASHING = PUBLISH_STUB.replace('exit "${PUBLISH_EXIT', """case "$*" in *--check*) ;; *)
  for f in "${CI_OUT}"/dist/*; do test ! -f "$f" || python3 -c 'import hashlib,sys; print("sha", hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$f" >> "${STUB_LOG}"; done ;;
esac
exit "${PUBLISH_EXIT""")


def commit(box: Sandbox, name: str) -> None:
    git(box.project, "commit", "-q", "--allow-empty", "-m", name)


def record(box: Sandbox) -> dict:
    return json.loads((box.out / "release-artifact.json").read_text())


def builds(log: list[str]) -> list[str]:
    return [line for line in log if line.startswith(("flutter build", "dart run msix", "apple_manual", "xcodebuild archive"))]


def uploads(log: list[str]) -> list[str]:
    return [line for line in log if line.startswith("publish/") and "--check" not in line]


class Flutter(unittest.TestCase):
    def box(self, target: str) -> Sandbox:
        box = Sandbox()
        for name in ("play.sh", "testflight.sh", "registry.sh", "cloudflare.sh"):
            (box.scripts / "publish" / name).write_text(HASHING)
        return box

    def env(self, box: Sandbox, target: str, **extra: str) -> dict:
        env = {"CI_OPTIONS_JSON": RELEASE, **extra}
        if target in ("ios", "macos"):
            env = {"CI_SIGNING_KEYCHAIN": str(box.root / "signing.keychain-db"), "HOME": str(box.root / "home"),
                   "STUB_IDENTITIES": "\n".join(IDENTITIES.values()), **env}
        return env

    def stage(self, box: Sandbox, stage: str, target: str, **extra: str):
        return box.run(stage, target, **self.env(box, target, **extra))

    def test_each_target_is_built_once_and_that_file_is_published(self):
        for target in TARGETS:
            with self.subTest(target=target):
                box = self.box(target)
                done, built = self.stage(box, "build", target)
                self.assertEqual(done.returncode, 0, done.stderr)
                sha = record(box)["sha256"]
                done, tested = self.stage(box, "test", target)
                self.assertEqual(done.returncode, 0, done.stderr)
                done, released = self.stage(box, "release", target)
                self.assertEqual(done.returncode, 0, done.stderr)
                log = built + tested + released
                self.assertEqual(len([line for line in builds(log) if line.startswith("flutter build")]), 1, log)
                self.assertFalse([line for line in log if "--debug" in line or "--simulator" in line])
                self.assertFalse(builds(released))
                self.assertFalse(uploads(built + tested))
                self.assertEqual(len(uploads(released)), 1)
                self.assertEqual(record(box)["sha256"], sha)
                if target != "web":
                    self.assertIn(f"sha {sha}", released)

    def test_a_request_that_is_no_release_keeps_its_commands(self):
        box = Sandbox()
        for target, command in (("android", "flutter build apk --debug"), ("web", "flutter build web")):
            done, log = box.run("build", target, CI_OPTIONS_JSON=NO_RELEASE)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(log, ["flutter pub get", command])
            self.assertFalse((box.out / "release-artifact.json").exists())

    def test_a_project_with_its_own_release_script_keeps_the_build_it_had(self):
        box = self.box("android")
        own = box.project / ".ci/release.sh"
        own.parent.mkdir()
        own.write_text("#!/bin/sh\n")
        own.chmod(0o755)
        git(box.project, "add", ".ci")
        commit(box, "own release")
        done, log = self.stage(box, "build", "android")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(log, ["flutter pub get", "flutter build apk --debug"])

    def test_a_changed_file_or_fact_is_refused_and_nothing_is_uploaded(self):
        def change_file(box):
            (box.out / "dist/app-release.aab").write_text("another")
            return {}

        def change_commit(box):
            commit(box, "next")
            return {}

        cases = {"sha256": change_file, "commit": change_commit, "version": lambda box: {"CI_VERSION": "1.4.1"},
                 "build_number": lambda box: {"CI_BUILD_NUMBER": "43"}}
        for fact, change in cases.items():
            with self.subTest(fact=fact):
                box = self.box("android")
                self.stage(box, "build", "android")
                done, log = self.stage(box, "release", "android", **change(box))
                self.assertEqual(done.returncode, 1, done.stderr)
                self.assertIn(f"differs: {fact}", done.stderr)
                self.assertFalse(uploads(log) + builds(log))

    def test_a_record_of_another_target_is_refused(self):
        box = self.box("web")
        self.stage(box, "build", "web")
        done, log = self.stage(box, "release", "android")
        self.assertIn("differs: target", done.stderr)
        self.assertFalse(uploads(log) + builds(log))

    def test_a_file_the_upload_hook_changes_is_not_uploaded(self):
        box = Project("release:\n  before_upload: tools/change.sh\n",
                      files={"tools/change.sh": '#!/bin/sh\necho more >> "${CI_RELEASE_FILE}"\n'})
        done, log = box.release("android", **STORE)
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn("differs: sha256", done.stderr)
        self.assertFalse(uploads(log))

    def test_a_failed_upload_is_repeated_without_a_build(self):
        box = self.box("android")
        self.stage(box, "build", "android")
        done, _ = self.stage(box, "release", "android", PUBLISH_EXIT="1")
        self.assertEqual(done.returncode, 1)
        for stage in ("build", "release"):
            done, log = self.stage(box, stage, "android")
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertFalse(builds(log), log)
        self.assertEqual(len(uploads(log)), 1)

    def test_a_web_release_repeats_from_a_new_checkout_without_a_build(self):
        box = self.box("web")
        self.stage(box, "build", "web")
        self.stage(box, "release", "web", PUBLISH_EXIT="1")
        shutil.rmtree(box.project / "build")  # the next job has its own checkout
        done, log = self.stage(box, "release", "web")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(builds(log), log)
        self.assertEqual(len(uploads(log)), 1)
        self.assertTrue((box.project / "build/web/index.html").is_file())

    def test_without_a_build_step_a_stale_record_is_built_again(self):
        def other_version(box):
            return {"CI_VERSION": "1.4.1"}

        def missing_file(box):
            (box.out / "dist/app-release.aab").unlink()
            return {}

        no_build = json.dumps({"stages": ["test", "release"]})
        for change in (other_version, missing_file):
            for own_build in (False, True):
                with self.subTest(change=change.__name__, own_build=own_build):
                    box = self.box("android")
                    options = RELEASE
                    if own_build:
                        own = box.project / ".ci/build.sh"
                        own.parent.mkdir()
                        own.write_text("#!/bin/sh\n")
                        own.chmod(0o755)
                        git(box.project, "add", ".ci")
                        commit(box, "own build")
                    else:
                        options = no_build
                    self.stage(box, "release", "android", CI_OPTIONS_JSON=options)  # an earlier job's record stays
                    done, log = self.stage(box, "release", "android", CI_OPTIONS_JSON=options, **change(box))
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertEqual(len(builds(log)), 1, log)
                    self.assertEqual(len(uploads(log)), 1)

    def test_a_missing_file_after_the_build_step_of_this_job_is_refused(self):
        box = self.box("android")
        self.stage(box, "build", "android")
        (box.out / "dist/app-release.aab").unlink()
        done, log = self.stage(box, "release", "android")
        self.assertIn("differs: file", done.stderr)
        self.assertFalse(uploads(log) + builds(log))

    def test_a_failed_build_leaves_no_record_and_is_built_again(self):
        box = self.box("android")
        done, _ = self.stage(box, "build", "android", STUB_EXIT="1")
        self.assertNotEqual(done.returncode, 0)
        self.assertFalse((box.out / "release-artifact.json").exists())
        done, log = self.stage(box, "build", "android")
        self.assertEqual(len(builds(log)), 1)

    def test_without_a_build_step_the_release_step_builds_once_then_publishes(self):
        box = self.box("android")
        done, log = self.stage(box, "release", "android")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(builds(log)), 1)
        self.assertEqual(len(uploads(log)), 1)

    def test_an_already_released_build_passes_and_nothing_is_built(self):
        box = self.box("android")
        play = box.scripts / "publish/play.sh"
        play.write_text('#!/bin/sh\necho "publish/play.sh $*" >> "${STUB_LOG}"\ntest "$1" != --check || exit 10\n')
        for stage in ("build", "release"):
            done, log = self.stage(box, stage, "android")
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(log, ["flutter pub get", "publish/play.sh --check"])

    def test_a_release_check_builds_the_same_way_and_leaves_no_record_a_release_would_take(self):
        box = Project()
        done, released = box.release("android", **STORE)
        done, checked = box.release("android", "release-check", CI_VERSION="", CI_BUILD_NUMBER="", **STORE)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(builds(checked)), 1)
        self.assertFalse(uploads(checked))
        self.assertFalse((box.out / "release-artifact.json").exists())

    def test_a_machine_apple_release_records_the_archive(self):
        box = Project()
        env = machine(CI_OPTIONS_JSON=RELEASE, CI_EXPORT_OPTIONS="ios/ExportOptions.plist")
        done, built = box.release("ios", "build", **env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(record(box)["path"].endswith("Runner.xcarchive"))
        done, released = box.run("release", "ios", **{**env, "PATH": f"{box.bin}:{os.environ['PATH']}"})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(builds(built + released)), 2, built)  # flutter's configure step and the one archive
        self.assertFalse(builds(released))


GRADLEW = r"""#!/usr/bin/env bash
echo "gradlew $*" >> "${STUB_LOG}"
case "$1" in
  tasks) printf 'app:testDebugUnitTest - x\n%s\n' "${STUB_TASKS:-}" ;;
  bundleRelease) mkdir -p app/build/outputs/bundle/release && echo aab > app/build/outputs/bundle/release/app-release.aab ;;
  assembleDebug|testDebugUnitTest|testReleaseUnitTest) ;;
esac
"""


class Gradle(unittest.TestCase):
    def box(self) -> Sandbox:
        box = Sandbox()
        shutil.copytree(ROOT / "scripts/ci/gradle", box.scripts / "gradle")
        for name in ("check-unpublished.sh", "play.sh"):
            (box.scripts / "publish" / name).write_text(HASHING)
        (box.project / "app").mkdir()
        (box.project / "gradlew").write_text(GRADLEW)
        (box.project / "gradlew").chmod(0o755)
        return box

    def stage(self, box: Sandbox, stage: str, **env: str):
        box.log.write_text("")
        environment = {"PATH": os.environ["PATH"], "STUB_LOG": str(box.log), "CI_OUT": str(box.out),
                       "CI_VERSION": "1.4.0", "CI_BUILD_NUMBER": "42", "CI_OPTIONS_JSON": RELEASE, "GITHUB_ACTIONS": "", **env}
        done = subprocess.run(["bash", str(box.scripts / "gradle" / f"{stage}.sh")], cwd=box.project, env=environment,
                              capture_output=True, text=True, timeout=60)
        return done, box.log.read_text().splitlines()

    def gradle(self, log: list[str]) -> list[str]:
        return [line.split()[1] for line in log if line.startswith("gradlew")]

    def test_a_release_builds_the_bundle_tests_the_release_classes_and_publishes_it(self):
        box = self.box()
        done, built = self.stage(box, "build")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.gradle(built), ["bundleRelease"])
        done, tested = self.stage(box, "test", STUB_TASKS="app:testReleaseUnitTest - x")
        self.assertEqual(self.gradle(tested), ["tasks", "testReleaseUnitTest"])
        done, released = self.stage(box, "release")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.gradle(released), [])
        self.assertIn(f"sha {record(box)['sha256']}", released)

    def test_on_github_the_upload_needs_the_token_of_its_version_check(self):
        token = {"UPLOAD_GUARD_TOKEN": "made-up", "UPLOAD_GUARD_REPOSITORY": "o/r", "UPLOAD_GUARD_ALLOW_TAG": ""}
        for env, passes, calls in (({"GITHUB_ACTIONS": "true"}, False, []),
                                   ({"GITHUB_ACTIONS": "true", **token}, True, ["publish/check-unpublished.sh ", "publish/play.sh "]),
                                   ({}, True, ["publish/play.sh "])):
            with self.subTest(env=env):
                box = self.box()
                done, log = self.stage(box, "release", **env)
                self.assertEqual(done.returncode == 0, passes, done.stderr)
                published = [line for line in log if line.startswith("publish/")]
                self.assertEqual([line[:len(start)] for line, start in zip(published, calls)], calls)
                self.assertEqual(len(published), len(calls), log)

    def test_a_project_without_the_release_test_task_runs_the_debug_tests(self):
        done, log = self.stage(self.box(), "test")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.gradle(log), ["tasks", "testDebugUnitTest"])

    def test_a_request_that_is_no_release_keeps_its_commands(self):
        box = self.box()
        for stage, command in (("build", "assembleDebug"), ("test", "testDebugUnitTest")):
            done, log = self.stage(box, stage, CI_OPTIONS_JSON=NO_RELEASE)
            self.assertEqual(self.gradle(log), [command])


class Xcode(XcodeCase):
    def test_a_release_archives_once_and_builds_no_simulator_app(self):
        self.files({**self.xcode_project(), "tools/before.sh": "#!/bin/sh\necho before\n",
                    "ci.yaml": "build:\n  before: tools/before.sh\n"})
        done = self.run_script("xcode/build.sh", CI_OPTIONS_JSON=RELEASE)
        self.passed(done)
        self.assertIn("build.before: tools/before.sh", done.stdout)
        self.assertEqual([call[0] for call in self.calls()], ["archive", "-exportArchive"])

    def test_the_release_step_of_a_machine_uploads_the_archive_and_builds_nothing(self):
        self.files(self.xcode_project())
        self.executable(self.bin / "plutil", "#!/bin/sh\n")
        for script, expected in (("xcode/build.sh", ["archive"]), ("xcode/release.sh", ["-exportArchive"])):
            self.passed(self.machine(script, CI_OPTIONS_JSON=RELEASE))
            self.assertEqual([call[0] for call in self.calls()], expected)

    def machine(self, script: str, **env: str):
        """run_script as a machine's job (no GitHub runner)."""
        base = {key: value for key, value in os.environ.items() if not key.startswith(("CI_", "GITHUB_"))}
        base.update(PATH=f"{self.bin}{os.pathsep}{base['PATH']}", CALLS=str(self.calls_file), CI_OUT=str(self.out),
                    CI_VERSION="1.0", **env)
        self.calls_file.write_text("")
        return subprocess.run(["bash", str(ROOT / "scripts/ci" / script)], cwd=self.project, env=base,
                              capture_output=True, text=True, timeout=120)


class PlayPackageName(unittest.TestCase):
    def test_an_unknown_package_name_says_what_to_set(self):
        with tempfile.TemporaryDirectory() as folder:  # a plain Gradle project: app/, no android/
            done = subprocess.run(["bash", str(ROOT / "scripts/ci/publish/play.sh"), "--check"], cwd=folder,
                                  env={"PATH": os.environ["PATH"], "CI_OPTIONS_JSON": "{}"}, capture_output=True, text=True)
        self.assertEqual(done.returncode, 2)
        self.assertIn("set options.package_name", done.stderr)


class Plan(unittest.TestCase):
    def plan(self, stages: list, own: tuple = (), **more: str) -> str:
        box = Sandbox()
        for name in own:
            path = box.project / ".ci" / name
            path.parent.mkdir(exist_ok=True)
            path.write_text("#!/bin/sh\n")
            path.chmod(0o755)
        git(box.project, "add", "-A")
        commit(box, "scripts")
        environment = {"PATH": os.environ["PATH"], "CI_OPTIONS_JSON": json.dumps({"stages": stages}), **more}
        return subprocess.run([sys.executable, str(ROOT / "scripts/ci/release_artifact.py"), "plan"], cwd=box.project,
                              env=environment, capture_output=True, text=True, check=True).stdout

    def test_where_the_release_file_is_made(self):
        self.assertEqual(self.plan(["build", "test", "release"]), "old=false\nat=build\n")
        self.assertEqual(self.plan(["test", "release"]), "old=false\nat=release\n")
        self.assertEqual(self.plan(["build", "release"], ("build.sh",)), "old=false\nat=release\n")
        self.assertEqual(self.plan(["build", "release"], ("release.sh",)), "old=true\nat=release\n")
        # a release check runs the shared script even there, so it gets the signing values of the shared release
        self.assertEqual(self.plan(["release"], ("release.sh",), RELEASE_CHECK="true"), "old=false\nat=release\n")
        self.assertEqual(self.plan(["build", "test"]), "old=false\nat=release\n")


if __name__ == "__main__":
    unittest.main()
