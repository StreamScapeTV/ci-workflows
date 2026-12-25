#!/usr/bin/env python3
"""ci.yaml (Agent State NS-45.3): which existing secret stands behind a standard name. The resolver's behaviour."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/ci/ci_yaml.py"
sys.path.insert(0, str(ROOT / "scripts/ci"))
import ci_yaml  # noqa: E402

PRINT = ("import json,os; print(json.dumps({k: os.environ.get(k) for k in "
         "('GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64', 'XYZ', 'CI_YAML_MAPPED', 'CI_YAML_JOB_SECRETS')}))")
PLAY = "GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64"


def git(folder: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.org", *args], check=True,
                   capture_output=True)


class Project(unittest.TestCase):
    def project(self, text: str | None = None) -> Path:
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        git(folder, "init", "-q")
        if text is not None:
            (folder / "ci.yaml").write_text(text, encoding="utf-8")
            git(folder, "add", "ci.yaml")
        git(folder, "commit", "-q", "--allow-empty", "-m", "init")
        return folder

    def call(self, folder: Path, *args: str, **env: str) -> subprocess.CompletedProcess:
        environment = {k: v for k, v in os.environ.items() if not k.startswith("CI_")}
        environment.update(env)
        return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=folder, env=environment, capture_output=True,
                              text=True, timeout=30)


class Names(Project):
    def test_without_a_file_nothing_is_mapped(self):
        self.assertEqual(self.call(self.project(), "names").stdout.strip(), "{}")

    def test_any_secret_name_is_taken_with_comments_and_quotes(self):
        text = f"# a comment\nsecrets:\n  {PLAY}: XYZ  # any name\n\n  'REGISTRY_USERNAME': \"some_lower_name\"\n"
        result = self.call(self.project(text), "names")
        self.assertEqual(json.loads(result.stdout), {PLAY: "XYZ", "REGISTRY_USERNAME": "some_lower_name"})

    def test_the_file_of_the_commit_counts_and_is_found_from_a_subfolder(self):
        folder = self.project(f"secrets:\n  {PLAY}: COMMITTED\n")
        (folder / "ci.yaml").write_text(f"secrets:\n  {PLAY}: EDITED\n")
        (folder / "sub").mkdir()
        self.assertEqual(json.loads(self.call(folder / "sub", "names").stdout), {PLAY: "COMMITTED"})

    def test_what_fails_the_job(self):
        cases = {
            f"secrets:\n  {PLAY}: A\n  {PLAY}: B\n": f"ci.yaml line 3: the key '{PLAY}' is given twice",
            "secrets:\nsecrets:\n": "ci.yaml line 2: the key 'secrets' is given twice",
            "secrets:\n  MY_OWN_NAME: A\n": "ci.yaml line 2: 'MY_OWN_NAME' is not a standard secret name",
            "other: 1\n": "ci.yaml line 1 cannot be read",
            "secrets: [a]\n": "ci.yaml line 1 cannot be read",
            f"secrets:\n  - {PLAY}\n": "ci.yaml line 2 cannot be read",
            f"secrets:\n  {PLAY}: A\n    REGISTRY_USERNAME: B\n": "ci.yaml line 3 cannot be read: wrong indentation",
            f"secrets:\n  {PLAY}:\n": f"ci.yaml line 2: {PLAY} needs the name of a secret",
        }
        for name in ("SOURCE_APP_PRIVATE_KEY", "ts_oauth_secret", "S3_BUCKET", "S3_GITHUB_TRANSPORT_SECRET_KEY",
                     "AGENT_STATE_KEY", "GITHUB_TOKEN", "loki_endpoint"):
            cases[f"secrets:\n  {PLAY}: {name}\n"] = f"ci.yaml line 2: {PLAY} names {name}, which only serves CI itself"
        for text, message in cases.items():
            with self.subTest(text=text):
                result = self.call(self.project(text), "names")
                self.assertEqual((result.returncode, result.stdout), (2, ""))
                self.assertIn(message, result.stderr)

    def test_something_written_where_a_name_belongs_is_not_echoed(self):
        result = self.call(self.project(f"secrets:\n  {PLAY}: s3cr3t-v@lue\n"), "names")
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("s3cr3t", result.stderr)

    def test_the_example_is_read_and_the_schema_lists_the_same_names(self):
        self.assertTrue(ci_yaml.parse((ROOT / "docs/ci.example.yaml").read_text()))
        schema = json.loads((ROOT / "docs/ci.schema.json").read_text())
        self.assertEqual(set(schema["properties"]["secrets"]["properties"]), ci_yaml.STANDARD)


class Require(Project):
    def require(self, *args: str) -> subprocess.CompletedProcess:
        folder = self.project(f"secrets:\n  {PLAY}: XYZ\n  APPLE_TEAM_ID: OTHER_TEAM\n"
                              "  APPLE_DISTRIBUTION_P12_BASE64: OTHER_P12\n  DIRECTUS_LICENSE_KEY: LICENSE\n")
        return self.call(folder, "require", *args, **{PLAY: "", "APPLE_TEAM_ID": "", "DIRECTUS_LICENSE_KEY": "",
                                                      "APPLE_DISTRIBUTION_P12_BASE64": ""})

    def test_only_what_the_stage_and_target_need_is_required(self):
        cases = [(("flutter", "release", "android"), {PLAY}), (("flutter", "release", ""), {PLAY}),
                 (("flutter", "release", "ios"), {"APPLE_TEAM_ID"}), (("flutter", "release", "web"), set()),
                 (("gradle", "release", ""), {PLAY}), (("xcode", "release", ""), {"APPLE_TEAM_ID"}),
                 (("flutter", "test", "android"), {"DIRECTUS_LICENSE_KEY"}), (("flutter", "build", "android"), set()),
                 (("node", "release", ""), set())]
        for (kind, stage, target), names in cases:
            with self.subTest(kind=kind, stage=stage, target=target):
                result = self.require("--kind", kind, "--stage", stage, "--target", target)
                self.assertEqual({n for n in ci_yaml.STANDARD if f"{n} is mapped" in result.stderr}, names)
                self.assertEqual(result.returncode, 2 if names else 0)

    def test_the_message_names_both_names(self):
        result = self.require("--kind", "flutter", "--stage", "release")
        self.assertEqual(result.stderr, f"ci.yaml: {PLAY} is mapped to XYZ, which is missing or empty\n")

    def test_signing_certificates_are_githubs_only(self):
        arguments = ("--kind", "flutter", "--stage", "release", "--target", "ios")
        self.assertNotIn("P12", self.require(*arguments).stderr)
        self.assertIn("APPLE_DISTRIBUTION_P12_BASE64 is mapped to OTHER_P12", self.require(*arguments, "--github").stderr)


class Machine(Project):
    def exec_(self, text: str, **env: str) -> subprocess.CompletedProcess:
        return self.call(self.project(text), "exec", "--kind", "flutter", "--stage", "release", "--", sys.executable,
                         "-c", PRINT, **env)

    def test_the_standard_variable_holds_the_named_secret(self):
        result = self.exec_(f"secrets:\n  {PLAY}: XYZ\n", XYZ="other", CI_YAML_JOB_SECRETS=f"XYZ {PLAY}", **{PLAY: "default"})
        seen = json.loads(result.stdout)
        self.assertEqual((seen[PLAY], seen["CI_YAML_MAPPED"], seen["CI_YAML_JOB_SECRETS"]), ("other", PLAY, None))

    def test_without_a_file_the_default_stays(self):
        result = self.call(self.project(), "exec", "--stage", "release", "--", sys.executable, "-c", PRINT,
                           **{PLAY: "default", "CI_YAML_JOB_SECRETS": PLAY})
        self.assertEqual(json.loads(result.stdout)[PLAY], "default")

    def test_a_missing_named_secret_fails_and_the_default_is_never_used(self):
        for env in ({}, {"XYZ": ""}, {"XYZ": "a variable of the machine, not a job secret"}):
            with self.subTest(env=env):
                result = self.exec_(f"secrets:\n  {PLAY}: XYZ\n", CI_YAML_JOB_SECRETS=PLAY, **{PLAY: "default", **env})
                self.assertEqual((result.returncode, result.stdout), (2, ""))
                self.assertEqual(result.stderr, f"ci.yaml: {PLAY} is mapped to XYZ, which is missing or empty\n")

    def test_a_stage_that_does_not_need_it_runs_without_the_standard_variable(self):
        result = self.call(self.project(f"secrets:\n  {PLAY}: XYZ\n"), "exec", "--stage", "build", "--", sys.executable,
                           "-c", PRINT, **{PLAY: "default", "CI_YAML_JOB_SECRETS": PLAY})
        self.assertIsNone(json.loads(result.stdout)[PLAY])

    def test_without_a_file_the_revenuecat_variables_of_a_projects_own_script_are_unchanged(self):
        script = 'echo "${REVENUECAT_IOS_KEY-unset},${REVENUECAT_ANDROID_KEY-unset}"'
        folder = self.project()
        for env, seen in (({"REVENUECAT_IOS_KEY": "i", "REVENUECAT_ANDROID_KEY": "a"}, "i,a"), ({}, "unset,unset")):
            with self.subTest(env=env):
                result = self.call(folder, "exec", "--stage", "release", "--", "bash", "-c", script,
                                   CI_YAML_JOB_SECRETS=" ".join(env), **env)
                self.assertEqual(result.stdout.strip(), seen)

    def test_the_exit_code_is_the_commands(self):
        result = self.call(self.project(), "exec", "--", "bash", "-c", "exit 78")
        self.assertEqual(result.returncode, 78)


class Stages(Project):
    """The GitHub pipeline's stage runner: the file is checked before the stage script."""

    def stage(self, text: str, stage: str, **env: str) -> tuple[str, str]:
        workspace = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, workspace)
        shutil.copytree(ROOT / "scripts", workspace / "central-ci/scripts")
        source = self.project(text)
        (source / ".ci").mkdir()
        (source / f".ci/{stage}.sh").write_text('#!/bin/sh\necho "ran with [${DIRECTUS_LICENSE_KEY:-}]"\n')
        (source / f".ci/{stage}.sh").chmod(0o755)
        git(source, "add", ".ci")
        git(source, "commit", "-q", "-m", "stage")
        shutil.copytree(source, workspace / "source")
        output = workspace / "output"
        subprocess.run(["bash", str(workspace / "central-ci/scripts/ci/ci_pipeline_stage.sh"), "run", stage], check=True,
                       capture_output=True, env={**os.environ, "KIND": "node", "RUNNER_TEMP": str(workspace / "temp"),
                                                 "GITHUB_WORKSPACE": str(workspace), "GITHUB_OUTPUT": str(output), **env})
        return output.read_text().strip(), (workspace / f"temp/ci-work/stage-{stage}.log").read_text()

    def test_a_bad_file_fails_every_stage_before_its_script(self):
        for stage in ("lint", "build", "test"):
            with self.subTest(stage=stage):
                result, log = self.stage("secrets:\n  NOPE: A\n", stage)
                self.assertEqual(result, "result=failed")
                self.assertIn("'NOPE' is not a standard secret name", log)
                self.assertNotIn("ran with", log)

    def test_a_missing_named_secret_fails_the_stage_that_needs_it_only(self):
        text = "secrets:\n  DIRECTUS_LICENSE_KEY: XYZ\n"
        result, log = self.stage(text, "test", DIRECTUS_LICENSE_KEY="")
        self.assertEqual(result, "result=failed")
        self.assertIn("ci.yaml: DIRECTUS_LICENSE_KEY is mapped to XYZ, which is missing or empty", log)
        self.assertEqual(self.stage(text, "build", DIRECTUS_LICENSE_KEY="")[0], "result=passed")


if __name__ == "__main__":
    unittest.main()
