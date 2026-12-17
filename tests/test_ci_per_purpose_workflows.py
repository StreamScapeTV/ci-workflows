from __future__ import annotations

import base64
import datetime
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci"))


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts/ci" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


validate = load("ci_validate_inputs")
cache = load("ci_cache")
scrub = load("ci_scrub_log")
auth = load("ci_registry_auth")
stage = load("ci_stage")
run_stage = load("ci_run_stage")
CONTRACT = json.loads((ROOT / "contracts/repository-ci-v1.json").read_text())
ECOSYSTEMS = ("gradle", "xcode", "python", "node")
# ci-gradle and ci-xcode hand every request to the restored pre-20 Nov workflows (central-ci-dispatch.yml, AS#1225);
# their stage workflows stay until each operation is proven there, then go (issue plan step 5).
HANDED_OFF = ("gradle", "xcode")
ONE_JOB = ("python", "node")  # every ecosystem runs all its stages in one job (ci_run_gradle_job.py, ci_run_job.py, ci_run_xcode_job.py)
CACHED = ("gradle", "xcode")  # python has no cache by owner decision
NATIVE_RELEASE = ("gradle", "xcode")  # their release stage runs the repository's .ci/release.sh (AS ci-workflows#1220)
SHA_PIN = re.compile(r"^[^@\s]+@[0-9a-f]{40}( #.*)?$")


def git_repo(files: dict, executable=()) -> Path:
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


class RequestValidationTests(unittest.TestCase):
    def check(self, ecosystem="gradle", **overrides):
        arguments = dict(contract=CONTRACT, ecosystem=ecosystem, request_id="req-0123456789",
                         repository="StreamScapeTV/example-app", ref="develop", is_tag="false",
                         operation="build", options_raw="{}")
        arguments.update(overrides)
        return validate.validate(**arguments)

    def test_the_top_operation_expands_to_every_operation_below_it(self):
        self.assertEqual(self.check(operation="build")["stages"], ["lint", "build"])
        self.assertEqual(self.check(operation="test")["stages"], ["lint", "build", "test"])
        self.assertEqual(self.check(operation="lint")["stages"], ["lint"])

    def test_requests_outside_the_reviewed_bound_fail_closed(self):
        bad = [
            dict(repository="evil/repo"), dict(repository="StreamScapeTV/" + "x y"), dict(request_id="x"),
            dict(ref=""), dict(ref="a\nb"), dict(is_tag="maybe"), dict(operation="release"), dict(operation="check"),
            dict(options_raw='{"command":"rm -rf /"}'), dict(options_raw='["x"]'),
            dict(options_raw='{"test_selectors":["--evil"]}', operation="test"),
            dict(options_raw='{"build_configuration":"debug","build_configuration":"release"}'),
            dict(options_raw='{"test_selectors":["a.B"]}', operation="lint"),
            dict(options_raw="x" * 5000),
        ]
        for overrides in bad:
            with self.subTest(overrides=overrides), self.assertRaises(SystemExit):
                self.check(**overrides)

    def test_options_project_onto_the_fields_each_stage_accepts(self):
        result = self.check("xcode", operation="test", options_raw=json.dumps(
            {"scheme": "App", "product_target": "macos", "build_configuration": "debug", "test_selectors": ["A.B"]}))
        build = validate.stage_inputs(CONTRACT, "build", result["options"])
        self.assertEqual(build, {"schemaVersion": 1, "inputs": {"product_target": "macos", "build_configuration": "debug"}})
        self.assertNotIn("scheme", json.dumps(validate.stage_inputs(CONTRACT, "test", result["options"])))
        with self.assertRaises(SystemExit):
            self.check("gradle", options_raw='{"scheme":"App"}')


class StageResolutionTests(unittest.TestCase):
    def test_gradle_convention_and_transition_script(self):
        plain = git_repo({"gradlew": "#!/bin/sh\n", "gradle/wrapper/gradle-wrapper.properties": "x"}, executable=("gradlew",))
        self.assertEqual(stage.resolve("gradle", "build", plain, {})["argv"], ["./gradlew", "--no-daemon", "assemble"])
        self.assertEqual(stage.resolve("gradle", "test", plain, {})["argv"][-1], "test")
        self.assertEqual(stage.resolve("gradle", "lint", plain, {})["argv"][-3:], ["check", "-x", "test"])
        scripted = git_repo({"gradlew": "x", ".ci/build.sh": "#!/bin/sh\n"}, executable=(".ci/build.sh",))
        self.assertEqual(stage.resolve("gradle", "build", scripted, {}), {"mode": "script", "argv": ["./.ci/build.sh"]})
        with self.assertRaises(SystemExit):  # non executable gradlew and no script
            stage.resolve("gradle", "build", git_repo({"gradlew": "x"}), {})
        with self.assertRaises(SystemExit):  # a tracked but non executable script is refused, not skipped
            stage.resolve("gradle", "build", git_repo({".ci/build.sh": "x"}), {})

    def test_node_conventions(self):
        pkg = '{"scripts": {"typecheck": "tsc", "test": "node --test", "build": "next build"}}'
        app = git_repo({"package.json": pkg, "package-lock.json": "{}"})
        self.assertEqual(stage.resolve("node", "lint", app, {})["argv"][-1], "npm ci --no-audit --no-fund && npm run typecheck")
        self.assertEqual(stage.resolve("node", "test", app, {})["argv"][-1], "npm ci --no-audit --no-fund && npm test")
        self.assertEqual(stage.resolve("node", "build", app, {})["argv"][-1], "npm ci --no-audit --no-fund && npm run build")
        linted = git_repo({"package.json": '{"scripts": {"lint": "eslint ."}}', "package-lock.json": "{}"})
        self.assertIn("npm run lint", stage.resolve("node", "lint", linted, {})["argv"][-1])
        bare = git_repo({"package.json": '{"scripts": {}}', "package-lock.json": "{}"})
        for name in ("lint", "test", "build"):
            self.assertEqual(stage.resolve("node", name, bare, {})["mode"], "skip")
        with self.assertRaises(SystemExit):  # no lockfile
            stage.resolve("node", "test", git_repo({"package.json": pkg}), {})
        with self.assertRaises(SystemExit):
            stage.resolve("node", "test", git_repo({"package.json": "{", "package-lock.json": "{}"}), {})
        scripted = git_repo({"package.json": pkg, "package-lock.json": "{}", ".ci/test.sh": "#!/bin/sh\n"}, executable=(".ci/test.sh",))
        self.assertEqual(stage.resolve("node", "test", scripted, {})["mode"], "script")

    def release(self, ecosystem, ref="1.2.3", is_tag="true", options_raw="{}"):
        return validate.validate(contract=CONTRACT, ecosystem=ecosystem, request_id="req-0123456789",
                                 repository="StreamScapeTV/example-app", ref=ref, is_tag=is_tag,
                                 operation="release", options_raw=options_raw)

    def test_release_is_an_operation_of_every_ecosystem(self):
        for ecosystem in ("node", "python"):
            ok = self.release(ecosystem)
            self.assertEqual(ok["stages"], ["lint", "build", "test", "release"])
            self.assertNotIn("release_options", ok)
        for ecosystem, identity in (("xcode", "1.2.3_45"), ("gradle", "45")):
            ok = self.release(ecosystem, ref="1.2.3_45", options_raw='{"release_kind":"prepare"}')
            self.assertEqual(ok["stages"], ["lint", "build", "test", "release"])
            self.assertEqual(ok["release_options"], {"release_kind": "prepare", "build_identity": identity})

    def test_a_native_release_takes_its_identity_from_the_tag_only(self):
        # Apple: the whole <marketing-version>_<build> tag (its .ci/release.sh splits it)
        self.assertEqual(self.release("xcode", ref="1.0.0_281", options_raw='{"release_kind":"publish"}')["release_options"],
                         {"release_kind": "publish", "build_identity": "1.0.0_281"})
        # Android: the build number (versionCode) of the same tag form; any other tag (a VERSION) as it is
        self.assertEqual(self.release("gradle", ref="1.0.0_281", options_raw='{"release_kind":"prepare"}')["release_options"],
                         {"release_kind": "prepare", "build_identity": "281"})
        self.assertEqual(self.release("gradle", ref="1.0.0_281", options_raw='{"release_kind":"prepare"}')["release_version"], "1.0.0")
        self.assertNotIn("release_version", self.release("xcode", ref="1.0.0_281", options_raw='{"release_kind":"publish"}'))
        # the release stage projection is exactly what .ci/release.sh reads as CI_INPUTS_JSON
        options = self.release("xcode", ref="2.2.7", options_raw='{"release_kind":"prepare"}')["release_options"]
        self.assertEqual(validate.stage_inputs(CONTRACT, "release", options),
                         {"schemaVersion": 1, "inputs": {"release_kind": "prepare", "build_identity": "2.2.7"}})
        self.assertEqual(validate.stage_inputs(CONTRACT, "build", options), {"schemaVersion": 1, "inputs": {}})
        bad = [
            dict(options_raw="{}"),  # release_kind comes from the CI profile and is required
            dict(is_tag="false", ref="develop", options_raw='{"release_kind":"prepare"}'),  # never from a branch
            dict(options_raw='{"release_kind":"prepare","build_identity":"9"}'),  # never chosen by the caller
            dict(options_raw='{"release_kind":"ship"}'),
            dict(ref="-1.0", options_raw='{"release_kind":"prepare"}'),  # outside the build_identity grammar
        ]
        for ecosystem in NATIVE_RELEASE:
            for overrides in bad:
                with self.subTest(ecosystem=ecosystem, overrides=overrides), self.assertRaises(SystemExit):
                    self.release(ecosystem, **overrides)

    def test_release_options_split_lower_stage_inputs_from_the_release_inputs(self):
        # Run 45896599760 (iptv-apple 1.0.0_281): test/build need product_target, .ci/release.sh accepts exactly
        # release_kind and build_identity. The lower stages get the request options per stage; the release only two.
        cases = (
            ("xcode", "1.0.0_281", {"release_kind": "publish", "product_target": "ios", "build_configuration": "release",
                                    "scheme": "App"}, "1.0.0_281"),
            ("gradle", "1.0.0_281", {"release_kind": "prepare", "product_target": "app", "build_configuration": "release"}, "281"),
        )
        for ecosystem, ref, options, identity in cases:
            with self.subTest(ecosystem=ecosystem):
                result = self.release(ecosystem, ref=ref, options_raw=json.dumps(options))
                self.assertEqual(result["release_options"], {"release_kind": options["release_kind"], "build_identity": identity})
                self.assertEqual(validate.stage_inputs(CONTRACT, "release", result["release_options"]),
                                 {"schemaVersion": 1, "inputs": {"release_kind": options["release_kind"], "build_identity": identity}})
                self.assertEqual(result["options"], options)
                lower = {stage: validate.stage_inputs(CONTRACT, stage, result["options"])["inputs"] for stage in ("lint", "test", "build")}
                self.assertEqual(lower["lint"], {"product_target": options["product_target"]})
                self.assertEqual(lower["test"], {"product_target": options["product_target"], "build_configuration": "release"})
                self.assertEqual(lower["build"], {"product_target": options["product_target"], "build_configuration": "release"})
                for inputs in lower.values():
                    self.assertNotIn("release_kind", inputs)
                    self.assertNotIn("build_identity", inputs)
        # a profile without lower-stage options (streamscape-media: test/build default to all, release to distribution)
        media = self.release("xcode", ref="2.2.7", options_raw='{"release_kind":"prepare"}')
        self.assertEqual(media["release_options"], {"release_kind": "prepare", "build_identity": "2.2.7"})
        self.assertEqual(validate.stage_inputs(CONTRACT, "build", media["options"]), {"schemaVersion": 1, "inputs": {}})

    def test_a_gradle_release_tag_that_is_not_version_underscore_build_is_refused_in_the_plan(self):
        for ref in ("1.2.3", "v1.2.3_45", "1.2.3_0", "1_45", "1.2.3_45-rc"):
            with self.subTest(ref=ref), self.assertRaises(SystemExit) as raised:
                self.release("gradle", ref=ref, options_raw='{"release_kind":"prepare"}')
            self.assertIn("<marketing-version>_<build>", str(raised.exception))
        # Xcode keeps the tag as it is (a library VERSION tag stays valid there)
        self.assertEqual(self.release("xcode", ref="2.2.7", options_raw='{"release_kind":"prepare"}')["release_options"]["build_identity"], "2.2.7")

    def test_the_native_release_stage_runs_only_the_repository_release_script(self):
        scripted = git_repo({"gradlew": "x", ".ci/release.sh": "#!/bin/sh\n"}, executable=(".ci/release.sh",))
        for ecosystem in NATIVE_RELEASE:
            self.assertEqual(stage.resolve(ecosystem, "release", scripted, {}), {"mode": "script", "argv": ["./.ci/release.sh"]})
            with self.assertRaises(SystemExit):  # no convention for a release
                stage.resolve(ecosystem, "release", git_repo({"gradlew": "x", "Package.swift": "x"}), {})
            with self.assertRaises(SystemExit):  # tracked but not executable
                stage.resolve(ecosystem, "release", git_repo({".ci/release.sh": "x"}), {})

    def test_python_conventions(self):
        lib = git_repo({"pyproject.toml": "[tool.ruff]\n[project.optional-dependencies]\ndev=['pytest']\n", "tests/test_a.py": "x"})
        for name in ("lint", "build", "test"):
            self.assertEqual(stage.resolve("python", name, lib, {})["mode"], "convention")
        self.assertIn("ruff check", stage.resolve("python", "lint", lib, {})["argv"][-1])
        self.assertIn("python -m pytest -q", stage.resolve("python", "test", lib, {})["argv"][-1])
        self.assertIn("-e '.[dev]'", stage.resolve("python", "test", lib, {})["argv"][-1])
        plain = git_repo({"requirements.txt": "x\n", "tests/test_a.py": "x"})
        self.assertIn("unittest discover", stage.resolve("python", "test", plain, {})["argv"][-1])
        self.assertIn("-r requirements.txt", stage.resolve("python", "test", plain, {})["argv"][-1])
        self.assertEqual(stage.resolve("python", "lint", plain, {})["mode"], "skip")
        self.assertEqual(stage.resolve("python", "build", plain, {})["mode"], "skip")
        self.assertEqual(stage.resolve("python", "test", git_repo({"requirements.txt": "x"}), {})["mode"], "skip")
        bare = git_repo({"app.py": "x"})  # no manifest: lint and build are skipped (transition-script projects), test is refused
        for name in ("lint", "build"):
            self.assertEqual(stage.resolve("python", name, bare, {})["mode"], "skip")
        with self.assertRaises(SystemExit):
            stage.resolve("python", "test", bare, {})
        with self.assertRaises(SystemExit):
            stage.resolve("python", "test", git_repo({"README.md": "x"}), {})

    def test_xcode_conventions(self):
        package = git_repo({"Package.swift": "// swift-tools-version:5.9"})
        self.assertEqual(stage.resolve("xcode", "test", package, {})["argv"], ["swift", "test", "-c", "debug"])
        project = git_repo({"App.xcodeproj/project.pbxproj": "x"})
        argv = stage.resolve("xcode", "build", project, {"scheme": "App", "product_target": "ios", "build_configuration": "release"}, "/dd")["argv"]
        self.assertEqual(argv[:3], ["xcodebuild", "-project", "App.xcodeproj"])
        self.assertIn("Release", argv)
        self.assertIn("generic/platform=iOS Simulator", argv)
        self.assertIn("CODE_SIGNING_ALLOWED=NO", argv)
        for options in ({}, {"scheme": "App"}):
            with self.assertRaises(SystemExit):
                stage.resolve("xcode", "build", project, options)
        # stages without a convention are skipped cleanly, never red
        skipped = stage.resolve("xcode", "test", project, {"scheme": "App", "product_target": "ios"})
        self.assertEqual((skipped["mode"], skipped["argv"]), ("skip", []))
        self.assertIn("not standardised", skipped["reason"])
        self.assertEqual(stage.resolve("xcode", "lint", project, {})["mode"], "skip")
        self.assertEqual(stage.resolve("xcode", "lint", git_repo({".swiftlint.yml": "x"}), {})["mode"], "convention")
        both = git_repo({"A.xcodeproj/project.pbxproj": "x", "B.xcodeproj/project.pbxproj": "x"})
        with self.assertRaises(SystemExit):
            stage.resolve("xcode", "build", both, {"scheme": "A", "product_target": "macos"})


class CacheIdentityTests(unittest.TestCase):
    today = datetime.date(2026, 11, 20)

    def gradle_repo(self, version="9.7.1", extra=""):
        return git_repo({
            "gradle/wrapper/gradle-wrapper.properties": f"distributionUrl=https\\://services.gradle.org/distributions/gradle-{version}-bin.zip\n",
            "gradle/libs.versions.toml": "[versions]\nkotlin='2.0'\n" + extra,
            "app/build.gradle.kts": "plugins {}\n",
            "app/src/Main.kt": "fun main() {}\n",
        })

    def identity(self, root, ref="develop", is_tag="false", integration="develop"):
        return cache.identity("gradle", root, "o/r", ref, is_tag, "Linux", "X64", Path("/home/gradle"), self.today, integration)

    def test_key_is_narrow_has_prefix_fallbacks_and_ignores_application_source(self):
        root = self.gradle_repo()
        before = self.identity(root)
        (root / "app/src/Main.kt").write_text("fun main() { println() }\n")
        self.assertEqual(before["key"], self.identity(root)["key"])
        self.assertIn("g9.7.1", before["key"])
        self.assertTrue(before["key"].endswith("20261120"))
        keys = before["restore_keys"].split("\n")
        self.assertEqual(keys[0], before["exact_prefix"])
        self.assertTrue(before["key"].startswith(keys[0]) and keys[0].startswith(keys[1]))
        (root / "gradle/libs.versions.toml").write_text("[versions]\nkotlin='2.1'\n")
        changed = self.identity(root)
        self.assertNotEqual(before["key"], changed["key"])
        self.assertEqual(keys[1], changed["restore_keys"].split("\n")[1])
        self.assertEqual(self.identity(root)["paths"].split("\n"), [
            "/home/gradle/caches/modules-2", "/home/gradle/caches/build-cache-1", "/home/gradle/wrapper/dists"])

    def test_only_the_integration_branch_saves(self):
        root = self.gradle_repo()
        self.assertEqual(self.identity(root, "develop")["save_allowed"], "true")
        self.assertEqual(self.identity(root, "main", integration="main")["save_allowed"], "true")
        self.assertEqual(self.identity(root, "main", integration="develop")["save_allowed"], "false")
        self.assertEqual(self.identity(root, "issue-1-x")["save_allowed"], "false")
        self.assertEqual(self.identity(root, "develop", "true")["save_allowed"], "false")  # a tag named develop
        self.assertEqual(self.identity(root, "1.0_1", "true")["save_allowed"], "false")
        self.assertEqual(self.identity(root, "develop", integration="none")["save_allowed"], "false")  # undetermined: restore only
        with self.assertRaises(SystemExit):
            self.identity(root, integration="release")

    def test_swiftpm_identity(self):
        none = cache.identity("swiftpm", git_repo({"a.swift": "x"}), "o/r", "develop", "false", "macOS", "ARM64", Path("/Users/r"), self.today)
        self.assertEqual(none, {"enabled": "false"})
        root = git_repo({"App.xcworkspace/xcshareddata/swiftpm/Package.resolved": '{"pins":[1]}'})
        first = cache.identity("swiftpm", root, "o/r", "develop", "false", "macOS", "ARM64", Path("/Users/r"), self.today)
        (root / "App.xcworkspace/xcshareddata/swiftpm/Package.resolved").write_text('{"pins":[2]}')
        second = cache.identity("swiftpm", root, "o/r", "develop", "false", "macOS", "ARM64", Path("/Users/r"), self.today)
        self.assertNotEqual(first["key"], second["key"])
        self.assertEqual(first["paths"].split("\n"), [
            "/Users/r/Library/Caches/org.swift.swiftpm/artifacts", "/Users/r/Library/Caches/org.swift.swiftpm/repositories",
            "/Users/r/Library/Caches/streamscape-ci-compilation-cache"])

    def test_guard_rejects_symlinks_credentials_and_empty_caches(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertFalse(cache.guard([root / "missing"], [])[0])
            (root / "ok").mkdir()
            (root / "ok/file").write_bytes(b"dependency bytes")
            self.assertTrue(cache.guard([root / "ok"], [b"supersecret"])[0])
            (root / "ok/leak").write_bytes(b"token=supersecret")
            self.assertEqual(cache.guard([root / "ok"], [b"supersecret"]), (False, "cache contains a configured credential value"))
            (root / "ok/leak").unlink()
            (root / "ok/link").symlink_to(root / "ok/file")
            self.assertEqual(cache.guard([root / "ok"], []), (False, "cache path contains a symlink"))


class SecretAndLogTests(unittest.TestCase):
    def test_scrub_redacts_forms_but_not_short_values(self):
        secret = 'p@ss"word/1234'
        data = "\n".join([secret, json.dumps(secret)[1:-1], base64.b64encode(secret.encode()).decode(), "abc"]).encode()
        forms = list(scrub.variants(secret) | scrub.variants("abc"))
        cleaned, count = scrub.scrub(data, forms)
        self.assertNotIn(b"word/1234", cleaned)
        self.assertNotIn(base64.b64encode(secret.encode()), cleaned)
        self.assertIn(b"abc", cleaned)
        self.assertGreaterEqual(count, 3)

    def test_registry_auth_writes_private_files_and_only_requested_kinds(self):
        with tempfile.TemporaryDirectory() as directory:
            environ = {"GITHUB_SOURCE_TOKEN": "gh-token-value", "REGISTRY_USERNAME": "bot", "REGISTRY_READ_TOKEN": "reg-token-value"}
            result = auth.build(Path(directory) / "a", github_git=False, registry_netrc=True, gradle_maven=True, environ=environ)
            home = Path(result["auth_home"])
            self.assertIn("git.faruqi.dev", (home / ".netrc").read_text())
            self.assertNotIn("github.com", (home / ".netrc").read_text())
            self.assertEqual(stat.S_IMODE((home / ".netrc").stat().st_mode), 0o600)
            self.assertIn("centralRegistryReadToken", (home / ".gradle/gradle.properties").read_text())
            apple = auth.build(Path(directory) / "b", github_git=True, registry_netrc=True, gradle_maven=False, environ=environ)
            self.assertFalse((Path(apple["auth_home"]) / ".gradle").exists())
            with self.assertRaises(SystemExit):
                auth.build(Path(directory) / "c", github_git=False, registry_netrc=True, gradle_maven=False, environ={})

    def test_stage_runner_writes_a_scrubbed_growing_log_and_keeps_the_exit_code(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            source = git_repo({"gradlew": "#!/bin/sh\n"}, executable=("gradlew",))
            (source / ".ci").mkdir()
            script = source / ".ci/build.sh"
            script.write_text('#!/bin/sh\necho "token=$LEAK_ME"\necho "child sees: ${CI_SECRET_TOKEN:-none}"\n'
                              'echo "op=$CI_OPERATION inputs=$CI_INPUTS_JSON"\nexit 3\n')
            script.chmod(0o755)
            subprocess.run(["git", "add", "-f", ".ci/build.sh"], cwd=source, check=True)
            environ = dict(os.environ, LEAK_ME="supersecretvalue", CI_SECRET_TOKEN="supersecretvalue",
                           CI_OPTIONS_JSON='{"build_configuration":"debug"}')
            log = base / "stage.log"
            completed = subprocess.run(
                [sys.executable, str(ROOT / "scripts/ci/ci_run_stage.py"), "--ecosystem", "gradle", "--stage", "build",
                 "--source", str(source), "--contract", str(ROOT / "contracts/repository-ci-v1.json"),
                 "--host-os", "linux", "--work-dir", str(base / "work"), "--log-path", str(log)],
                env=environ, capture_output=True, text=True)
            self.assertEqual(completed.returncode, 3, completed.stderr)
            text = log.read_text()
            self.assertNotIn("supersecretvalue", text + completed.stdout)
            self.assertIn("child sees: none", text)
            self.assertIn('inputs={"inputs":{"build_configuration":"debug"},"schemaVersion":1}', text)
            self.assertIn("exit 3", text)
            # The Actions log gets status lines only; every tool line stays in the log file.
            self.assertNotIn("child sees", completed.stdout)
            self.assertNotIn("op=build", completed.stdout)
            self.assertEqual(completed.stdout.splitlines(),
                             ["== stage build started ==", "== stage build finished result=failed exit=3 =="])
            self.assertEqual(stat.S_IMODE(log.stat().st_mode), 0o600)

    def test_release_credentials_reach_only_the_release_process_by_name_and_never_the_log(self):
        script = ('#!/bin/sh\necho "op=$CI_OPERATION host=$CI_HOST_OS inputs=$CI_INPUTS_JSON"\n'
                  'test -n "${CI_APPLE_TEAM_ID:-}" && echo "team set" || echo "team unset"\n'
                  'echo "value=${CI_APPLE_TEAM_ID:-}"\necho "prefixed=${CI_RELEASE_SECRET_CI_APPLE_TEAM_ID:-none}"\n')
        source = git_repo({".ci/release.sh": script, ".ci/build.sh": script}, executable=(".ci/release.sh", ".ci/build.sh"))
        options = '{"release_kind":"publish","build_identity":"1.0.0_281"}'
        for name, expected in (("release", "team set"), ("build", "team unset")):
            with self.subTest(stage=name), tempfile.TemporaryDirectory() as directory:
                base = Path(directory)
                environ = dict(os.environ, CI_RELEASE_SECRET_CI_APPLE_TEAM_ID="TEAMSECRET42", CI_OPTIONS_JSON=options)
                log = base / "stage.log"
                completed = subprocess.run(
                    [sys.executable, str(ROOT / "scripts/ci/ci_run_stage.py"), "--ecosystem", "xcode", "--stage", name,
                     "--source", str(source), "--contract", str(ROOT / "contracts/repository-ci-v1.json"),
                     "--host-os", "macos", "--work-dir", str(base / "work"), "--log-path", str(log)],
                    env=environ, capture_output=True, text=True)
                self.assertEqual(completed.returncode, 0, completed.stderr)
                text = log.read_text()
                self.assertIn(expected, text)
                self.assertNotIn("TEAMSECRET42", text + completed.stdout)
                self.assertIn("prefixed=none", text)
                if name == "release":
                    self.assertIn('op=release host=macos inputs={"inputs":{"build_identity":"1.0.0_281","release_kind":"publish"},"schemaVersion":1}', text)


class SkipStageTests(unittest.TestCase):
    def test_a_stage_without_a_convention_succeeds_and_says_why(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            source = git_repo({"App.xcodeproj/project.pbxproj": "x"})
            log = base / "stage.log"
            completed = subprocess.run(
                [sys.executable, str(ROOT / "scripts/ci/ci_run_stage.py"), "--ecosystem", "xcode", "--stage", "lint",
                 "--source", str(source), "--contract", str(ROOT / "contracts/repository-ci-v1.json"),
                 "--host-os", "macos", "--work-dir", str(base / "work"), "--log-path", str(log)],
                env=dict(os.environ, CI_OPTIONS_JSON="{}"), capture_output=True, text=True)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn("skipped", log.read_text())
            self.assertEqual(completed.stdout.splitlines(),
                             ["== stage lint started ==", "== stage lint finished result=skipped exit=0 =="])


class ActionsLogCarriesStatusOnlyTests(unittest.TestCase):
    def test_tool_output_and_annotations_never_reach_the_step_log(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            source = git_repo({"README.md": "x"})
            script = source / ".ci/build.sh"
            script.parent.mkdir()
            script.write_text('#!/bin/sh\necho "::error::tool failed"\necho "plain tool line"\n')
            script.chmod(0o755)
            subprocess.run(["git", "add", "-f", ".ci/build.sh"], cwd=source, check=True)
            log = base / "stage.log"
            done = subprocess.run(
                [sys.executable, str(ROOT / "scripts/ci/ci_run_stage.py"), "--ecosystem", "gradle", "--stage", "build",
                 "--source", str(source), "--contract", str(ROOT / "contracts/repository-ci-v1.json"),
                 "--host-os", "linux", "--work-dir", str(base / "work"), "--log-path", str(log),
                 "--s3-prefix", "logs/app/req1/build/"],
                env=dict(os.environ, CI_OPTIONS_JSON="{}"), capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("::error::tool failed", log.read_text())
            self.assertNotIn("::error", done.stdout)
            self.assertNotIn("plain tool line", done.stdout)
            self.assertEqual(done.stdout.splitlines(), [
                "== stage build started s3=logs/app/req1/build/ ==",
                "== stage build finished result=ok exit=0 s3=logs/app/req1/build/ =="])

    def test_a_log_that_cannot_reach_s3_fails_the_job_and_stage_workflows_pass_the_prefix(self):
        for name in (*ECOSYSTEMS, "oci-release", *(f"{n}-release" for n in NATIVE_RELEASE)):
            path = ROOT / f".github/workflows/ci-{name}-stage.yml"
            if not path.exists():
                continue
            text = path.read_text()
            for part in text.split("- name: Stop live log stream")[1:]:
                self.assertNotIn("continue-on-error", part.split("- name:")[0], name)
            if name in ECOSYSTEMS:
                self.assertIn('--s3-base "logs/${REPOSITORY##*/}/${REQUEST_ID}/"', text)
            elif name.endswith("-release") and name != "oci-release":
                self.assertIn('--s3-prefix "logs/${REPOSITORY##*/}/${REQUEST_ID}/release/"', text, name)
            elif name != "oci-release":
                self.assertIn('--s3-prefix "logs/${REPOSITORY##*/}/${REQUEST_ID}/${STAGE}/"', text, name)


class SourceRefResolutionTests(unittest.TestCase):
    """Every place an entry workflow turns the request's ref into the checkout ref: a full commit id is that commit, also
    when a branch of the same name exists; branches and tags keep their namespace."""

    SHA = "0123456789abcdef0123456789abcdef01234567"

    def resolvers(self):
        """The resolver scripts by entry path: ci-python/node/dotnet use ci-setup; ci-xcode/gradle plan, then execute."""
        def load(path):
            return yaml.safe_load((ROOT / path).read_text())
        action = load("actions/ci-setup/action.yml")["runs"]["steps"]
        plan = load(".github/workflows/repository-plan.yml")["jobs"]["plan"]["steps"]
        execute = load(".github/workflows/repository.yml")["jobs"]["execute"]["steps"]
        named = "Resolve exact repository source ref"
        return {
            "ci-setup": next(step["run"] for step in action if step.get("name") == named),
            "repository-plan": next(step["run"] for step in plan if step.get("name") == named),
            "repository": next(step["run"] for step in execute if step.get("name") == named),
        }

    def resolve(self, script: str, ref: str, is_tag: str):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "github-output"
            output.write_text("")
            result = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                                    env={**os.environ, "REQUESTED_REF": ref, "REQUESTED_IS_TAG": is_tag, "GITHUB_OUTPUT": str(output)})
            return result.returncode, output.read_text()

    def assert_everywhere(self, ref: str, is_tag: str, expected: str) -> None:
        for name, script in self.resolvers().items():
            with self.subTest(resolver=name, ref=ref, is_tag=is_tag):
                self.assertEqual(self.resolve(script, ref, is_tag), (0, f"full_ref={expected}\n"))

    def test_a_full_commit_id_is_checked_out_as_the_commit(self):
        self.assert_everywhere(self.SHA, "false", self.SHA)

    def test_branches_keep_their_namespace(self):
        for ref in ("main", "feature/x", self.SHA[:12], self.SHA + "0", self.SHA.upper(), "x" + self.SHA):
            self.assert_everywhere(ref, "false", f"refs/heads/{ref}")

    def test_tags_keep_their_namespace(self):
        for ref in ("1.2.3", self.SHA):
            self.assert_everywhere(ref, "true", f"refs/tags/{ref}")

    def test_an_invalid_name_is_still_refused(self):
        for name, script in self.resolvers().items():
            for ref, is_tag in (("bad..ref", "false"), ("bad..ref", "true"), ("main", "maybe"), ("", "false")):
                with self.subTest(resolver=name, ref=ref, is_tag=is_tag):
                    code, output = self.resolve(script, ref, is_tag)
                    self.assertNotEqual(code, 0)
                    self.assertEqual(output, "")

    def test_xcode_and_gradle_entries_hand_a_commit_on_unchanged(self):
        dispatch = yaml.safe_load((ROOT / ".github/workflows/central-ci-dispatch.yml").read_text())["jobs"]
        for ecosystem in ("xcode", "gradle"):
            with self.subTest(ecosystem=ecosystem), tempfile.TemporaryDirectory() as directory:
                entry = yaml.safe_load((ROOT / f".github/workflows/ci-{ecosystem}.yml").read_text())["jobs"]["dispatch"]
                self.assertEqual(entry["uses"], "./.github/workflows/central-ci-dispatch.yml")
                self.assertEqual(entry["with"]["ref"], "${{ inputs.ref }}")
                output = Path(directory) / "github-output"
                output.write_text("")
                subprocess.run([sys.executable, str(ROOT / "scripts/ci/central_ci_request.py"), "--ecosystem", ecosystem],
                               check=True, capture_output=True, cwd=directory,
                               env={**os.environ, "REPOSITORY": "StreamScapeTV/example", "REF": self.SHA, "IS_TAG": "false",
                                    "OPERATION": "test", "OPTIONS": "{}", "GITHUB_OUTPUT": str(output)})
                self.assertIn(f"ref={self.SHA}\n", output.read_text())
        self.assertEqual(dispatch["repository"]["uses"], "./.github/workflows/repository-plan.yml")
        self.assertEqual(dispatch["repository"]["with"]["ref"], "${{ needs.request.outputs.ref }}")
        plan = yaml.safe_load((ROOT / ".github/workflows/repository-plan.yml").read_text())["jobs"]["execute"]
        self.assertEqual(plan["uses"], "./.github/workflows/repository.yml")
        self.assertEqual(plan["with"]["ref"], "${{ inputs.ref }}")
        self.assertEqual(plan["with"]["expected_source_sha"], "${{ needs.plan.outputs.source_sha }}")


class WorkflowShapeTests(unittest.TestCase):
    def entry(self, name):
        return yaml.safe_load((ROOT / f".github/workflows/ci-{name}.yml").read_text())

    def all_paths(self):
        return [*[ROOT / f".github/workflows/ci-{n}{s}.yml" for n in ECOSYSTEMS for s in ("", "-stage")],
                *[ROOT / f".github/workflows/ci-{n}-release-stage.yml" for n in NATIVE_RELEASE],
                *(ROOT / "actions").glob("ci-*/action.yml"), ROOT / "actions/setup-tailscale/action.yml"]

    def test_entry_workflows_take_runner_inputs_and_name_the_request_in_run_name(self):
        for name in ECOSYSTEMS:
            document = self.entry(name)
            on = document.get("on") or document[True]
            self.assertEqual(set(on), {"workflow_dispatch"})
            inputs = on["workflow_dispatch"]["inputs"]
            self.assertEqual(set(inputs), {"request_id", "repository", "ref", "is_tag", "operation", "target", "options", "preparation"})
            self.assertIn("inputs.request_id", document["run-name"])
            self.assertEqual(document["permissions"], {"contents": "read"})
            # ci-workflows #1231: no workflow-level concurrency; a group keeps one pending run, so a second queued
            # request on the same branch would cancel the first (the runner serializes and cancels by request id)
            self.assertNotIn("concurrency", document)
            expected = ["dispatch", "report"] if name in HANDED_OFF else ["plan", name, "release", "report"]
            self.assertEqual(list(document["jobs"]), expected)

    def test_no_automatic_triggers(self):
        for name in ECOSYSTEMS:
            entry = yaml.safe_load((ROOT / f".github/workflows/ci-{name}.yml").read_text())
            stage = yaml.safe_load((ROOT / f".github/workflows/ci-{name}-stage.yml").read_text())
            self.assertEqual(set(entry.get("on") or entry[True]), {"workflow_dispatch"})
            self.assertEqual(set(stage.get("on") or stage[True]), {"workflow_call"})

    def test_workflows_never_call_agent_state_or_drive_or_a_global_cap(self):
        for path in self.all_paths():
            text = path.read_text()
            if path.name in [f"ci-{name}.yml" for name in ECOSYSTEMS]:
                # ci-workflows #1301: the report job, and only it, gets the Agent State access
                text = text.partition("\n  # ci-workflows #1301:")[0]
            for forbidden in ("agent-state", "AGENT_STATE", "MIRROR", "CF_ACCESS", "ci_run_id", "claim_ci_",
                              "google-drive", "GOOGLE_DRIVE", "CI_PROGRESS", "CI_LOG_UPLOADER", "secrets: inherit", "max-parallel"):
                if forbidden == "secrets: inherit" and path.name in ("ci-gradle.yml", "ci-xcode.yml"):
                    continue  # the hand-off forwards the secrets to the restored dispatch, as before 20 Nov
                self.assertNotIn(forbidden, text, f"{path.name}: {forbidden}")

    def test_third_party_actions_are_pinned_by_full_sha_and_local_actions_exist(self):
        for path in self.all_paths():
            document = yaml.safe_load(path.read_text())
            steps = document["runs"]["steps"] if "runs" in document else [s for j in document["jobs"].values() for s in j.get("steps", [])]
            for step in steps:
                value = step.get("uses")
                if value is None:
                    continue
                if value.startswith("./central-ci/"):
                    self.assertTrue((ROOT / value[len("./central-ci/"):] / "action.yml").is_file(), value)
                else:
                    self.assertRegex(value, SHA_PIN, f"{path.name}: {value}")

    def test_secrets_are_scoped_per_purpose_and_fixtures_only_reach_the_xcode_test_stage(self):
        forbidden = ["DOCKERHUB", "APPLE_", "APP_STORE", "REGISTRY_WRITE", "FORGEJO_REGISTRY_TOKEN", "BACKUP_S3",
                     "PROTECTED_DEPLOYED", "CLUSTER_INSPECTOR"]
        for name in ECOSYSTEMS:
            for suffix in ("", "-stage"):
                if suffix == "" and name in HANDED_OFF:
                    continue
                text = (ROOT / f".github/workflows/ci-{name}{suffix}.yml").read_text()
                if suffix == "":  # the release job (and only it) carries the publication secrets
                    text = text.split("\n  release:\n")[0]
                used = set(re.findall(r"secrets\.([A-Z0-9_]+)", text))
                for token in forbidden:
                    self.assertFalse([item for item in used if token in item], (name, token))
        gradle = (ROOT / ".github/workflows/ci-gradle-stage.yml").read_text()
        self.assertNotIn("STREAMSCAPE_", gradle)
        self.assertNotIn("XTREAM_", gradle)
        stage = yaml.safe_load((ROOT / ".github/workflows/ci-xcode-stage.yml").read_text())["jobs"]["stages"]["steps"]
        materialize = next(s for s in stage if s.get("name", "").startswith("Materialize integration-test fixtures"))
        self.assertEqual(materialize["if"], "${{ contains(fromJSON(inputs.stages), 'test') }}")
        for other in (*stage[:3], next(s for s in stage if s.get("id") == "setup")):
            self.assertFalse([k for k in (other.get("env") or {}) if "STREAMSCAPE" in k or "XTREAM" in k], other.get("name"))

    def test_release_operation_runs_the_chain_and_the_write_credential_is_publish_only(self):
        for ecosystem in ("node", "python"):
            self.assertEqual(self.entry(ecosystem)["jobs"]["release"]["needs"], ["plan", ecosystem])  # succeeds only when build and test passed
            self.assertTrue(self.entry(ecosystem)["jobs"]["release"]["if"].endswith(f"&& needs.{ecosystem}.result == 'success' }}}}"))
            actual = self.entry(ecosystem)["jobs"]["release"]["with"]
            expected = self.entry("node")["jobs"]["release"]["with"]
            self.assertEqual({k: v for k, v in actual.items() if k != "expected_source_sha"},
                             {k: v for k, v in expected.items() if k != "expected_source_sha"})
            self.assertIn(f"needs.{ecosystem}.outputs.source_sha", actual["expected_source_sha"])
            self.assertEqual(self.entry(ecosystem)["jobs"]["release"]["secrets"], self.entry("node")["jobs"]["release"]["secrets"])
        release = self.entry("node")["jobs"]["release"]
        self.assertIn("contains(fromJSON(needs.plan.outputs.stages), 'release')", release["if"])
        self.assertEqual(release["uses"], "./.github/workflows/ci-oci-release-stage.yml")
        self.assertNotIn("inherit", str(release["secrets"]))
        stage = yaml.safe_load((ROOT / ".github/workflows/ci-oci-release-stage.yml").read_text())
        steps = stage["jobs"]["stage"]["steps"]
        holders = [s["name"] for s in steps if "CI_REGISTRY_TOKEN" in (s.get("env") or {})]
        self.assertEqual(holders, ["Publish immutable images and charts"])
        for text in ((ROOT / ".github/workflows/ci-node-stage.yml").read_text(),):
            self.assertNotIn("FORGEJO_REGISTRY_TOKEN", text)
        self.assertIn("always()", next(s for s in steps if s["name"].startswith("Stop live log"))["if"])

    def test_native_release_runs_after_the_chain_with_the_store_credentials_in_its_own_job_only(self):
        credentials = {
            "xcode": {"APPLE_TEAM_ID", "APP_STORE_CONNECT_KEY_ID", "APP_STORE_CONNECT_ISSUER_ID", "APP_STORE_CONNECT_API_KEY_P8_BASE64"},
            "gradle": {"GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64", "ANDROID_PLAY_UPLOAD_KEYSTORE_BASE64",
                       "ANDROID_PLAY_UPLOAD_KEYSTORE_PASSWORD", "ANDROID_PLAY_UPLOAD_KEY_ALIAS", "ANDROID_PLAY_UPLOAD_KEY_PASSWORD"},
        }
        common = {"SOURCE_APP_ID", "SOURCE_APP_PRIVATE_KEY", "TS_OAUTH_CLIENT_ID", "TS_OAUTH_SECRET", "FORGEJO_REGISTRY_USERNAME",
                  "CIW_MAVEN_PACKAGE_READ_TOKEN", "S3_GITHUB_TRANSPORT_ACCESS_KEY", "S3_GITHUB_TRANSPORT_SECRET_KEY",
                  "S3_ENDPOINT", "S3_BUCKET"}
        for ecosystem in NATIVE_RELEASE:  # the entry workflows hand off (AS#1225); the stage workflows keep their boundary
            stage_text = (ROOT / f".github/workflows/ci-{ecosystem}-stage.yml").read_text()
            for name in credentials[ecosystem]:
                self.assertNotIn(name, stage_text)
            document = yaml.safe_load((ROOT / f".github/workflows/ci-{ecosystem}-release-stage.yml").read_text())
            self.assertEqual(set((document.get("on") or document[True])), {"workflow_call"})
            steps = document["jobs"]["release"]["steps"]
            holders = {s["name"] for s in steps for name in credentials[ecosystem]
                       if f"secrets.{name} " in str(s.get("env") or {})}
            self.assertTrue(holders <= {"Run the repository release entrypoint", "Write the Google Play credential files (private, this job only)"}, holders)
            run = next(s for s in steps if s.get("id") == "run")
            self.assertIn("--stage release", run["run"])
            if ecosystem == "gradle":
                self.assertEqual(run["env"]["CI_ANDROID_PLAY_SOURCE_IS_TAG"], "true")
                self.assertEqual(run["env"]["CI_ANDROID_PLAY_RELEASE_VERSION"], "${{ inputs.release_version }}")
                self.assertFalse([k for k in run["env"] if k.startswith("CI_SECRET_PLAY_")], "no unused credential copies")
            self.assertNotIn("inputs.", run["run"], "no workflow input is interpolated into shell")
            for key in run["env"]:
                if key.startswith("CI_RELEASE_SECRET_"):
                    self.assertTrue(key[len("CI_RELEASE_SECRET_"):].startswith(("CI_APPLE_", "CI_APP_STORE_CONNECT_", "CI_ANDROID_PLAY_")), key)
            streams = [s for s in steps if s.get("uses", "") == "./central-ci/actions/loki-log-stream"]
            self.assertEqual([(s["with"]["phase"], s["with"]["stage"]) for s in streams], [("start", "release"), ("stop", "release")])
            self.assertIn("always()", streams[1]["if"])
            self.assertFalse([s for s in steps if s.get("with", {}).get("phase") == "save"], "a release never saves a cache")

    def test_every_ecosystem_runs_all_stages_in_one_job_with_a_stream_per_stage_and_static_stage_steps(self):
        for name in ONE_JOB:
            self.one_job_shape(name)

    def one_job_shape(self, name):
        entry = self.entry(name)
        job = entry["jobs"][name]
        self.assertEqual(job["uses"], f"./.github/workflows/ci-{name}-stage.yml")
        self.assertEqual(job["with"]["stages"], "${{ needs.plan.outputs.job_stages }}")
        self.assertEqual(job["with"]["top"], "${{ inputs.operation }}")
        # the release stage is its own job: the one-job stage list never carries it
        self.assertIn('map(select(. != "release"))', (ROOT / f".github/workflows/ci-{name}.yml").read_text())
        self.assertNotIn("needs.lint", str(job), "lint never gates the build or the test")
        document = yaml.safe_load((ROOT / f".github/workflows/ci-{name}-stage.yml").read_text())
        steps = document["jobs"]["stages"]["steps"]
        names = [s.get("name", "") for s in steps]
        self.assertEqual(names[:3], ["stage lint requested", "stage test requested", "stage build requested"])
        for op in ("lint", "test", "build"):  # the broker reads exactly these static names (ci-broker stages_from_steps)
            self.assertIn(f"stage {op} passed", names)
            self.assertIn(f"stage {op} failed", names)
            self.assertEqual(f"stage {op} skipped" in names, name != "gradle")  # all but gradle may skip a stage
            passed = steps[names.index(f"stage {op} passed")]
            self.assertIn(f"steps.run.outputs.{op} == 'passed'", passed["if"])
            self.assertIn("always()", passed["if"])
        streams = [s for s in steps if s.get("uses", "") == "./central-ci/actions/loki-log-stream"]
        self.assertEqual([(s["with"]["phase"], s["with"]["stage"]) for s in streams],
                         [("start", "lint"), ("start", "test"), ("start", "build"), ("stop", "lint"), ("stop", "test"), ("stop", "build")])
        run = names.index("Run the requested stages")
        positions = [steps.index(s) for s in streams]
        self.assertTrue(all(p < run for p in positions[:3]) and all(p > run for p in positions[3:]))
        for stop in streams[3:]:
            self.assertIn("always()", stop["if"])
            self.assertNotIn("continue-on-error", stop)
        decide = steps[names.index(next(n for n in names if n.startswith("Decide the request result")))]
        self.assertIn("steps.run.outputs.request_ok != 'true'", decide["if"])
        self.assertIn("always()", decide["if"])
        self.assertNotIn("continue-on-error", steps[run])
        if name in CACHED:
            save = next(s for s in steps if s.get("name", "").startswith("Save "))
            # the save runs after failure, cancellation and timeout; only a fully ok request uses the exact key
            self.assertEqual(save["if"], "${{ always() && steps.setup.outcome == 'success' && steps.run.outcome != 'skipped' }}")
            self.assertEqual(save["with"]["complete"], "${{ steps.run.outcome == 'success' && steps.run.outputs.request_ok == 'true' }}")
            restore_step = next(step for step in steps if step.get("name", "").startswith("Restore "))
            self.assertNotIn("complete", restore_step["with"])
            self.assertLess(steps.index(save), names.index("Stop live log stream and flush the rest (lint)"))
        else:
            self.assertFalse([n for n in names if n.startswith(("Save ", "Restore "))], "python and node have no cache")
        self.assertNotIn("inputs.", "\n".join(steps[run]["run"].splitlines()), "no workflow input is interpolated into shell")

    def test_xcode_fixture_values_are_in_the_scrub_list_of_the_run_step(self):
        steps = yaml.safe_load((ROOT / ".github/workflows/ci-xcode-stage.yml").read_text())["jobs"]["stages"]["steps"]
        env = next(step for step in steps if step.get("id") == "run")["env"]
        for name in ("STREAMSCAPE_API_BASE", "STREAMSCAPE_EMAIL", "STREAMSCAPE_PASSWORD", "STREAMSCAPE_DEMO_EMAIL",
                     "STREAMSCAPE_DEMO_PASSWORD", "XTREAM_URL", "XTREAM_USERNAME", "XTREAM_PASSWORD"):
            self.assertEqual(env[f"CI_SECRET_FIXTURE_{name}"], f"${{{{ secrets.{name} }}}}")

    def test_s3_endpoint_and_bucket_are_explicit_secrets_everywhere(self):
        for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
            text = path.read_text()
            document = yaml.safe_load(text)
            on = document.get("on") or document[True]
            if path.name.startswith(("ci-gradle", "ci-xcode", "ci-python", "ci-node", "ci-oci")) and path.name not in ("ci-gradle.yml", "ci-xcode.yml"):
                self.assertNotIn("secrets: inherit", text, path.name)
            self.assertEqual(text.count("s3_secret_key:"), text.count("s3_endpoint: ${{ secrets.S3_ENDPOINT }}"), path.name)
            self.assertEqual(text.count("s3_secret_key:"), text.count("s3_bucket: ${{ secrets.S3_BUCKET }}"), path.name)
            if "secrets.S3_ENDPOINT" in text and isinstance(on, dict) and "workflow_call" in on:
                declared = on["workflow_call"]["secrets"]
                for name in ("S3_ENDPOINT", "S3_BUCKET"):
                    self.assertIn(name, declared, path.name)
                    self.assertFalse(declared[name].get("required"), path.name)
        for name in ONE_JOB:  # entry workflows map them to the stage jobs
            text = (ROOT / f".github/workflows/ci-{name}.yml").read_text()
            self.assertEqual(text.count("S3_ENDPOINT: ${{ secrets.S3_ENDPOINT }}"), text.count("uses: ./.github/workflows/ci-") - text.count("uses: ./.github/workflows/ci-report-end.yml"))

    def test_composite_actions_use_no_context_the_runner_rejects_in_a_manifest(self):
        # The runner fails to load an action manifest that names `vars` or `secrets` (run 44815453792, OP 7160).
        for path in sorted((ROOT / "actions").glob("*/action.yml")):
            text = path.read_text()
            for context in ("vars.", "secrets."):
                self.assertNotRegex(text, r"\$\{\{[^}]*\b" + re.escape(context), f"{path.parent.name}: {context}")

    def test_s3_actions_probe_with_the_endpoint_and_never_connect_tailscale_twice(self):
        # Run 44821576370: the probe had no S3_ENDPOINT, said unreachable, and a second Tailscale install failed (OP 7160).
        for name, env_name, source in (("loki-log-stream", "LOKI_URL", "${{ inputs.loki_url }}"),
                                       ("s3-upload", "S3_ENDPOINT", "${{ inputs.s3_endpoint }}")):
            steps = yaml.safe_load((ROOT / "actions" / name / "action.yml").read_text())["runs"]["steps"]
            probe = next(step for step in steps if step.get("id") == "probe")
            self.assertEqual(probe["env"][env_name], source, name)
            self.assertIn("tailscale status", probe["run"], name)
            connect = next(step for step in steps if "private-git" in step.get("uses", ""))
            self.assertIn("steps.probe.outputs.joined != 'true'", connect["if"], name)
            self.assertIn("steps.probe.outputs.reachable != 'true'", connect["if"], name)

    def test_node_version_comes_from_the_source_nvmrc_with_a_22_fallback(self):
        text = (ROOT / ".github/workflows/ci-node-stage.yml").read_text()
        steps = yaml.safe_load(text)["jobs"]["stages"]["steps"]
        names = [step.get("name", "") for step in steps]
        resolve = next(step for step in steps if step.get("id") == "node")
        setup = next(step for step in steps if "setup-node" in step.get("uses", ""))
        self.assertLess(names.index("Set up source, private network and registry authentication"), steps.index(resolve))
        self.assertLess(steps.index(resolve), steps.index(setup))
        self.assertEqual(setup["with"]["node-version"], "${{ steps.node.outputs.version }}")
        script = resolve["run"]

        def resolved(nvmrc):
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "source").mkdir()
                if nvmrc is not None:
                    (root / "source/.nvmrc").write_text(nvmrc)
                out = root / "out"
                subprocess.run(["bash", "-c", script], cwd=root, check=True, capture_output=True,
                               env={**os.environ, "GITHUB_OUTPUT": str(out)})
                return out.read_text().strip()

        self.assertEqual(resolved("26.7.0\n"), "version=26.7.0")
        self.assertEqual(resolved("v22\n"), "version=22")
        self.assertEqual(resolved(None), "version=22")
        self.assertEqual(resolved("lts/*\n"), "version=22")
        self.assertEqual(resolved("26.7.0; rm -rf /\n"), "version=22")

    def test_stage_cleanup_keeps_the_local_actions_the_post_steps_reload(self):
        # Deleting central-ci before the post-job phase made the runner lose ci-setup's action.yml (run 44815453792).
        for name in ECOSYSTEMS + ("oci-release",) + tuple(f"{n}-release" for n in NATIVE_RELEASE):
            path = ROOT / ".github/workflows" / f"ci-{name}-stage.yml"
            self.assertNotIn("/central-ci\"", path.read_text(), path.name)

    def test_entry_input_contract_with_the_runner(self):
        for name in ECOSYSTEMS:
            document = self.entry(name)
            on = (document.get("on") or document[True])["workflow_dispatch"]["inputs"]
            self.assertTrue(on["operation"]["required"])
            self.assertFalse(on["target"].get("required", False))

    def test_ci_setup_mints_an_organization_token_only_for_github_git(self):
        action = yaml.safe_load((ROOT / "actions/ci-setup/action.yml").read_text())["runs"]["steps"]
        repo = next(s for s in action if s.get("id") == "token_repo")
        org = next(s for s in action if s.get("id") == "token_org")
        self.assertIn("!= 'true'", repo["if"])
        self.assertEqual(repo["with"]["repositories"], "${{ steps.name.outputs.name }}")
        self.assertIn("== 'true'", org["if"])
        self.assertNotIn("repositories", org["with"])

    def test_cache_action_fails_closed_and_logs_into_the_stage_log(self):
        action = (ROOT / "actions/ci-cache/action.yml").read_text()
        self.assertIn('grep -q "HTTP 404"', action)
        self.assertIn("integration=none", action)
        self.assertIn('>> "${LOG_PATH}"', action)
        for name in CACHED:
            text = (ROOT / f".github/workflows/ci-{name}-stage.yml").read_text()
            self.assertLess(text.index("Prepare one log file per stage"), text.index("Restore "))
        self.assertNotIn("ci-cache", (ROOT / ".github/workflows/ci-python-stage.yml").read_text())

    def test_a_build_request_warms_a_build_cache_only_its_last_stage_saves(self):
        for name in CACHED:  # the entry workflows hand off (AS#1225); the stage workflows keep the cache contract
            text = (ROOT / f".github/workflows/ci-{name}-stage.yml").read_text()
            steps = yaml.safe_load(text)["jobs"]["stages"]["steps"]
            names = [step.get("name", "") for step in steps]
            save = next(step for step in steps if step.get("name", "").startswith("Save "))
            # one job: the single save is the last stage's, into the last stage's log
            self.assertEqual(save["with"]["log_path"], "${{ runner.temp }}/ci-work/stage-${{ inputs.last_stage }}.log")
            first_stop = "Stop live log stream and flush the rest (lint)"
            self.assertEqual(save["with"]["slot"], "${{ inputs.last_stage }}")
            restore = next(step for step in steps if step.get("name", "").startswith("Restore "))
            self.assertEqual(restore["with"]["slot"], "${{ inputs.last_stage }}")
            # the save line must reach the Loki log: the save runs before the stream stops
            self.assertLess(steps.index(save), names.index(first_stop))
        action = (ROOT / "actions/ci-cache/action.yml").read_text()
        self.assertIn("-cache-restore: seconds=", action)
        self.assertIn("-cache-save: seconds=", action)

    def test_the_slot_extends_the_exact_key_only(self):
        root = git_repo({"gradle/wrapper/gradle-wrapper.properties": "distributionUrl=https://x/gradle-9.7.1-bin.zip\n", "build.gradle.kts": "x"})
        args = ("gradle", root, "o/r", "develop", "false", "Linux", "X64", Path("/home/g"), datetime.date(2026, 11, 21), "develop")
        plain = cache.identity(*args)
        lint = cache.identity(*args, slot="lint")
        build = cache.identity(*args, slot="build")
        self.assertEqual(lint["key"], plain["key"] + "-lint")
        self.assertNotEqual(lint["key"], build["key"])
        self.assertEqual(lint["restore_keys"], plain["restore_keys"], "fallbacks stay slot-free so an older or other-stage cache still helps")
        self.assertEqual(build["fingerprint"], plain["fingerprint"])
        for bad in ("Build", "a/b", "x" * 17, "-x", "a b"):
            with self.assertRaises(SystemExit):
                cache.identity(*args, slot=bad)

    def test_stage_runs_without_central_secrets_in_the_product_environment_and_only_trusted_cache_saves(self):
        for name in ECOSYSTEMS:
            text = (ROOT / f".github/workflows/ci-{name}-stage.yml").read_text()
            if name in CACHED:
                self.assertIn("phase: restore", text)
                self.assertIn("phase: save", text)
            run = text.split("- name: Run the requested stages")[1].split("- name:")[0]
            self.assertNotIn("inputs.", run.split("run: |")[1], "no workflow input is interpolated into shell")
        action = (ROOT / "actions/ci-cache/action.yml").read_text()
        self.assertIn("lookup-only: true", action)
        self.assertIn("save_allowed == 'true'", action)
        # always() so a failed, cancelled or timed-out job still saves; a partial result never takes the exact key
        for step in yaml.safe_load(action)["runs"]["steps"]:
            if step.get("name", "").startswith(("Check whether this exact key", "Check cache is safe", "Save cache")):
                self.assertTrue(step["if"].startswith("${{ always() &&"), step["name"])
        self.assertEqual(action.count("format('{0}-partial', steps.identity.outputs.key)"), 2)


if __name__ == "__main__":
    unittest.main()
