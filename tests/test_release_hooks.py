"""An app's own checks in the shared release (Agent State NS-50.15): hooks, pinned tools, google-services.json."""
from __future__ import annotations

import os
from pathlib import Path
import signal
import subprocess
import time
import unittest

from tests.release_fixture import CI_YAML, HOOKS, Project, STORE, machine, path_without_gem, services

KEY = " CI_ANDROID_PLAY_UPLOAD_KEYSTORE_PATH"  # a GitHub runner's upload key, for a signer check
VERSION = "--release --build-name 1.4.0 --build-number 42"
SERVICES = "android/app/google-services.json"


def lines(log: list[str]) -> list[str]:
    return [line for line in log if not line.startswith(("flutter pub get", "security "))]


def starts(log: list[str], *wanted: str) -> list[str]:
    return [line for line in lines(log) if line.startswith(wanted)]


class HookTests(unittest.TestCase):
    def test_android_runs_the_hooks_around_the_build_and_publishes_after_them(self):
        result, log = Project().release("android", **STORE)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([line.split(" |")[0] for line in lines(log)], [
            "publish/play.sh --check", f"hook before_build android 1.4.0 42 check= seen=[{KEY}]", f"flutter build appbundle {VERSION}",
            f"hook before_upload android 1.4.0 42 check= seen=[{KEY}]", "file=app-release.aab archive=none evidence=0",
            "publish/play.sh "])

    def test_a_machine_ios_release_pins_the_tools_and_hands_the_hook_an_exported_ipa(self):
        result, log = Project().release("ios", **machine())
        self.assertEqual(result.returncode, 0, result.stderr)
        seen = [line.split(" -allow")[0].split(" |")[0] for line in lines(log)]
        order = ["xcodebuild -version", "xcrun --sdk iphoneos --show-sdk-version",
                 "hook before_build ios 1.4.0 42 check= seen=[]", "gem install cocoapods --version 1.16.2",
                 "pinned-pod --version", "flutter precache --ios", "pinned-pod install --deployment",
                 f"flutter build ios --config-only {VERSION}", "xcodebuild archive", "xcodebuild -exportArchive",
                 "hook before_upload ios 1.4.0 42 check= seen=[]",
                 "file=Runner.ipa archive=Runner.xcarchive evidence=0", "publish/testflight.sh "]
        at = [next(i for i, line in enumerate(seen) if line.startswith(wanted)) for wanted in order]
        self.assertEqual(at, sorted(at), "\n".join(seen))
        self.assertEqual(len(starts(log, "flutter build")), 1)

    def test_without_ci_yaml_only_the_target_with_a_podfile_installs_pods(self):
        for target in ("android", "ios", "macos"):
            with self.subTest(target=target):
                box = Project(ci_yaml=None)
                result, log = box.release(target, **machine(CI_YAML_MAPPED=""))
                self.assertEqual(result.returncode, 0, result.stderr)
                if target == "ios":
                    self.assertTrue(starts(log, "gem install cocoapods --version 1.17.0 "))
                    self.assertEqual(starts(log, "pinned-pod install"), ["pinned-pod install --deployment"])
                else:
                    self.assertFalse(starts(log, "gem", "pinned-pod", "flutter precache"))
                self.assertFalse(starts(log, "hook", "xcodebuild -exportArchive",
                                        "xcodebuild -version", "xcrun"), log)
                build = "appbundle" if target == "android" else f"{target} --config-only"
                self.assertEqual(starts(log, "flutter build"), [f"flutter build {build} {VERSION}"])

    def test_a_failing_or_changing_hook_stops_before_the_upload(self):
        cases = [("STUB_HOOK_FAIL", "before_build", "failed with exit", 0), ("STUB_HOOK_FAIL", "before_upload", "failed with exit", 1),
                 ("STUB_HOOK_TOUCH", "before_build", "changed tracked files", 0),
                 ("STUB_HOOK_TOUCH", "before_upload", "changed tracked files", 1)]
        for variable, hook, message, builds in cases:
            for target in ("android", "ios"):
                with self.subTest(hook=hook, variable=variable, target=target):
                    result, log = Project().release(target, **machine(**{variable: hook}))
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn(f"release.{hook} (tools/{hook}.sh) {message}", result.stderr)
                    self.assertEqual(len(starts(log, "flutter build")), builds)
                    self.assertFalse([line for line in log if line.startswith("publish/") and "--check" not in line])

    def test_a_hook_that_exits_78_fails_the_release_it_does_not_skip_it(self):
        result, _ = Project().release("android", STUB_HOOK_FAIL="before_build", STUB_HOOK_CODE="78", **STORE)
        self.assertEqual(result.returncode, 1)

    def test_no_store_credential_reaches_a_hook_and_the_upload_keystore_does(self):
        for target in ("android", "ios"):
            with self.subTest(target=target):
                env = machine(CI_ANDROID_PLAY_UPLOAD_KEYSTORE_PATH="/k.jks")
                result, log = Project().release(target, **env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual({line.split("seen=")[1] for line in starts(log, "hook")},
                                 {"[ CI_ANDROID_PLAY_UPLOAD_KEYSTORE_PATH]"})

    def test_a_bad_file_fails_at_the_start(self):
        cases = {"release:\n  before_build: /etc/passwd\n": "path of a file inside the repository",
                 "release:\n  before_build: ../x.sh\n": "path of a file inside the repository",
                 "release:\n  before_upload: tools/absent.sh\n": "is not a tracked file",
                 "test:\n  also: tools\n": "is not a tracked file",
                 "release:\n  after: x\n": "'after' is not a key of release:",
                 "release:\n  cocoapods: 1.16\n": "needs an exact version",
                 "release:\n  apple_sdk: newest\n": "needs a major version",
                 HOOKS + HOOKS: "given twice"}
        for text, message in cases.items():
            with self.subTest(text=text):
                result, log = Project(ci_yaml=text).release("android", **STORE)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertFalse(starts(log, "flutter build", "publish/", "hook"))

    def test_the_wrong_cocoapods_or_sdk_is_refused(self):
        for env, message, built in [({"STUB_POD": "1.15.0"}, "the installed pod is 1.15.0", 0),
                                    ({"STUB_XCODE": "26.4"}, "release.apple_sdk 27", 0),
                                    ({"STUB_SDK": "26.0"}, "release.apple_sdk 27", 0)]:
            with self.subTest(env=env):
                result, log = Project().release("ios", **machine(**env))
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(message, result.stderr)
                self.assertEqual(len(starts(log, "flutter build", "publish/")), built)


# A Ruby that starts and cannot install, and one that installs a pod that does not start.
NO_INSTALL = '#!/bin/sh\necho "cannot load such file -- socket" >&2\nexit 1\n'
DEAD_POD = r"""#!/usr/bin/env bash
while test $# -gt 0; do test "$1" != --bindir || bin="$2"; shift; done
mkdir -p "${bin}" && printf '#!/bin/sh\necho 1.16.2\nexit 1\n' > "${bin}/pod" && chmod +x "${bin}/pod"
echo "half installed"
"""


class GemTests(unittest.TestCase):
    def release(self, first: str, second: str | None = None):
        """An iOS release with `first` as the first gem on PATH; the next is the fixture's working one, or `second`."""
        box = Project()
        folder = box.root / "first ruby"
        folder.mkdir()
        gems = [folder / "gem", box.bin / "gem"]
        for path, text in zip(gems, (first, second)):
            if text:
                path.write_text(text)
                path.chmod(0o755)
        # the first folder twice: a gem is tried once
        path = os.pathsep.join([str(folder), str(folder), str(box.bin), path_without_gem()])
        result, log = box.release("ios", **machine(PATH=path))
        return result, log, [str(gem) for gem in gems]

    def test_the_next_gem_is_used_when_one_cannot_give_the_pinned_pod(self):
        for first in (NO_INSTALL, DEAD_POD):
            with self.subTest(first=first):
                result, log, gems = self.release(first)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"release.cocoapods 1.16.2: installed with {gems[1]}\n", result.stdout)
                self.assertNotIn("socket", result.stdout + result.stderr)
                self.assertNotIn("half installed", result.stdout + result.stderr)
                self.assertEqual(len(starts(log, "pinned-pod install --deployment")), 1)

    def test_no_working_gem_fails_before_the_build_and_names_each(self):
        result, log, gems = self.release(NO_INSTALL, DEAD_POD)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(f"no gem on PATH installed it, tried: {gems[0]}, {gems[1]}\n", result.stderr)
        self.assertIn("cannot load such file -- socket", result.stderr)
        self.assertIn("half installed", result.stderr)
        self.assertFalse(starts(log, "flutter build", "flutter precache", "publish/"))


class GoogleServicesTests(unittest.TestCase):
    def source(self, box: Project) -> str:
        path = box.root / "services.json"
        path.write_text("firebase-config")
        return str(path)

    def test_the_file_is_there_for_the_build_alone(self):
        for ci_yaml in (None, CI_YAML):
            for failing in ("", "fail"):
                with self.subTest(ci_yaml=bool(ci_yaml), build=failing):
                    box = Project(ci_yaml)
                    result, log = box.release("android", CI_ANDROID_PLAY_GOOGLE_SERVICES_PATH=self.source(box),
                                              STUB_BUILD=failing, **STORE)
                    self.assertEqual(result.returncode != 0, bool(failing), result.stderr)
                    self.assertIn("services -rw------- firebase-config", log)
                    self.assertFalse((box.project / SERVICES).exists())

    def test_a_stopped_job_removes_the_file(self):
        box = Project(None)
        environment = {k: v for k, v in os.environ.items() if not k.startswith(("CI_", "ANDROID_PLAY_UPLOAD_"))}
        environment.update(PATH=f"{box.bin}:{os.environ['PATH']}", STUB_LOG=str(box.log), STUB_BUILD="wait",
                           CI_OUT=str(box.out), CI_VERSION="1.4.0", CI_BUILD_NUMBER="42", GITHUB_ACTIONS="",
                           CI_ANDROID_PLAY_GOOGLE_SERVICES_PATH=self.source(box))
        process = subprocess.Popen(["bash", str(box.scripts / "flutter/release.sh")], cwd=box.project, env=environment,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            for _ in range(300):
                if box.log.exists() and "services " in box.log.read_text():
                    break
                time.sleep(0.1)
            self.assertTrue((box.project / SERVICES).exists())
            os.killpg(process.pid, signal.SIGTERM)  # agent-client ends the job's process group
            process.wait(timeout=20)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
        for _ in range(100):
            if not (box.project / SERVICES).exists():
                break
            time.sleep(0.1)
        self.assertFalse((box.project / SERVICES).exists())

    def test_a_checkout_that_has_the_file_is_refused_and_keeps_it(self):
        box = Project(None, files={SERVICES: "the project's own\n"})
        result, log = box.release("android", CI_ANDROID_PLAY_GOOGLE_SERVICES_PATH=self.source(box), **STORE)
        self.assertEqual(result.returncode, 2)
        self.assertIn("already has android/app/google-services.json", result.stderr)
        self.assertEqual((box.project / SERVICES).read_text(), "the project's own\n")
        self.assertFalse(starts(log, "flutter build", "publish/play.sh  "))

    def test_a_machine_takes_the_secret_ci_yaml_maps_and_only_then(self):
        name = "ANDROID_GOOGLE_SERVICES_JSON_BASE64"
        box = Project(f"secrets:\n  {name}: XYZ\n")
        result, log = box.release("android", **machine(CI_YAML_MAPPED=name, **{name: services()}))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("services -rw------- firebase-config", log)
        self.assertFalse((box.project / SERVICES).exists())
        result, log = Project(None).release("android", **machine(CI_YAML_MAPPED="", **{name: services()}))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(starts(log, "services"))


class TestAlsoTests(unittest.TestCase):
    ALSO = '#!/usr/bin/env bash\necho "also ran" >> "${STUB_LOG}"\nexit "${STUB_ALSO:-0}"\n'

    def stage(self, **env: str):
        box = Project("test:\n  also: tools/also.sh\n", files={"tools/also.sh": self.ALSO})
        return box.release("android", "test", **env)

    def test_it_runs_after_passed_tests_and_its_failure_fails_the_stage(self):
        result, log = self.stage()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(log[-1], "also ran")
        result, _ = self.stage(STUB_ALSO="78")
        self.assertEqual(result.returncode, 1)
        self.assertIn("test.also (tools/also.sh) failed", result.stderr)

    def test_its_failure_is_in_the_report_as_failed_and_it_can_report_itself(self):
        own = '#!/usr/bin/env bash\n"${CI_REPORT_TOOL}" line error "own finding"\nexit "${STUB_ALSO:-0}"\n'
        box = Project("test:\n  also: tools/also.sh\n", files={"tools/also.sh": own})
        report = box.root / "report"
        result, _ = box.release("android", "test", CI_REPORT_FILE=str(report), STUB_ALSO="1")
        self.assertEqual(result.returncode, 1, result.stderr)
        lines = report.read_text().splitlines()
        self.assertIn('level=error msg="own finding"', lines)
        self.assertIn('level=error test="test.also (tools/also.sh)" msg="test.also (tools/also.sh) failed with exit 1"', lines)
        self.assertEqual(lines[-1], 'level=info report="test.also" errors=1 warnings=0 tests=1 passed=0 failed=1 skipped=0')
        report.unlink()
        result, _ = box.release("android", "test", CI_REPORT_FILE=str(report))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('report="test.also"', report.read_text())

    def test_it_does_not_run_after_failed_or_selected_tests(self):
        box = Project("test:\n  also: tools/also.sh\n", files={"tools/also.sh": self.ALSO})
        (box.bin / "flutter").write_text('#!/bin/sh\ntest "$1" != test || exit 7\n')
        result, log = box.release("android", "test")
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertNotIn("also ran", log)
        result, log = self.stage(CI_TEST_SELECTORS="test/a_test.dart")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("also ran", log)


if __name__ == "__main__":
    unittest.main()
