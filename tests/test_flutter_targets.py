"""Flutter targets (Agent State NS-50.11): build, ui-test and release of each of the six targets, one job per target.

Each target's script runs with stub tools that only log their arguments (and make the files the next command reads), so
the test sees the plain tool lines of each target. The publishing helpers run against a stub curl: a version the package
registry or Cloudflare already has is refused, never uploaded again, and the release refusal is per target.
"""
from __future__ import annotations

import base64
import collections
import json
import os
import re
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
TARGETS = ("android", "ios", "macos", "windows", "linux", "web")
# The OS each target builds on (Agent State NS-50.2) and the runner label Agent State gives it by default (NS-50.4).
RUNNER = {"android": "ubuntu-latest", "web": "ubuntu-latest", "linux": "ubuntu-latest",
          "ios": "macos-latest", "macos": "macos-latest", "windows": "windows-latest"}

# One stub for every tool: logs "<tool> <args>" and makes what the next line of the script reads.
STUB = r"""#!/usr/bin/env bash
tool="$(basename "$0")"
printf '%s %s\n' "${tool}" "$*" >> "${STUB_LOG}"
case "${tool} $*" in
  "flutter build appbundle"*) mkdir -p build/app/outputs/bundle/release && touch build/app/outputs/bundle/release/app-release.aab ;;
  "flutter build linux"*) mkdir -p build/linux/x64/release/bundle && touch build/linux/x64/release/bundle/app && chmod +x build/linux/x64/release/bundle/app ;;
  "flutter build web"*) mkdir -p build/web && touch build/web/index.html ;;
  "dart run msix:create"*)
    while test $# -gt 0; do case "$1" in --output-path) out="$2" ;; --output-name) name="$2" ;; esac; shift; done
    touch "${out}/${name}.msix" ;;
  "dpkg-deb"*) for last; do :; done; touch "${last}" ;;
  "security find-identity"*) printf '%s\n' "${STUB_IDENTITIES:-}" ;;
esac
exit "${STUB_EXIT:-0}"
"""

# A publishing helper stub: logs its name, arguments and which secret names it was given (never values).
PUBLISH_STUB = r"""#!/usr/bin/env bash
names=""
for n in GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64 APP_STORE_CONNECT_KEY_ID REGISTRY_WRITE_TOKEN CLOUDFLARE_API_TOKEN; do
  if test -n "${!n:-}"; then names="${names} ${n}"; fi
done
printf 'publish/%s %s |%s| altool=%s dist=%s\n' "$(basename "$0")" "$*" "${names}" "${CI_ALTOOL_TYPE:-}" "$(ls "${CI_OUT}/dist" | tr '\n' ' ')" >> "${STUB_LOG}"
exit "${PUBLISH_EXIT:-0}"
"""

# Stands in for scripts/ci/apple_manual_signing.py (tested in test_apple_manual_signing.py): logs and "exports".
SIGNING_STUB = """import os, sys
open(os.environ["STUB_LOG"], "a").write("apple_manual_signing.py " + " ".join(sys.argv[1:]) + "\\n")
open(sys.argv[2] + "/Runner." + ("ipa" if sys.argv[1] == "ios" else "pkg"), "w").close()
"""
IDENTITIES = {kind: f'  1) 0A "{kind}: Example (ABCDE12345)"' for kind in ("Apple Development", "Apple Distribution")}


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def looked_up(name: str) -> str:
    """A secret as a release step reads it: the one ci.yaml maps, else the standard one."""
    return "secrets[fromJSON(steps.ci_yaml.outputs.secrets || '{}').%s || '%s']" % (name, name)


class Sandbox:
    """A Flutter project folder, a copy of scripts/ci with stub publishing helpers, and stub tools on PATH."""

    def __init__(self, stub_publish: bool = True):
        self.root = Path(tempfile.mkdtemp())
        self.project = self.root / "project"
        self.project.mkdir()
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        subprocess.run(["git", "-C", str(self.project), "remote", "add", "origin",
                        "https://github.com/StreamScapeTV/example-app.git"], check=True)
        subprocess.run(["git", "-C", str(self.project), "-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-q",
                        "--allow-empty", "-m", "init"], check=True)
        (self.project / "integration_test").mkdir()
        (self.project / "integration_test/app_test.dart").write_text("void main() {}\n")
        self.scripts = self.root / "scripts/ci"
        shutil.copytree(ROOT / "scripts/ci/flutter", self.scripts / "flutter")
        shutil.copytree(ROOT / "scripts/ci/publish", self.scripts / "publish")
        for name in ("apple_signing_keychain.py", "report-common.sh", "report_lines.py", "report_readers.py", "quality_runs.py",
                     "quality_sarif.py", "ci_yaml.py", "ci_yaml_names.py", "ci_yaml_xcode.py", "test-also.sh"):
            shutil.copy(ROOT / "scripts/ci" / name, self.scripts)
        (self.scripts / "apple_manual_signing.py").write_text(SIGNING_STUB)
        if stub_publish:
            for name in ("play.sh", "testflight.sh", "registry.sh", "cloudflare.sh"):
                (self.scripts / "publish" / name).write_text(PUBLISH_STUB)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for tool in ("flutter", "dart", "xcodebuild", "xcrun", "chromedriver", "xvfb-run", "dpkg-deb", "security"):
            (self.bin / tool).write_text(STUB)
            (self.bin / tool).chmod(0o755)
        self.log = self.root / "log"
        self.out = self.root / "out"

    def run(self, stage: str, target: str, **env: str) -> tuple[subprocess.CompletedProcess, list[str]]:
        self.log.write_text("")
        environment = {k: v for k, v in os.environ.items() if not k.startswith(("CI_", "DISPLAY"))}
        environment.update(PATH=f"{self.bin}:{os.environ['PATH']}", STUB_LOG=str(self.log), CI_OUT=str(self.out),
                           CI_PRODUCT_TARGET=target, CI_VERSION="1.4.0", CI_BUILD_NUMBER="42")
        environment.update({"GITHUB_ACTIONS": "true", "APPLE_TEAM_ID": "", **env})  # a GitHub runner unless a test says otherwise
        result = subprocess.run(["bash", str(self.scripts / "flutter" / f"{stage}.sh")], cwd=self.project,
                                env=environment, capture_output=True, text=True, timeout=60)
        # without the file the test reporter writes (test_report_lines.py)
        return result, [re.sub(r" --file-reporter json:\S+", "", line) for line in self.log.read_text().splitlines()]


class FlutterTargetScriptTests(unittest.TestCase):
    def test_build_builds_each_target_with_its_own_flutter_command(self):
        expected = {"android": "flutter build apk --debug", "ios": "flutter build ios --simulator --debug",
                    "macos": "flutter build macos --debug", "windows": "flutter build windows --debug",
                    "linux": "flutter build linux --debug", "web": "flutter build web"}
        box = Sandbox()
        for target in TARGETS:
            with self.subTest(target=target):
                result, log = box.run("build", target)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(log, ["flutter pub get", expected[target]])
        result, log = box.run("build", "tvos")
        self.assertEqual(result.returncode, 2)
        self.assertIn("product_target must be", result.stderr)

    def test_ui_test_runs_the_integration_tests_on_each_target(self):
        box = Sandbox()
        expected = {
            "android": ["flutter test integration_test -d emulator-5554"],
            "ios": ["xcrun simctl boot iPhone 16", "flutter test integration_test -d iPhone 16"],
            "macos": ["flutter test integration_test -d macos"],
            "windows": ["flutter test integration_test -d windows"],
            "linux": ["xvfb-run -a flutter test integration_test -d linux"],
            # chromedriver runs in the background (its log line may come after the script ends)
            "web": ["flutter drive --driver=test_driver/integration_test.dart --target=integration_test/app_test.dart -d web-server"],
        }
        for target in TARGETS:
            with self.subTest(target=target):
                env = {"CI_DEVICE": "emulator-5554"} if target == "android" else {}
                result, log = box.run("ui-test", target, **env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(log[0], "flutter pub get")
                self.assertEqual(sorted(l for l in log[1:] if not l.startswith("chromedriver")), sorted(expected[target]))
        result, log = box.run("ui-test", "linux", DISPLAY=":1")
        self.assertEqual(log[1:], ["flutter test integration_test -d linux"])

    def test_test_selectors_replace_the_integration_test_folder(self):
        box = Sandbox()
        files = "integration_test/a_test.dart integration_test/b_test.dart"
        expected = {"android": f"flutter test {files} -d emulator-5554", "ios": f"flutter test {files} -d iPhone 16",
                    "macos": f"flutter test {files} -d macos", "windows": f"flutter test {files} -d windows",
                    "linux": f"xvfb-run -a flutter test {files} -d linux"}
        for target, command in expected.items():
            with self.subTest(target=target):
                env = {"CI_DEVICE": "emulator-5554"} if target == "android" else {}
                result, log = box.run("ui-test", target, CI_TEST_SELECTORS=files, **env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(log[-1], command)
        result, log = box.run("ui-test", "android", CI_TEST_SELECTORS="  ")
        self.assertEqual(log[1:], ["flutter test integration_test"])

    def test_release_builds_each_target_once_and_publishes_it_from_the_same_script(self):
        box = Sandbox()
        version = "--release --build-name 1.4.0 --build-number 42"
        dist = box.out / "dist"
        apple = {"CI_SIGNING_KEYCHAIN": str(box.root / "signing.keychain-db"), "HOME": str(box.root / "home"),
                 "STUB_IDENTITIES": "\n".join(IDENTITIES.values()), "APP_STORE_CONNECT_KEY_ID": "KEY1"}
        expected = {
            "android": ["publish/play.sh --check || altool=android dist=", f"flutter build appbundle {version}",
                        "publish/play.sh  || altool=android dist=app-release.aab "],
            "ios": [f"flutter build ios --config-only {version}",
                    f"apple_manual_signing.py ios {dist} -destination generic/platform=iOS",
                    "publish/testflight.sh  | APP_STORE_CONNECT_KEY_ID| altool=ios dist=Runner.ipa "],
            "macos": [f"flutter build macos --config-only {version}", f"apple_manual_signing.py macos {dist}",
                      "publish/testflight.sh  | APP_STORE_CONNECT_KEY_ID| altool=macos dist=Runner.pkg "],
            "windows": [f"publish/registry.sh generic {dist}/example-app_1.4.0_x64.msix --check || altool=windows dist=",
                        f"flutter build windows {version}",
                        f"dart run msix:create --build-windows false --version 1.4.0.0 --output-path {dist} --output-name example-app_1.4.0_x64",
                        f"publish/registry.sh generic {dist}/example-app_1.4.0_x64.msix || altool=windows dist=example-app_1.4.0_x64.msix "],
            "linux": [f"publish/registry.sh debian {dist}/example-app_1.4.0_amd64.deb --check || altool=linux dist=",
                      f"flutter build linux {version}",
                      f"publish/registry.sh debian {dist}/example-app_1.4.0_amd64.deb || altool=linux dist=example-app_1.4.0_amd64.deb "],
            "web": ["publish/cloudflare.sh --check || altool=web dist=", "flutter build web --release",
                    "publish/cloudflare.sh  || altool=web dist="],
        }
        for target in TARGETS:
            with self.subTest(target=target):
                shutil.rmtree(box.out, ignore_errors=True)
                result, log = box.run("release", target, **(apple if target in ("ios", "macos") else {}))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(log[0], "flutter pub get")
                log = [line for line in log[1:] if not line.startswith(("dpkg-deb", "security "))]
                self.assertEqual(log, expected[target])
                self.assertEqual(sum(1 for line in log if line.startswith("flutter build")), 1, "each target builds once")

    def test_a_build_number_is_part_of_the_version_in_the_registry(self):
        for target, name in (("windows", "example-app_1.4.0.42_x64.msix"), ("linux", "example-app_1.4.0-42_amd64.deb")):
            with self.subTest(target=target):
                box = Sandbox()
                result, log = box.run("release", target, CI_OPTIONS_JSON='{"build_number": 42}')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(any(line.startswith("publish/registry.sh") and name in line for line in log), log)
                if target == "windows":
                    self.assertTrue(any("--version 1.4.0.42 " in line for line in log), log)

    def test_a_version_with_its_build_number_is_split(self):
        box = Sandbox()
        result, log = box.run("release", "android", CI_VERSION="1.4.0_45", CI_BUILD_NUMBER="")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("flutter build appbundle --release --build-name 1.4.0 --build-number 45", log)

    def test_an_apple_release_on_github_needs_the_signing_keychain(self):
        box = Sandbox()
        for target in ("ios", "macos"):
            with self.subTest(target=target):
                result, log = box.run("release", target)
                self.assertEqual(result.returncode, 2)
                self.assertIn("CI_SIGNING_KEYCHAIN is required", result.stderr)
                self.assertFalse([line for line in log if line.startswith(("apple_manual", "xcodebuild", "publish/"))])

    def test_an_apple_release_on_a_machine_signs_with_the_xcode_account_even_with_a_key(self):
        box = Sandbox()
        for target in ("ios", "macos"):
            with self.subTest(target=target):
                result, log = box.run("release", target, GITHUB_ACTIONS="", APP_STORE_CONNECT_KEY_ID="KEY1")
                self.assertEqual(result.returncode, 0, result.stderr)
                builds = [line for line in log if line.startswith("xcodebuild")]
                self.assertEqual(len(builds), 1, log)
                self.assertIn("-allowProvisioningUpdates", builds[0])
                self.assertFalse([line for line in log if line.startswith("apple_manual")])

    def test_signing_runs_only_when_both_identities_of_the_signing_keychain_are_listed(self):
        box = Sandbox()
        keychain = str(box.root / "signing.keychain-db")
        for target in ("ios", "macos"):
            env = {"CI_SIGNING_KEYCHAIN": keychain}
            with self.subTest(target=target):
                home = box.root / f"home-{target}"
                result, log = box.run("release", target, HOME=str(home), STUB_IDENTITIES="\n".join(IDENTITIES.values()), **env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue((home / "Library/Preferences").is_dir())
                tools = [line for line in log if line.startswith(("security ", "apple_manual"))]
                self.assertEqual(tools[:3], ["security list-keychains -d user",
                                             f"security list-keychains -d user -s {keychain}",
                                             "security find-identity -v -p codesigning"])
                self.assertTrue(tools[3].startswith(f"apple_manual_signing.py {target}"))
            for missing in IDENTITIES:
                with self.subTest(target=target, missing=missing):
                    others = "\n".join(line for kind, line in IDENTITIES.items() if kind != missing)
                    result, log = box.run("release", target, HOME=str(box.root / "home"), STUB_IDENTITIES=others, **env)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(f"no {missing} identity is visible to Xcode", result.stderr)
                    self.assertFalse([line for line in log if line.startswith(("apple_manual", "publish/"))])

    def test_the_linux_release_is_an_amd64_debian_package(self):
        if not shutil.which("dpkg-deb"):
            self.skipTest("dpkg-deb is not installed")
        box = Sandbox()
        (box.bin / "dpkg-deb").unlink()  # the real one
        result, _ = box.run("release", "linux")
        self.assertEqual(result.returncode, 0, result.stderr)
        deb = box.out / "dist/example-app_1.4.0_amd64.deb"
        fields = subprocess.run(["dpkg-deb", "--field", str(deb)], capture_output=True, text=True, check=True).stdout
        self.assertIn("Package: example-app", fields)
        self.assertIn("Version: 1.4.0", fields)
        self.assertIn("Architecture: amd64", fields)
        files = subprocess.run(["dpkg-deb", "--contents", str(deb)], capture_output=True, text=True, check=True).stdout
        self.assertIn("./opt/example-app/app", files)
        self.assertIn("./usr/bin/example-app -> /opt/example-app/app", files)

    def test_a_refused_version_stops_the_release_before_the_build(self):
        box = Sandbox()
        for target in ("windows", "linux", "web"):
            with self.subTest(target=target):
                result, log = box.run("release", target, PUBLISH_EXIT="1")
                self.assertEqual(result.returncode, 1)
                self.assertFalse([line for line in log if line.startswith("flutter build")], "no build of a refused version")

    def test_an_unknown_target_fails_with_the_scripts_message(self):
        result, _ = Sandbox().run("release", "tvos")
        self.assertEqual(result.returncode, 2)
        self.assertIn("product_target must be android, ios, macos, windows, linux or web", result.stderr)


CURL = r"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
url = next(a for a in reversed(args) if a.startswith("https://"))
out = args[args.index("-o") + 1] if "-o" in args else None
upload = "--upload-file" in args
with open(os.environ["STUB_LOG"], "a") as log:
    log.write(("PUT " if upload else "GET ") + url + "\n")
answers = json.loads(os.environ.get("ANSWERS", "{}"))
code, body = 404, ""
for part, answer in answers.items():
    if part in url and (part.startswith("PUT ") == upload or not part.startswith(("PUT ", "GET "))):
        code, body = answer
for part, answer in answers.items():
    if part.startswith(("PUT ", "GET ")) and (part[:3] == "PUT") == upload and part[4:] in url:
        code, body = answer
if out and out != "/dev/null":
    open(out, "w").write(body if isinstance(body, str) else json.dumps(body))
if "-w" in args:
    sys.stdout.write(str(code))
sys.exit(0 if "-w" in args or code < 400 else 22)
"""


# Records what the Android build sees of the upload key; STUB_BUILD=fail fails it, =wait holds it until the job is stopped.
KEY_STUB = """#!/usr/bin/env bash
[[ "$2" == appbundle ]] || exit 0
path="${CI_ANDROID_PLAY_UPLOAD_KEYSTORE_PATH:-}"
{
  echo "path=${path}"
  echo "rest=${CI_ANDROID_PLAY_UPLOAD_KEYSTORE_PASSWORD:-},${CI_ANDROID_PLAY_UPLOAD_KEY_ALIAS:-},${CI_ANDROID_PLAY_UPLOAD_KEY_PASSWORD:-}"
  if [[ -f "${path}" ]]; then echo "mode=$(ls -l "${path}" | cut -c1-10)"; echo "content=$(cat "${path}")"; fi
} > "${STUB_LOG}.key"
[[ "${STUB_BUILD:-}" != fail ]] || exit 1
[[ "${STUB_BUILD:-}" != wait ]] || sleep 30
mkdir -p build/app/outputs/bundle/release; touch build/app/outputs/bundle/release/app-release.aab
"""
FINANCE_KEY = {"FINANCE_ANDROID_PLAY_UPLOAD_KEYSTORE_BASE64": base64.b64encode(b"test-keystore").decode(),
               "FINANCE_ANDROID_PLAY_UPLOAD_KEYSTORE_PASSWORD": "store-pw", "FINANCE_ANDROID_PLAY_UPLOAD_KEY_ALIAS": "the-alias",
               "FINANCE_ANDROID_PLAY_UPLOAD_KEY_PASSWORD": "key-pw",
               "FINANCE_ANDROID_PLAY_UPLOAD_REPOSITORIES": "StreamScapeTV/other,StreamScapeTV/example-app"}


class FinanceUploadKeyOnAMachineTests(unittest.TestCase):
    def box(self, origin: str = "https://github.com/StreamScapeTV/example-app.git") -> Sandbox:
        box = Sandbox()
        subprocess.run(["git", "-C", str(box.project), "remote", "set-url", "origin", origin], check=True)
        (box.bin / "flutter").write_text(KEY_STUB)
        (box.root / "tmp").mkdir()
        return box

    def release(self, box: Sandbox, **env: str) -> tuple[subprocess.CompletedProcess, dict]:
        result, _ = box.run("release", "android", GITHUB_ACTIONS="", TMPDIR=str(box.root / "tmp"), **env)
        seen = Path(f"{box.log}.key")
        return result, dict(line.split("=", 1) for line in seen.read_text().splitlines()) if seen.exists() else {}

    def test_a_listed_repository_signs_with_the_key_of_its_environment_and_leaves_nothing(self):
        for origin in ("https://github.com/StreamScapeTV/example-app.git", "git@github.com:streamscapetv/example-app"):
            with self.subTest(origin=origin):
                box = self.box(origin)
                result, seen = self.release(box, **FINANCE_KEY)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(seen["rest"], "store-pw,the-alias,key-pw")
                self.assertEqual((seen["mode"], seen["content"]), ("-rw-------", "test-keystore"))
                path = Path(seen["path"])
                self.assertFalse(path.parent.exists())
                self.assertFalse(path.is_relative_to(box.project) or path.is_relative_to(box.out))
                for value in [v for k, v in FINANCE_KEY.items() if not k.endswith("REPOSITORIES")]:
                    self.assertNotIn(value, result.stdout + result.stderr)

    def test_the_key_is_set_for_the_build_only(self):
        box = self.box()
        (box.scripts / "publish/play.sh").write_text('#!/usr/bin/env bash\necho "after=${CI_ANDROID_PLAY_UPLOAD_KEYSTORE_PATH:-none}"\n')
        result, _ = self.release(box, **FINANCE_KEY)
        self.assertIn("after=none", result.stdout)

    def test_a_failed_build_removes_the_key(self):
        box = self.box()
        result, seen = self.release(box, STUB_BUILD="fail", **FINANCE_KEY)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(seen["content"], "test-keystore")
        self.assertEqual(list((box.root / "tmp").iterdir()), [])

    def test_a_stopped_job_removes_the_key(self):
        box = self.box()
        environment = {k: v for k, v in os.environ.items() if not k.startswith("CI_")}
        environment.update(FINANCE_KEY, PATH=f"{box.bin}:{os.environ['PATH']}", STUB_LOG=str(box.log), STUB_BUILD="wait",
                           TMPDIR=str(box.root / "tmp"), CI_OUT=str(box.out), CI_VERSION="1.4.0", CI_BUILD_NUMBER="42")
        process = subprocess.Popen(["bash", str(box.scripts / "flutter/release.sh")], cwd=box.project, env=environment,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            for _ in range(300):
                if Path(f"{box.log}.key").exists() and "content=" in Path(f"{box.log}.key").read_text():
                    break
                time.sleep(0.1)
            os.killpg(process.pid, signal.SIGTERM)  # agent-client ends the job's process group
            process.wait(timeout=20)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
        for _ in range(100):
            if not list((box.root / "tmp").iterdir()):
                break
            time.sleep(0.1)
        self.assertEqual(list((box.root / "tmp").iterdir()), [])

    def test_a_missing_name_fails_before_the_build(self):
        for missing in [n for n in FINANCE_KEY if not n.endswith("REPOSITORIES")]:
            with self.subTest(missing=missing):
                result, seen = self.release(self.box(), **{**FINANCE_KEY, missing: ""})
                self.assertEqual(result.returncode, 2)
                self.assertIn(missing, result.stderr)
                self.assertEqual(seen, {})

    def test_every_other_case_is_left_to_the_machines_own_key(self):
        unlisted = {k: v for k, v in FINANCE_KEY.items() if not k.endswith("REPOSITORIES")}
        cases = {"no FINANCE_ names": (self.box(), {}),
                 "no list": (self.box(), unlisted),
                 "another repository": (self.box("https://github.com/StreamScapeTV/example-web.git"), FINANCE_KEY),
                 "a longer name": (self.box("https://github.com/StreamScapeTV/example-app-web.git"), FINANCE_KEY),
                 "another owner": (self.box("https://github.com/someone/example-app.git"), FINANCE_KEY)}
        for case, (box, env) in cases.items():
            with self.subTest(case=case):
                result, seen = self.release(box, **env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(seen, {"path": "", "rest": ",,"})
                self.assertEqual(list((box.root / "tmp").iterdir()), [])

    def test_a_mapped_key_signs_in_any_repository_and_wins_over_the_list(self):
        names = [f"ANDROID_PLAY_UPLOAD_{n}" for n in ("KEYSTORE_BASE64", "KEYSTORE_PASSWORD", "KEY_ALIAS", "KEY_PASSWORD")]
        values = [base64.b64encode(b"mapped-keystore").decode(), "mapped-store", "mapped-alias", "mapped-pw"]
        standard = {**dict(zip(names, values)), "CI_YAML_MAPPED": " ".join(names)}
        for origin in ("example-app", "example-web"):
            with self.subTest(origin=origin):
                box = self.box(f"https://github.com/StreamScapeTV/{origin}.git")
                result, seen = self.release(box, **FINANCE_KEY, **standard)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((seen["rest"], seen["content"]), ("mapped-store,mapped-alias,mapped-pw", "mapped-keystore"))
        result, _ = self.release(self.box(), **{**standard, "ANDROID_PLAY_UPLOAD_KEY_ALIAS": ""})
        self.assertEqual(result.returncode, 2)
        self.assertIn("Android upload signing secret is unavailable: ANDROID_PLAY_UPLOAD_KEY_ALIAS", result.stderr)

    def test_a_key_already_set_is_kept(self):
        result, seen = self.release(self.box(), CI_ANDROID_PLAY_UPLOAD_KEYSTORE_PATH="/elsewhere/key.jks", **FINANCE_KEY)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(seen["path"], "/elsewhere/key.jks")
        self.assertEqual(seen["rest"], ",,")


@unittest.skipUnless(shutil.which("jq"), "jq is not installed")
class RevenueCatKeysFromCiYamlTests(unittest.TestCase):
    """A RevenueCat key is built into the app (--dart-define) only when the project's ci.yaml maps it (NS-45.3)."""

    MAPPING = "secrets:\n  REVENUECAT_IOS_KEY: XYZ\n  REVENUECAT_ANDROID_KEY: OTHER_NAME\n"
    KEYS = {"REVENUECAT_IOS_KEY": "ios-public-key", "REVENUECAT_ANDROID_KEY": "android-public-key"}

    def release(self, target: str, mapping: str | None = MAPPING, **env: str):
        box = Sandbox()
        if mapping is not None:
            (box.project / "ci.yaml").write_text(mapping)
            git = ["git", "-C", str(box.project), "-c", "user.name=t", "-c", "user.email=t@example.org"]
            subprocess.run([*git, "add", "ci.yaml"], check=True)
            subprocess.run([*git, "commit", "-q", "-m", "ci.yaml"], check=True)
        result, log = box.run("release", target, **{**self.KEYS, **env})
        return result, [line for line in log if line.startswith("flutter build")]

    def test_each_target_gets_its_own_mapped_key_and_the_others_none(self):
        expected = {"android": "REVENUECAT_ANDROID_KEY=android-public-key", "ios": "REVENUECAT_IOS_KEY=ios-public-key",
                    "macos": "REVENUECAT_IOS_KEY=ios-public-key", "web": None, "windows": None, "linux": None}
        for target, define in expected.items():
            with self.subTest(target=target):
                # a machine's release (an apple one on GitHub needs the signing keychain), its client having applied ci.yaml
                result, builds = self.release(target, PACKAGE_REGISTRY="https://registry.example.org/api/packages/o",
                                              GITHUB_ACTIONS="", CI_YAML_MAPPED=" ".join(self.KEYS))
                self.assertEqual(result.returncode, 0, result.stderr)
                defines = [word for line in builds for word in line.split() if word.startswith("--dart-define")]
                self.assertEqual(defines, [f"--dart-define={define}"] if define else [])
                self.assertNotIn("public-key", result.stdout + result.stderr)

    def test_without_a_mapping_the_command_is_todays(self):
        for mapping in (None, "secrets:\n  APPLE_TEAM_ID: XYZ\n"):
            with self.subTest(mapping=mapping):
                result, builds = self.release("android", mapping)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(builds, ["flutter build appbundle --release --build-name 1.4.0 --build-number 42"])

    def test_a_missing_mapped_key_stops_before_the_build_of_its_target_only(self):
        result, builds = self.release("android", REVENUECAT_ANDROID_KEY="")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ci.yaml: REVENUECAT_ANDROID_KEY is mapped to OTHER_NAME, which is missing or empty", result.stderr)
        self.assertEqual(builds, [])
        self.assertEqual(self.release("android", REVENUECAT_IOS_KEY="")[0].returncode, 0)

    def test_a_machine_that_did_not_apply_the_mapping_builds_no_key_in(self):
        result, builds = self.release("android", GITHUB_ACTIONS="", CI_YAML_MAPPED="")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("did not apply the mapping", result.stderr)
        self.assertEqual(builds, [])
        applied, _ = self.release("android", GITHUB_ACTIONS="", CI_YAML_MAPPED="REVENUECAT_ANDROID_KEY")
        self.assertEqual(applied.returncode, 0, applied.stderr)


class PublishRefusalTests(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox(stub_publish=False)
        (self.box.bin / "curl").write_text(CURL)
        (self.box.bin / "curl").chmod(0o755)
        (self.box.bin / "npx").write_text(STUB)
        (self.box.bin / "npx").chmod(0o755)
        self.dist = self.box.out / "dist"
        self.dist.mkdir(parents=True)

    def publish(self, script: str, *args: str, answers: dict, **env: str):
        self.box.log.write_text("")
        environment = dict(os.environ, PATH=f"{self.box.bin}:{os.environ['PATH']}", STUB_LOG=str(self.box.log),
                           CI_OUT=str(self.box.out), CI_VERSION="1.4.0", ANSWERS=json.dumps(answers), **env)
        result = subprocess.run(["bash", str(self.box.scripts / "publish" / script), *args], cwd=self.box.project,
                                env=environment, capture_output=True, text=True, timeout=60)
        return result, self.box.log.read_text().splitlines()

    REGISTRY = {"PACKAGE_REGISTRY": "https://registry.example.org/api/packages/owner", "REGISTRY_USERNAME": "u",
                "REGISTRY_WRITE_TOKEN": "secret-token"}

    def test_the_registry_takes_a_new_msix_and_refuses_a_version_it_has(self):
        msix = self.dist / "example-app_1.4.0_x64.msix"
        msix.write_text("msix")
        url = "https://registry.example.org/api/packages/owner/generic/example-app/1.4.0/example-app_1.4.0_x64.msix"
        result, log = self.publish("registry.sh", "generic", str(msix), answers={"PUT generic": [201, ""]}, **self.REGISTRY)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(log, [f"GET {url}", f"PUT {url}"])
        result, log = self.publish("registry.sh", "generic", str(msix), answers={"GET generic": [200, ""]}, **self.REGISTRY)
        self.assertEqual(result.returncode, 1)
        self.assertIn("refused, never overwritten", result.stderr)
        self.assertEqual(log, [f"GET {url}"], "an existing version is never uploaded again")
        result, _ = self.publish("registry.sh", "generic", str(msix), answers={"PUT generic": [409, "exists"]}, **self.REGISTRY)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("secret-token", result.stdout + result.stderr)

    def test_the_registry_takes_an_amd64_deb_into_its_debian_repository(self):
        deb = self.dist / "example-app_1.4.0_amd64.deb"
        deb.write_text("deb")
        pool = "https://registry.example.org/api/packages/owner/debian/pool/stable/main"
        result, log = self.publish("registry.sh", "debian", str(deb), answers={"PUT upload": [201, ""]}, **self.REGISTRY)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(log, [f"GET {pool}/example-app_1.4.0_amd64.deb", f"PUT {pool}/upload"])
        result, log = self.publish("registry.sh", "debian", str(deb), "--check", answers={"GET example-app_1.4.0": [200, ""]},
                                   **self.REGISTRY)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(log), 1)
        arm = self.dist / "example-app_1.4.0_arm64.deb"
        result, _ = self.publish("registry.sh", "debian", str(arm), answers={}, **self.REGISTRY)
        self.assertEqual(result.returncode, 2, "no ARM package")

    def test_the_registry_address_comes_from_the_option_and_is_required(self):
        msix = self.dist / "example-app_1.4.0_x64.msix"
        env = dict(self.REGISTRY, PACKAGE_REGISTRY="",
                   CI_OPTIONS_JSON=json.dumps({"package_registry": "https://other.example.org/api/packages/o"}))
        result, log = self.publish("registry.sh", "generic", str(msix), "--check", answers={}, **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(log[0].startswith("GET https://other.example.org/api/packages/o/generic/"))
        result, _ = self.publish("registry.sh", "generic", str(msix), "--check", answers={},
                                 **dict(self.REGISTRY, PACKAGE_REGISTRY=""))
        self.assertEqual(result.returncode, 2)

    SITE = {"https://app.example.org/": [200, ""]}
    CLOUDFLARE = {"CLOUDFLARE_PROJECT": "site", "CLOUDFLARE_DOMAIN": "app.example.org", "CLOUDFLARE_API_TOKEN": "t",
                  "CLOUDFLARE_ACCOUNT_ID": "acc"}

    def test_web_deploys_to_pages_once_per_version(self):
        (self.box.project / "build/web").mkdir(parents=True)
        pages = {**self.SITE, "pages/projects/site": [200, {"result": {"production_branch": "main"}}],
                 "deployments": [200, {"result": [{"deployment_trigger": {"metadata": {"commit_message": "release 1.3.0"}}}]}]}
        result, log = self.publish("cloudflare.sh", answers=pages, **self.CLOUDFLARE)
        self.assertEqual(result.returncode, 0, result.stderr)
        deploy = [line for line in log if line.startswith("npx")]
        self.assertEqual(len(deploy), 1)
        self.assertIn("wrangler@4 pages deploy build/web --project-name site --branch main", deploy[0])
        self.assertIn("--commit-message release 1.4.0", deploy[0])
        pages["deployments"] = [200, {"result": [{"deployment_trigger": {"metadata": {"commit_message": "release 1.4.0"}}}]}]
        result, log = self.publish("cloudflare.sh", answers=pages, **self.CLOUDFLARE)
        self.assertEqual(result.returncode, 1)
        self.assertFalse([line for line in log if line.startswith("npx")], "a deployed version is refused")

    def test_web_deploys_a_workers_project_with_static_assets_and_a_version_tag(self):
        (self.box.project / "build/web").mkdir(parents=True)
        workers = {**self.SITE, "versions": [200, {"result": {"items": [{"annotations": {"workers/tag": "1.3.0"}}]}}]}
        result, log = self.publish("cloudflare.sh", answers=workers, **self.CLOUDFLARE)
        self.assertEqual(result.returncode, 0, result.stderr)
        deploy = [line for line in log if line.startswith("npx")]
        self.assertEqual(len(deploy), 1)
        self.assertIn("wrangler@4 deploy --name site --assets build/web", deploy[0])
        self.assertIn("--tag 1.4.0", deploy[0])
        workers["versions"] = [200, {"result": {"items": [{"annotations": {"workers/tag": "1.4.0"}}]}}]
        result, log = self.publish("cloudflare.sh", "--check", answers=workers, **self.CLOUDFLARE)
        self.assertEqual(result.returncode, 1)

    def test_web_needs_the_cloudflare_project_and_domain(self):
        result, log = self.publish("cloudflare.sh", answers={}, **dict(self.CLOUDFLARE, CLOUDFLARE_DOMAIN=""))
        self.assertEqual(result.returncode, 2)
        self.assertIn("cloudflare_project and cloudflare_domain", result.stderr)
        self.assertEqual(log, [])


class PerTargetRefusalTests(unittest.TestCase):
    def run_check(self, existing: set, allow_tag: str, target: str):
        fake = Path(tempfile.mkdtemp())
        (fake / "curl").write_text('#!/bin/sh\nfor a; do last="$a"; done\n'
                                   'case " $EXISTING " in *" ${last##*/repos/o/r/} "*) printf 200;; *) printf 404;; esac\n')
        (fake / "curl").chmod(0o755)
        env = dict(os.environ, PATH=f"{fake}:{os.environ['PATH']}", GH_TOKEN="t", REPOSITORY="o/r", VERSION="1.4.0",
                   ALLOW_TAG=allow_tag, PRODUCT_TARGET=target, EXISTING=" ".join(existing))
        return subprocess.run(["bash", str(ROOT / "scripts/ci/publish/check-unpublished.sh")], env=env,
                              capture_output=True, text=True)

    def test_a_target_is_refused_per_target_not_per_version(self):
        published = {"git/ref/tags/v1.4.0", "releases/tags/v1.4.0"}
        # another target of 1.4.0 published (a GitHub release exists): this target still releases from the version's tag
        self.assertEqual(self.run_check(published, "v1.4.0", "windows").returncode, 0)
        # without a target the version is refused as before
        self.assertEqual(self.run_check(published, "v1.4.0", "").returncode, 1)
        # a tag of the version other than the one the release builds from still refuses a target
        self.assertEqual(self.run_check({"git/ref/tags/1.4.0"}, "v1.4.0", "android").returncode, 1)


class FlutterTargetWorkflowTests(unittest.TestCase):
    def test_each_target_runs_on_its_runner_label_with_no_matrix(self):
        for name, job in (("ci-kind-stage.yml", "stage"), ("ci-pipeline.yml", "pipeline")):
            document = load(WORKFLOWS / name)
            for job_name, body in document["jobs"].items():
                self.assertNotIn("strategy", body, f"{name} {job_name}: no matrix, one dispatch per target")
            self.assertEqual(document["jobs"][job]["runs-on"], "${{ fromJSON(inputs.options).runner_label }}")
        ci = load(WORKFLOWS / "flutter-ui-test.yml")["jobs"]["ci"]
        self.assertEqual(ci["with"]["options"], "${{ inputs.options }}", "product_target and runner_label pass through")
        # The label of each target's options is the runner the job asks for, windows-latest included.
        for target, label in RUNNER.items():
            options = json.dumps({"product_target": target, "runner_label": label})
            self.assertEqual(json.loads(options)["runner_label"], label)

    def test_every_shell_step_of_the_flutter_jobs_is_bash_so_windows_runs_them_in_git_bash(self):
        sources = [load(WORKFLOWS / "ci-kind-stage.yml")["jobs"]["stage"]["steps"],
                   load(WORKFLOWS / "ci-pipeline.yml")["jobs"]["pipeline"]["steps"]]
        sources += [load(path)["runs"]["steps"] for path in sorted((ROOT / "actions").glob("*/action.yml"))
                    if load(path)["runs"].get("using") == "composite"]
        for steps in sources:
            for step in steps:
                if "run" in step:
                    self.assertEqual(step.get("shell"), "bash", step.get("name"))
        names = [s.get("name") for s in load(WORKFLOWS / "ci-kind-stage.yml")["jobs"]["stage"]["steps"]]
        self.assertIn("Provide python3 on Windows", names)

    def test_a_flutter_release_is_one_job_that_gets_only_its_targets_secrets(self):
        job = load(WORKFLOWS / "ci-pipeline.yml")["jobs"]["pipeline"]
        steps = job["steps"]
        names = [s.get("name") for s in steps]
        publish = steps[names.index("Release: publish the built file (no rebuild)")]
        self.assertIn("inputs.kind == 'xcode' || inputs.kind == 'gradle'", publish["if"])  # flutter's release.sh publishes itself
        env = steps[names.index("Release: build the signed release file once")]["env"]
        owners = {"GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64": {"android"},
                  "APP_STORE_CONNECT_KEY_ID": {"ios", "macos"}, "APP_STORE_CONNECT_ISSUER_ID": {"ios", "macos"},
                  "APP_STORE_CONNECT_API_KEY_P8_BASE64": {"ios", "macos"}, "APPLE_TEAM_ID": {"ios", "macos"},
                  "PACKAGE_REGISTRY": {"windows", "linux"}, "REGISTRY_USERNAME": {"windows", "linux"},
                  "REGISTRY_WRITE_TOKEN": {"windows", "linux"},
                  "CLOUDFLARE_API_TOKEN": {"web"}, "CLOUDFLARE_ACCOUNT_ID": {"web"}}
        for name, targets in owners.items():
            with self.subTest(secret=name):
                gate = env[name].split("&&")[0]
                self.assertEqual({t for t in TARGETS if f"'{t}'" in gate}, targets)
        self.assertIn("'FORGEJO_REGISTRY_TOKEN'", env["REGISTRY_WRITE_TOKEN"])
        self.assertIn("vars.PACKAGE_REGISTRY", env["PACKAGE_REGISTRY"])
        identity = steps[names.index("Release: prepare the ephemeral Apple Distribution signing identity")]["env"]
        for name in ("APPLE_DEVELOPMENT_P12_BASE64", "APPLE_DEVELOPMENT_P12_PASSWORD"):
            self.assertEqual(identity[f"CI_{name}"], "${{ %s }}" % looked_up(name))
        for name in ("APPLE_INSTALLER_P12_BASE64", "APPLE_INSTALLER_P12_PASSWORD"):
            self.assertEqual(identity[f"CI_{name}"], "${{ env.FLUTTER_TARGET == 'macos' && %s || '' }}" % looked_up(name))
        check = steps[names.index("Release: refuse an already published version")]["env"]
        self.assertEqual(check["PRODUCT_TARGET"], "${{ env.FLUTTER_TARGET }}")
        self.assertIn("inputs.kind == 'flutter'", job["env"]["FLUTTER_TARGET"])

    def test_the_android_upload_key_follows_the_repository(self):
        listed = {"FINANCE_ANDROID_PLAY_UPLOAD_REPOSITORIES": "owner/finance",
                  "DIRECTUS_ANDROID_PLAY_UPLOAD_REPOSITORIES": "owner/front,owner/directus"}
        cases = {"owner/finance": "FINANCE_", "owner/directus": "DIRECTUS_", "owner/other": "",
                 "owner/finance-other": ""}  # a name that only starts like a listed one

        def evaluate(expression, repository, variables, mapped=()):
            code = expression.strip().removeprefix("${{").removesuffix("}}").strip()
            code = re.sub(r"fromJSON\(steps\.ci_yaml\.outputs\.secrets \|\| '\{\}'\)\.(\w+)", r"mapped['\1']", code)
            code = code.replace("&&", " and ").replace("||", " or ")
            code = re.sub(r"(vars|inputs|secrets)\.(\w+)", r"\1['\2']", code)
            return eval(code, {"contains": lambda text, part: part in text,
                               "format": lambda pattern, value: pattern.format(value),
                               "vars": collections.defaultdict(str, variables),
                               "mapped": collections.defaultdict(str, mapped),
                               "inputs": {"repository": repository},
                               # every secret answers with its own name, so the result says which one was chosen
                               "secrets": collections.defaultdict(str, {n: n for n in declared})})

        for workflow, step in (("ci-pipeline.yml", "Release: prepare the Android upload keystore"),):
            document = load(WORKFLOWS / workflow)
            steps = document["jobs"]["pipeline"]["steps"]
            env = next(s for s in steps if s.get("name") == step)["env"]
            triggers = document.get("on", document.get(True))
            declared = set(triggers["workflow_call"]["secrets"])
            for repository, prefix in cases.items():
                with self.subTest(workflow=workflow, repository=repository):
                    for name in ("KEYSTORE_BASE64", "KEYSTORE_PASSWORD", "KEY_ALIAS", "KEY_PASSWORD"):
                        self.assertEqual(evaluate(env[f"ANDROID_PLAY_UPLOAD_{name}"], repository, listed),
                                         f"{prefix}ANDROID_PLAY_UPLOAD_{name}")
                    self.assertEqual(evaluate(env["ANDROID_GOOGLE_SERVICES_JSON_BASE64"], repository, listed),
                                     "DIRECTUS_ANDROID_GOOGLE_SERVICES_JSON_BASE64" if prefix == "DIRECTUS_" else "")
            # a name ci.yaml maps wins over both lists, and a mapped secret that is missing gets nothing
            declared.add("XYZ")
            for repository in cases:
                key = "ANDROID_PLAY_UPLOAD_KEY_ALIAS"
                self.assertEqual(evaluate(env[key], repository, listed, {key: "XYZ"}), "XYZ")
                self.assertEqual(evaluate(env[key], repository, listed, {key: "NOT_THERE"}), "")
            # a listed repository whose secret is missing gets nothing (the step then fails), never another key
            declared = {n for n in declared if not n.startswith("FINANCE_")}
            for name in ("KEYSTORE_BASE64", "KEYSTORE_PASSWORD", "KEY_ALIAS", "KEY_PASSWORD"):
                with self.subTest(workflow=workflow, missing=name):
                    self.assertEqual(evaluate(env[f"ANDROID_PLAY_UPLOAD_{name}"], "owner/finance", listed), "")

    def test_no_token_or_private_host_in_the_new_scripts(self):
        for path in [*(ROOT / "scripts/ci/flutter").glob("*.sh"), *(ROOT / "scripts/ci/publish").glob("*.sh")]:
            text = path.read_text()
            self.assertNotIn("faruqi", text, path)
            self.assertNotRegex(text, r"(?i)(ghp_|gho_|glpat-|-----BEGIN)", path)


if __name__ == "__main__":
    unittest.main()
