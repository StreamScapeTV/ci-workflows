"""Small shared-infrastructure actions used by the convention CI kind workflows (docs/convention-ci.md)."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
KIND_WORKFLOWS = {"ci-kind-stage.yml": ("stage",), "ci-kind-release.yml": ("build", "publish")}
REGISTRIES = ("maven", "oci", "helm", "swift")


def steps(workflow: str, job: str) -> list[dict]:
    return yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text())["jobs"][job]["steps"]


def action(name: str) -> dict:
    return yaml.safe_load((ROOT / "actions" / name / "action.yml").read_text())


class KindWorkflowsUseSharedActionsTests(unittest.TestCase):
    def test_every_kind_job_streams_its_log_to_loki_and_flushes_it(self):
        for workflow, jobs in KIND_WORKFLOWS.items():
            for job in jobs:
                with self.subTest(workflow=workflow, job=job):
                    loki = [s for s in steps(workflow, job) if s.get("uses") == "./central-ci/actions/loki-log-stream"]
                    phases = {s["with"]["phase"]: s for s in loki}
                    self.assertEqual(set(phases), {"start", "stop"})
                    self.assertIn("always()", phases["stop"]["if"])
                    self.assertEqual(phases["start"]["with"]["request_id"], "${{ inputs.request_id }}")

    def test_build_jobs_use_setup_and_every_registry_action(self):
        for workflow, job in (("ci-kind-stage.yml", "stage"), ("ci-kind-release.yml", "build")):
            with self.subTest(workflow=workflow):
                uses = [s.get("uses", "") for s in steps(workflow, job)]
                self.assertIn("./central-ci/actions/ci-setup", uses)
                for registry in REGISTRIES:
                    self.assertIn(f"./central-ci/actions/registry-{registry}", uses)
                document = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text())
                self.assertIn("registries", (document.get("on") or document[True])["workflow_call"]["inputs"])

    def test_registry_actions_are_short_shell_and_write_only_into_the_auth_home(self):
        for registry in REGISTRIES:
            with self.subTest(registry=registry):
                document = action(f"registry-{registry}")
                self.assertEqual(document["runs"]["using"], "composite")
                for step in document["runs"]["steps"]:
                    self.assertEqual(step["shell"], "bash")
                    self.assertNotIn("python", step["run"])
                    self.assertLessEqual(len(step["run"].splitlines()), 20)
                    self.assertNotIn("echo \"${REGISTRY_READ_TOKEN", step["run"])

    def test_registry_actions_write_the_expected_files(self):
        expected = {"maven": ".gradle/gradle.properties", "oci": ".docker/config.json",
                    "helm": ".config/helm/registry/config.json", "swift": ".swiftpm/configuration/registries.json"}
        # One registry account (owner, 22 Dec 2026): the write token alone also reads.
        tokens = ({"REGISTRY_READ_TOKEN": "t"}, {"REGISTRY_READ_TOKEN": "", "REGISTRY_WRITE_TOKEN": "t"})
        for (registry, relative), token in ((item, token) for item in expected.items() for token in tokens):
            with self.subTest(registry=registry, token=sorted(token)), tempfile.TemporaryDirectory() as directory:
                home = Path(directory) / "home"
                home.mkdir()
                step = action(f"registry-{registry}")["runs"]["steps"][0]
                inputs = action(f"registry-{registry}")["inputs"]
                env = {**os.environ, "AUTH_HOME": str(home), "REGISTRY_USERNAME": "u", **token,
                       "GITHUB_ENV": str(Path(directory) / "env"), "REGISTRY_HOST": "git.faruqi.dev",
                       "REGISTRY_URL": inputs.get("registry_url", {}).get("default", "")}
                subprocess.run(["bash", "-c", step["run"]], env=env, check=True)
                written = home / relative
                self.assertTrue(written.is_file())
                self.assertEqual(written.stat().st_mode & 0o077, 0)

    def test_missing_credentials_fail(self):
        for registry in REGISTRIES:
            with self.subTest(registry=registry), tempfile.TemporaryDirectory() as directory:
                step = action(f"registry-{registry}")["runs"]["steps"][0]
                env = {**os.environ, "AUTH_HOME": directory, "REGISTRY_USERNAME": "", "REGISTRY_READ_TOKEN": "",
                       "REGISTRY_WRITE_TOKEN": "", "GITHUB_ENV": str(Path(directory) / "env")}
                result = subprocess.run(["bash", "-c", step["run"]], env=env, capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)

    @unittest.skipUnless(shutil.which("actionlint"), "actionlint not installed")
    def test_kind_workflows_are_actionlint_clean(self):
        subprocess.run(["actionlint", "-shellcheck=", *(str(ROOT / ".github/workflows" / w) for w in KIND_WORKFLOWS)],
                       check=True)


if __name__ == "__main__":
    unittest.main()
