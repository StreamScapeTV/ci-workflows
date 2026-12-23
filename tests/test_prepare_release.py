"""prepare-release.yml (a plain job ci-broker dispatches) and scripts/ci/set-version.sh."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/prepare-release.yml"
SET_VERSION = ROOT / "scripts/ci/set-version.sh"


class PrepareReleaseWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.document = yaml.safe_load(WORKFLOW.read_text())
        (self.job_id, self.job), = self.document["jobs"].items()
        self.names = [step.get("name", "") for step in self.job["steps"]]

    def test_dispatch_contract(self):
        on = self.document.get("on") or self.document[True]
        self.assertEqual(set(on), {"workflow_dispatch"})
        inputs = on["workflow_dispatch"]["inputs"]
        self.assertEqual(set(inputs), {"request_id", "repository", "ref", "is_tag", "operation", "options"})
        self.assertTrue(all(spec["type"] == "string" for spec in inputs.values()))
        self.assertEqual(inputs["operation"]["default"], "prepare")
        self.assertEqual(inputs["options"]["default"], "{}")
        self.assertEqual(self.document["run-name"], "CI prepare-release ${{ inputs.request_id }}")
        self.assertEqual(self.document["permissions"], {"contents": "read"})
        self.assertIn("runner_label || 'ubuntu-latest'", self.job["runs-on"])

    def test_job_is_not_named_after_an_operation(self):
        operations = {"lint", "test", "build", "ui-test", "release", "prepare", "quality"}
        self.assertNotIn(self.job.get("name", self.job_id), operations)

    def test_stage_steps(self):
        for name in ("stage prepare requested", "stage prepare passed", "stage prepare failed"):
            self.assertIn(name, self.names)
        self.assertEqual(self.names[0], "stage prepare requested")
        failed = self.job["steps"][self.names.index("stage prepare failed")]
        self.assertIn("failure()", failed["if"])
        self.assertIn("exit 1", failed["run"])

    def test_write_token_exists_only_after_the_stamp(self):
        ids = [step.get("id") for step in self.job["steps"]]
        write = ids.index("write_token")
        self.assertLess(ids.index("stamp"), write)
        self.assertLess(write, ids.index("publish"))
        writes = [i for i, step in enumerate(self.job["steps"]) if step.get("with", {}).get("permission-contents") == "write"]
        self.assertEqual(writes, [write])
        self.assertIn("--atomic", self.job["steps"][ids.index("publish")]["run"])

    def test_the_central_actions_stay_for_their_post_steps(self):
        local = [step["uses"] for step in self.job["steps"] if step.get("uses", "").startswith("./central-ci/")]
        self.assertTrue(local)
        for step in self.job["steps"]:
            words = step.get("run", "").split()
            if "rm" in words:
                self.assertNotIn("central-ci", words, f"{step.get('name')} removes the actions whose post steps run after it")

    def test_inputs_never_interpolated_into_scripts(self):
        for step in self.job["steps"]:
            self.assertNotIn("${{", step.get("run", ""), step.get("name"))


class ChangelogStepTests(unittest.TestCase):
    """The changelog is promoted before any write token exists and can never fail the preparation."""

    def setUp(self):
        document = yaml.safe_load(WORKFLOW.read_text())
        (_, job), = document["jobs"].items()
        self.steps = job["steps"]
        self.ids = [step.get("id") for step in self.steps]

    def test_promoted_after_the_stamp_and_before_the_write_token(self):
        self.assertLess(self.ids.index("stamp"), self.ids.index("changelog"))
        self.assertLess(self.ids.index("changelog"), self.ids.index("write_token"))

    def test_a_changelog_problem_never_fails_the_job(self):
        step = self.steps[self.ids.index("changelog")]
        self.assertIs(step.get("continue-on-error"), True)
        self.assertIn("scripts/ci/changelog.py\" promote", step["run"])
        self.assertTrue(step["run"].rstrip().endswith("exit 0"))

    def test_notes_become_the_tag_message(self):
        publish = self.steps[self.ids.index("publish")]["run"]
        self.assertIn("release-notes.md", publish)
        self.assertIn('git tag -a --cleanup=verbatim "${TAG}" -F', publish)  # git strips "### Added" lines otherwise

    def test_tag_message_keeps_markdown_headings(self):
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory)
        run = lambda *a: subprocess.run(["git", "-C", str(directory), *a], capture_output=True, text=True, check=True).stdout
        run("init", "-q")
        run("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty", "-m", "x")
        (directory / "m").write_text("Release 1.1.0\n\n### Added\n\n- One\n")
        run("-c", "user.name=t", "-c", "user.email=t@example.invalid", "tag", "-a", "--cleanup=verbatim", "1.1.0", "-F", "m")
        self.assertEqual(run("tag", "-l", "--format=%(contents)", "1.1.0").strip(), "Release 1.1.0\n\n### Added\n\n- One")


class SetVersionTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def stamp(self, version="1.2.3", build="", kind=""):
        env = {**os.environ, "CI_VERSION": version, "CI_BUILD_NUMBER": build, "CI_KIND": kind}
        return subprocess.run(["bash", str(SET_VERSION)], cwd=self.dir, env=env, capture_output=True, text=True)

    def write(self, name, text):
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def test_pubspec_with_and_without_a_build_number(self):
        pubspec = self.write("pubspec.yaml", "name: app\nversion: 0.9.0+41\nenvironment:\n  sdk: ^3.0.0\n")
        self.assertEqual(self.stamp(build="42").returncode, 0)
        self.assertEqual(pubspec.read_text(), "name: app\nversion: 1.2.3+42\nenvironment:\n  sdk: ^3.0.0\n")
        self.assertEqual(self.stamp(version="1.2.4").returncode, 0)
        self.assertIn("version: 1.2.4+42\n", pubspec.read_text())

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_package_json(self):
        package = self.write("package.json", json.dumps({"name": "app", "version": "0.0.1", "private": True}))
        self.assertEqual(self.stamp().returncode, 0)
        self.assertEqual(json.loads(package.read_text()), {"name": "app", "version": "1.2.3", "private": True})

    def test_pyproject_project_table_only(self):
        pyproject = self.write("pyproject.toml", '[project]\nname = "app"\nversion = "0.1.0"\n\n[tool.other]\nversion = "9"\n')
        self.assertEqual(self.stamp().returncode, 0)
        self.assertEqual(pyproject.read_text(), '[project]\nname = "app"\nversion = "1.2.3"\n\n[tool.other]\nversion = "9"\n')

    def test_version_file(self):
        version = self.write("VERSION", "0.1.0\n")
        self.assertEqual(self.stamp(kind="dotnet").returncode, 0)
        self.assertEqual(version.read_text(), "1.2.3\n")

    def test_gradle_properties_replaced_and_added(self):
        props = self.write("gradle.properties", "org.gradle.jvmargs=-Xmx2g\nversionName=0.1.0\n")
        self.assertEqual(self.stamp(build="7").returncode, 0)
        self.assertEqual(props.read_text(), "org.gradle.jvmargs=-Xmx2g\nversionName=1.2.3\nversionCode=7\n")

    def test_the_projects_own_script_wins(self):
        self.write("pubspec.yaml", "version: 0.1.0\n")
        self.write(".ci/set-version.sh", 'printf "%s\\n" "$@" > args.txt\n')
        self.assertEqual(self.stamp(build="5").returncode, 0)
        self.assertEqual((self.dir / "args.txt").read_text(), "--version\n1.2.3\n--build-number\n5\n")
        self.assertEqual(self.stamp().returncode, 0)  # plain SemVer: the project script gets build number 0
        self.assertEqual((self.dir / "args.txt").read_text(), "--version\n1.2.3\n--build-number\n0\n")
        self.assertEqual((self.dir / "pubspec.yaml").read_text(), "version: 0.1.0\n")

    def test_nothing_to_stamp_is_fine(self):
        self.write("README.md", "hello\n")
        self.assertEqual(self.stamp().returncode, 0)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["README.md"])

    def test_bad_values_are_refused(self):
        self.assertNotEqual(self.stamp(version="1.2").returncode, 0)
        self.assertNotEqual(self.stamp(build="x1").returncode, 0)


if __name__ == "__main__":
    unittest.main()
