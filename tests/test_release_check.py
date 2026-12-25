"""release-check (Agent State NS-50.16): the release up to the upload, on a machine and in the pipeline."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

from tests.release_fixture import CI_YAML, PINS, Project, STORE, git, machine

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci"))
import ci_pipeline_plan  # noqa: E402
import ci_yaml  # noqa: E402


class ScriptTests(unittest.TestCase):
    def check(self, target: str, box: Project | None = None, **env: str):
        box = box or Project()
        return box.release(target, "release-check", CI_VERSION="", CI_BUILD_NUMBER="", **env)

    def test_android_builds_and_inspects_and_uploads_nothing(self):
        result, log = self.check("android", **STORE)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("checked, nothing uploaded: a release would upload app-release.aab (android 2.5.0, build 77)", result.stdout)
        self.assertIn("flutter build appbundle --release --build-name 2.5.0 --build-number 77", log)
        self.assertEqual([line for line in log if line.startswith("hook")],
                         [f"hook {name} android 2.5.0 77 check=1 seen=[]" for name in ("before_build", "before_upload")])
        self.assertFalse([line for line in log if line.startswith("publish/")])

    def test_the_option_alone_makes_the_release_script_a_check(self):
        result, log = Project().release("android", CI_OPTIONS_JSON='{"release_check": true}', **STORE)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("checked, nothing uploaded", result.stdout)
        self.assertFalse([line for line in log if line.startswith("publish/")])

    def test_an_apple_check_on_a_machine_only_writes_the_file(self):
        for target in ("ios", "macos"):
            with self.subTest(target=target):
                box = Project(CI_YAML.replace(PINS, ""), files={"macos/ExportOptions.plist": "x\n"})
                result, log = self.check(target, box, **machine())
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"checked, nothing uploaded: a release would upload Runner.ipa ({target} 2.5.0, build 77)",
                              result.stdout)
                self.assertIn("plutil -replace destination -string export", " ".join(log))
                self.assertNotIn("upload", [line.split()[-2] for line in log if line.startswith("plutil -replace destination")])
                self.assertEqual(len([line for line in log if line.startswith("xcodebuild -exportArchive")]), 1)
                self.assertFalse([line for line in log if line.startswith("publish/")])

    def test_a_project_without_a_release_section_is_checked_without_hooks_or_pins(self):
        for target in ("android", "ios"):
            with self.subTest(target=target):
                result, log = self.check(target, Project(None), **machine(CI_YAML_MAPPED=""))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse([line for line in log if line.startswith(("hook", "gem", "publish/"))])

    def test_what_is_refused(self):
        own = Project(None, files={".ci/release.sh": "#!/bin/sh\necho published\n"})
        cases = [("", Project(), {}, "needs the target android, ios or macos"),
                 ("web", Project(), {}, "needs the target android, ios or macos"),
                 ("ios", Project(), STORE, "runs on a Mac only"),
                 ("android", own, {}, "project's own .ci/release.sh"),
                 ("android", Project(None, files={"pubspec.yaml": "name: app\n"}), {}, "no version: line")]
        for target, box, env, message in cases:
            with self.subTest(target=target, message=message):
                result, log = self.check(target, box, **env)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(message, result.stderr)
                self.assertFalse([line for line in log if line.startswith(("flutter build", "publish/", "published"))])


class ResolverTests(unittest.TestCase):
    """What a machine's job runs through: no store credential is needed, and none reaches the command."""

    def test_release_check_needs_no_store_secret_and_removes_every_one(self):
        box = Project()
        seen = "env | grep -E '^(GOOGLE_PLAY_SERVICE|XYZ_PLAY|APP_STORE_CONNECT)' | wc -l | tr -d ' '"
        command = [sys.executable, str(ROOT / "scripts/ci/ci_yaml.py"), "exec", "--kind", "flutter", "--target", "android",
                   "--stage"]
        env = {**os.environ, **STORE, "CI_YAML_JOB_SECRETS": "XYZ_PLAY"}
        result = subprocess.run([*command, "release-check", "--", "bash", "-c", seen], cwd=box.project, env=env,
                                capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "0"), result.stderr)
        env["XYZ_PLAY"] = ""
        for stage, code in (("release-check", 0), ("release", 2)):
            result = subprocess.run([*command, stage, "--", "true"], cwd=box.project, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, code, result.stderr)

    def test_a_section_on_another_kind_is_refused_not_skipped(self):
        box = Project()
        result = subprocess.run([sys.executable, str(ROOT / "scripts/ci/ci_yaml.py"), "require", "--kind", "gradle",
                                 "--stage", "release"], cwd=box.project, capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("release: is for a flutter project, this one is gradle", result.stderr)

    def test_the_schema_lists_the_same_keys(self):
        schema = json.loads((ROOT / "docs/ci.schema.json").read_text())
        for section, keys in ci_yaml.SECTIONS.items():
            self.assertEqual(set(schema["properties"][section]["properties"]), set(keys))


class PipelineTests(unittest.TestCase):
    def test_the_plan_takes_a_release_check_without_a_version_for_one_store_target(self):
        def errors(kind="flutter", stages='["release"]', target="android", check=True):
            return ci_pipeline_plan.check(kind, stages, json.dumps({"runner_label": "l", "product_target": target}), check)

        for target in ("android", "ios", "macos"):
            self.assertEqual(errors(target=target), [])
        for bad in ({"target": "web"}, {"target": ""}, {"kind": "gradle"}, {"stages": '["build"]'}, {"check": False}):
            self.assertTrue(errors(**bad), bad)

    def stage(self, check: str) -> str:
        """The release stage of a pipeline job whose project has its own .ci/release.sh."""
        workspace = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, workspace)
        shutil.copytree(ROOT / "scripts", workspace / "central-ci/scripts")
        source = workspace / "source"
        (source / ".ci").mkdir(parents=True)
        (source / ".ci/release.sh").write_text("#!/bin/sh\necho the project published\n")
        (source / ".ci/release.sh").chmod(0o755)
        git(source, "init", "-q")
        git(source, "add", "-A")
        git(source, "commit", "-q", "-m", "init")
        subprocess.run(["bash", str(workspace / "central-ci/scripts/ci/ci_pipeline_stage.sh"), "run", "release"], check=True,
                       capture_output=True, env={**os.environ, "KIND": "flutter", "RUNNER_TEMP": str(workspace / "temp"),
                                                 "GITHUB_WORKSPACE": str(workspace), "RELEASE_CHECK": check,
                                                 "GITHUB_OUTPUT": str(workspace / "output")})
        return (workspace / "temp/ci-work/stage-release.log").read_text()

    def test_a_release_check_never_runs_the_projects_own_release_script(self):
        self.assertIn("the project published", self.stage(""))
        log = self.stage("true")
        self.assertNotIn("the project published", log)
        self.assertIn("only the shared release can stop before the upload", log)

    def test_the_workflow_hands_a_release_check_no_store_credential_and_runs_no_publish_guard(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/ci-pipeline.yml").read_text())
        job = workflow["jobs"]["pipeline"]
        self.assertIn("inputs.operation == 'release-check'", job["env"]["RELEASE_CHECK"])
        steps = {step["name"]: step for step in job["steps"]}
        env = steps["Release: build the signed release file once"]["env"]
        stores = [n for n in env if n in ci_yaml.STORE_CREDENTIALS]
        self.assertEqual(sorted(stores), sorted(ci_yaml.STORE_CREDENTIALS))
        for name in stores:
            self.assertRegex(env[name], re.escape("env.RELEASE_CHECK != 'true' && secrets["), name)
        for name in ("Release: refuse an already published version",
                     "Release: prepare the ephemeral Apple Distribution signing identity"):
            self.assertIn("env.RELEASE_CHECK != 'true'", steps[name]["if"])


if __name__ == "__main__":
    unittest.main()
