"""The shared walk-lab operation (Agent State NS-54.25): scripts/ci/<kind>/walk-lab.sh, run in a checkout with stub tools.

The stubs log "<tool> <args>"; a build leaves the files the real tool leaves, so the test sees what is built, what is
installed and opened, and what the facts say.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]

STUB = r"""#!/usr/bin/env bash
tool="$(basename "$0")"
printf '%s %s\n' "${tool}" "$*" >> "${STUB_LOG}"
apk() { mkdir -p "$1" && touch "$1/app-debug.apk" && echo '{"applicationId": "dev.example.app"}' > "$1/output-metadata.json"; }
app() { mkdir -p "$1" && printf '<plist version="1.0"><dict><key>CFBundleIdentifier</key><string>com.example.app</string></dict></plist>' > "$1/Info.plist"; }
build() {
  if test -n "${STUB_BUILD_SLEEP:-}"; then sleep "${STUB_BUILD_SLEEP}"; echo late >> "${STUB_LOG}"; fi
  if test -n "${STUB_BUILD_FAILS:-}"; then echo "error: does not compile"; exit 1; fi
}
case "${tool} $*" in
  "flutter build apk"*) build; apk build/app/outputs/apk/debug ;;
  "flutter build ios"*) build; app build/ios/iphonesimulator/Runner.app ;;
  "gradlew "*) build; apk app/build/outputs/apk/debug ;;
  "xcodebuild build "*)
    build
    while test $# -gt 0; do test "$1" != -derivedDataPath || dd="$2"; shift; done
    app "${dd}/Build/Products/Debug-iphonesimulator/Demo.app" ;;
  *"getprop sys.boot_completed") echo 1 ;;
  *"am get-started-user-state 0")
    # the user stays locked for the first STUB_LOCKED questions
    if test "$(grep -c 'am get-started-user-state' "${STUB_LOG}")" -gt "${STUB_LOCKED:-0}"; then echo RUNNING_UNLOCKED
    else echo RUNNING_LOCKED; fi ;;
  *"resolve-activity"*) echo "dev.example.app/.MainActivity" ;;
  *"am start"*) echo "Status: ok" ;;
esac
"""

SERVER = """#!/usr/bin/env bash
echo "server $WALK_LAB_NAME $WALK_LAB_PORT $WALK_LAB_DEVICE" >> "$STUB_LOG"
echo "Server: http://127.0.0.1:$WALK_LAB_PORT" > "$WALK_LAB_FILE"
"""


class Box:
    def __init__(self, test: unittest.TestCase, kind: str = "flutter") -> None:
        folder = tempfile.TemporaryDirectory()
        test.addCleanup(folder.cleanup)
        base = Path(folder.name).resolve()
        self.project, self.log, self.facts = base / "project", base / "stub.log", base / "facts.txt"
        self.kind = kind
        bin_folder = base / "bin"
        bin_folder.mkdir()
        self.project.mkdir()
        for tool in ("flutter", "xcrun", "adb", "xcodebuild"):
            self.executable(bin_folder / tool, STUB)
        self.env = {key: value for key, value in os.environ.items() if not key.startswith(("CI_", "WALK_LAB_", "GIT_"))}
        self.env.update(PATH=f"{bin_folder}{os.pathsep}{self.env['PATH']}", STUB_LOG=str(self.log),
                        WALK_LAB_FILE=str(self.facts), WALK_LAB_NAME="lab-7", WALK_LAB_PORT="20700")
        self.write("lib/main.dart", "void main() {}\n")
        self.write("docs/a.md", "a\n")
        self.git("init", "-q")
        # an agent's checkout ignores its scratch folder
        self.write(".git/info/exclude", "build/\n.scratch/\n")
        self.commit()

    def executable(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)

    def write(self, name: str, text: str) -> None:
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def git(self, *args: str) -> None:
        subprocess.run(["git", "-C", str(self.project), "-c", "user.name=t", "-c", "user.email=t@example.com",
                        "-c", "commit.gpgsign=false", *args], check=True, env=self.env, capture_output=True)

    def commit(self) -> None:
        self.git("add", "-A")
        self.git("commit", "-qm", "x")

    def with_server(self, script: str = SERVER) -> None:
        self.executable(self.project / "tools/server.sh", script)
        self.write("ci.yaml", "walk_lab:\n  server: tools/server.sh\n")
        self.commit()

    def run(self, targets: str = "android", devices: str = "emulator-5554", **env: str) -> subprocess.CompletedProcess:
        self.log.write_text("")
        return subprocess.run(["bash", str(ROOT / "scripts/ci" / self.kind / "walk-lab.sh")], cwd=self.project,
                              env={**self.env, "WALK_LAB_TARGET": targets, "WALK_LAB_DEVICE": devices, **env},
                              capture_output=True, text=True, timeout=60)

    def calls(self, *starts: str) -> list:
        return [line for line in self.log.read_text().splitlines() if line.startswith(starts)]

    def builds(self) -> list:
        return [line for line in self.calls("flutter build", "gradlew", "xcodebuild ") if not line.endswith("-list -json")]


class WalkLabTest(unittest.TestCase):
    def assert_passed(self, result: subprocess.CompletedProcess) -> None:
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_without_a_server_the_app_is_built_installed_fresh_and_opened(self) -> None:
        box = Box(self)
        self.assert_passed(box.run())
        self.assertEqual(box.builds(), ["flutter build apk --debug"])
        device = [line.split(" ", 3)[3] for line in box.calls("adb ")]
        steps = [step for step in device if step.startswith(("uninstall", "install", "shell am start"))]
        self.assertEqual(steps, ["uninstall dev.example.app", "install build/app/outputs/apk/debug/app-debug.apk",
                                 "shell am start -W -n dev.example.app/.MainActivity"])
        self.assertEqual(box.facts.read_text(),
                         "App dev.example.app (android), installed fresh and open on device emulator-5554\n")

    def test_the_app_is_installed_and_opened_only_once_the_user_is_unlocked(self) -> None:
        box = Box(self)
        self.assert_passed(box.run(STUB_LOCKED="2"))
        device = [line.split(" ", 3)[3] for line in box.calls("adb ")]
        asked = [number for number, step in enumerate(device) if step.startswith("shell am get-started-user-state")]
        self.assertEqual(len(asked), 3)
        self.assertLess(asked[-1], device.index("install build/app/outputs/apk/debug/app-debug.apk"))

    def test_a_user_that_stays_locked_fails_and_nothing_is_installed(self) -> None:
        box = Box(self)
        # the 600 seconds pass at once
        box.executable(box.log.parent / "bin/sleep", "#!/bin/sh\n")
        result = box.run(STUB_LOCKED="100000")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("emulator emulator-5554 did not start or stayed locked", result.stderr)
        self.assertEqual([line for line in box.calls("adb ") if " install " in line or "am start" in line], [])
        self.assertFalse(box.facts.exists())

    def test_the_facts_of_the_server_follow_those_of_the_app(self) -> None:
        box = Box(self)
        box.with_server()
        self.assert_passed(box.run())
        self.assertEqual(box.calls("server "), ["server lab-7 20700 emulator-5554"])
        self.assertEqual(box.facts.read_text().splitlines(), [
            "App dev.example.app (android), installed fresh and open on device emulator-5554",
            "Server: http://127.0.0.1:20700"])

    def test_the_app_alone_is_made_when_the_server_runs_on_another_machine(self) -> None:
        box = Box(self)
        box.with_server()
        self.assert_passed(box.run(WALK_LAB_SERVER="none"))
        self.assertEqual(len(box.builds()), 1)
        self.assertEqual(box.calls("server "), [])
        self.assertNotIn("Server:", box.facts.read_text())

    def test_the_test_server_is_started_and_its_ports_are_forwarded_to_the_emulator(self) -> None:
        box = Box(self)
        box.executable(box.log.parent / "bin/docker", '#!/usr/bin/env bash\necho "docker $*" >> "${STUB_LOG}"\n')
        box.write("compose.yaml", "services: {}\n")
        box.write("ci.yaml", "test_server:\n  compose: compose.yaml\n  ports:\n    - api\n    - mail\n")
        box.commit()
        self.assert_passed(box.run())
        self.assertIn("docker compose -p lab-7 -f compose.yaml up -d --build --wait", box.calls("docker "))
        self.assertEqual([line.split(" ", 3)[3] for line in box.calls("adb ") if " reverse " in line],
                         ["reverse tcp:20700 tcp:20700", "reverse tcp:20701 tcp:20701"])
        facts = box.facts.read_text().splitlines()
        self.assertEqual(facts[:3], ["App dev.example.app (android), installed fresh and open on device emulator-5554",
                                     "api: localhost:20700", "mail: localhost:20701"])

    def test_it_builds_again_only_when_a_source_of_the_app_changed(self) -> None:
        box = Box(self)
        self.assert_passed(box.run())
        self.assert_passed(box.run())
        self.assertEqual(box.builds(), [])
        self.assertEqual(len(box.calls("adb -s emulator-5554 install")), 1)
        for name in ("docs/a.md", "README.md", "test/a_test.dart", "tool/seed.py", ".ci/walk.sh"):
            box.write(name, "changed\n")
        self.assert_passed(box.run())
        self.assertEqual(box.builds(), [], "uncommitted")
        box.commit()
        self.assert_passed(box.run())
        self.assertEqual(box.builds(), [], "committed")
        for name, step in (("lib/main.dart", "a change"), ("lib/new.dart", "a new file"), ("assets/a.md", "an asset")):
            box.write(name, "// changed\n")
            self.assert_passed(box.run())
            self.assertEqual(len(box.builds()), 1, step)
        box.commit()
        self.assert_passed(box.run())
        self.assertEqual(box.builds(), [], "the commit of what was built")
        (box.project / "lib/new.dart").unlink()
        self.assert_passed(box.run())
        self.assertEqual(len(box.builds()), 1, "a deleted file")

    def test_a_missing_app_or_a_failed_build_is_built_again(self) -> None:
        box = Box(self)
        self.assert_passed(box.run())
        shutil.rmtree(box.project / "build")
        self.assert_passed(box.run())
        self.assertEqual(len(box.builds()), 1)
        box.write("lib/main.dart", "// broken\n")
        self.assertNotEqual(box.run(STUB_BUILD_FAILS="1").returncode, 0)
        box.write("lib/main.dart", "void main() {}\n")
        self.assert_passed(box.run())
        self.assertEqual(len(box.builds()), 1, "the stamp of the build before the failed one does not count")

    def test_a_failed_server_ends_the_build(self) -> None:
        box = Box(self)
        box.with_server("#!/usr/bin/env bash\necho 'the backend did not come up'\nexit 3\n")
        result = box.run(STUB_BUILD_SLEEP="5")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("the backend did not come up", result.stderr)
        time.sleep(6)
        self.assertEqual(box.calls("late"), [])
        self.assertFalse(box.facts.exists())
        self.assertEqual(box.calls("adb "), [])

    def test_a_failed_build_ends_the_server(self) -> None:
        box = Box(self)
        box.with_server('#!/usr/bin/env bash\nsleep 5\necho late >> "$STUB_LOG"\n')
        result = box.run(STUB_BUILD_FAILS="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("error: does not compile", result.stderr)
        time.sleep(6)
        self.assertEqual(box.calls("late"), [])
        self.assertFalse(box.facts.exists())

    def test_two_targets_each_get_their_app_on_their_device(self) -> None:
        box = Box(self)
        self.assert_passed(box.run("ios android", "UDID-1 emulator-5554"))
        self.assertEqual(box.builds(), ["flutter build ios --simulator --debug", "flutter build apk --debug"])
        self.assertEqual([line for line in box.calls("xcrun ") if " uninstall " in line or " install " in line],
                         ["xcrun simctl uninstall UDID-1 com.example.app",
                          "xcrun simctl install UDID-1 build/ios/iphonesimulator/Runner.app"])
        self.assertEqual(box.calls("xcrun simctl launch"), ["xcrun simctl launch UDID-1 com.example.app"])
        # only waits: booting is agent-client's, and refused in a job (-b)
        self.assertEqual(box.calls("xcrun simctl bootstatus"), ["xcrun simctl bootstatus UDID-1"])
        self.assertEqual(box.facts.read_text().splitlines(), [
            "App com.example.app (ios), installed fresh and open on device UDID-1",
            "App dev.example.app (android), installed fresh and open on device emulator-5554"])

    def test_a_target_without_an_app_is_refused_before_anything_runs(self) -> None:
        box = Box(self)
        result = box.run("web", "none")
        self.assertIn("no app for target web", result.stderr)
        self.assertEqual(box.log.read_text(), "")

    def test_a_gradle_project_builds_with_its_wrapper_and_opens_the_debug_apk(self) -> None:
        box = Box(self, "gradle")
        box.executable(box.project / "gradlew", STUB)
        box.write("app/src/main.kt", "fun main() {}\n")
        box.commit()
        self.assert_passed(box.run())
        self.assertEqual(len(box.builds()), 1)
        self.assertIn("assembleDebug", box.builds()[0])
        self.assertIn("dev.example.app (android)", box.facts.read_text())
        box.write("app/src/test/MainTest.kt", "// a test\n")
        self.assert_passed(box.run())
        self.assertEqual(box.builds(), [])

    def test_an_xcode_project_opens_the_app_of_the_simulator(self) -> None:
        box = Box(self, "xcode")
        box.write("Demo.xcodeproj/xcshareddata/xcschemes/Demo.xcscheme", "<Scheme/>\n")
        box.commit()
        self.assert_passed(box.run("ios", "UDID-1", CI_SCHEME="Demo"))
        self.assertEqual(len(box.builds()), 1)
        self.assertIn("generic/platform=iOS Simulator", box.builds()[0])
        args = box.builds()[0].split()
        for flag in ("CODE_SIGNING_ALLOWED=YES", "CODE_SIGN_IDENTITY=-", "DEVELOPMENT_TEAM="):
            self.assertIn(flag, args)
        self.assertNotIn("CODE_SIGNING_ALLOWED=NO", args)
        self.assertIn("com.example.app (ios)", box.facts.read_text())
        # A previous unsigned build left only the source hash beside the app.
        work = box.project / ".scratch/walk-lab"
        old = subprocess.check_output(["git", "hash-object", "sources"], cwd=work)
        (work / "ios.stamp").write_bytes(old)
        self.assert_passed(box.run("ios", "UDID-1", CI_SCHEME="Demo"))
        self.assertEqual(len(box.builds()), 1)
        self.assert_passed(box.run("ios", "UDID-1", CI_SCHEME="Demo"))
        self.assertEqual(box.builds(), [])


if __name__ == "__main__":
    unittest.main()
