"""Runner label (scripts/ci/ci_execution_class.py runner-label): the label Agent State sends, used as sent."""
from __future__ import annotations

import argparse
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci"))
WORKFLOWS = ROOT / ".github/workflows"
STORE_SECRETS = ("APPLE_TEAM_ID", "APP_STORE_CONNECT_KEY_ID", "APP_STORE_CONNECT_ISSUER_ID", "APP_STORE_CONNECT_API_KEY_P8_BASE64")


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts/ci" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


execution = load("ci_execution_class")
validate = load("ci_validate_inputs")
run_stage = load("ci_run_stage")
CONTRACT = json.loads((ROOT / "contracts/repository-ci-v1.json").read_text())
REPOSITORY = "StreamScapeTV/example-app"


def workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text())


class NoCallerSelectionTests(unittest.TestCase):
    def test_the_entry_workflow_has_no_class_or_runner_input_and_resolves_from_the_repository_only(self):
        entry = workflow("ci-xcode.yml")
        inputs = (entry.get("on") or entry[True])["workflow_dispatch"]["inputs"]
        self.assertEqual(set(inputs), {"request_id", "repository", "ref", "is_tag", "operation", "target", "options", "preparation"})
        # AS#1225: the entry hands off to the restored dispatch; the restored repository workflows resolve the host
        # from the repository and OS only (ci_execution_class.py runner-label, Agent State get_ci_runner_label, #1226).
        self.assertEqual(list(entry["jobs"]), ["dispatch", "prepare", "dispatch_prepared"])
        self.assertEqual(entry["jobs"]["dispatch"]["uses"], "./.github/workflows/central-ci-dispatch.yml")
        text = (WORKFLOWS / "ci-xcode.yml").read_text()
        self.assertNotIn("self-hosted", text)
        self.assertNotIn("macos-latest-xl", text)
        for name in ("repository.yml", "maven.yml"):
            self.assertIn("central-ci/scripts/ci/ci_execution_class.py runner-label", (WORKFLOWS / name).read_text(), name)


class RunnerLabelTests(unittest.TestCase):
    """ci-workflows #1226: runs-on is options.runner_label, sent by the agent runner (it reads Agent State itself)."""

    def label(self, options, host_os="macos", repository=REPOSITORY):
        return execution.runner_label(host_os, json.dumps(options))

    def rejected(self, options, host_os="macos"):
        with self.assertRaises(execution.RunnerLabelError) as caught:
            self.label(options, host_os)
        return str(caught.exception)

    def test_a_known_label_is_the_runs_on_label_with_its_host_class(self):
        for label, (host_os, host_class) in {
            "ubuntu-latest": ("linux", "linux-hosted"), "ubuntu-latest-xl": ("linux", "linux-high-capacity"),
            "xcode-27": ("macos", "macos-hosted"),
            "macos-latest": ("macos", "macos-hosted"), "macos-latest-xl": ("macos", "macos-high-capacity"),
        }.items():
            with self.subTest(label=label):
                self.assertEqual(self.label({"runner_label": label, "product_target": "x"}, host_os),
                                 (label, host_class, "options"))

    def test_any_other_label_is_used_as_sent(self):
        # Agent State decides placement: a label this repository does not know is the runs-on label as sent.
        for value, host_os in (("self-hosted", "macos"), ("macos-latest-xxl", "macos"), ("big-linux", "linux")):
            with self.subTest(value=value):
                self.assertEqual(self.label({"runner_label": value}, host_os), (value, f"{host_os}-hosted", "options"))
        for value in ("", None, 1, ["macos-latest"], {"label": "macos-latest"}):
            with self.subTest(value=value):
                self.assertIn("options.runner_label is required", self.rejected({"runner_label": value}))
        with self.assertRaises(execution.RunnerLabelError):
            execution.runner_label("macos", "[]")
        with self.assertRaises(execution.RunnerLabelError):
            execution.runner_label("macos", "{not json")
        with self.assertRaises(execution.RunnerLabelError):
            execution.runner_label("windows", "{}")

    def test_a_known_label_of_the_other_os_uses_that_legs_os_default(self):
        cases = {
            ("macos-latest-xl", "linux"): ("ubuntu-latest", "linux-hosted"),
            ("macos-latest", "linux"): ("ubuntu-latest", "linux-hosted"),
            ("xcode-27", "linux"): ("ubuntu-latest", "linux-hosted"),
            ("ubuntu-latest-xl", "macos"): ("macos-latest", "macos-hosted"),
            ("ubuntu-latest", "macos"): ("macos-latest", "macos-hosted"),
        }
        for (label, host_os), (default, host_class) in cases.items():
            with self.subTest(label=label, host_os=host_os):
                self.assertEqual(self.label({"runner_label": label}, host_os), (default, host_class, "other-os"))

    def test_multi_os_release_readiness_uses_the_label_on_its_os_and_the_default_on_the_other(self):
        # library-package-release.yml readiness runs a fixed macOS and Linux matrix with the same request options.
        readiness = workflow("library-package-release.yml")["jobs"]["readiness"]
        self.assertEqual(readiness["with"]["request_options"], "${{ inputs.request_options }}")
        self.assertEqual(readiness["with"]["host_os"], "${{ matrix.host_os }}")
        options = '{"runner_label": "macos-latest-xl"}'
        legs = {host_os: execution.runner_label(host_os, options) for host_os in ("macos", "linux")}
        self.assertEqual(legs["macos"], ("macos-latest-xl", "macos-high-capacity", "options"))
        self.assertEqual(legs["linux"], ("ubuntu-latest", "linux-hosted", "other-os"))
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = execution.main(["runner-label", "--repository", REPOSITORY, "--host-os", "linux", "--options", options])
        self.assertEqual((code, out.getvalue()), (0, "runner_label=ubuntu-latest\nhost_class=linux-hosted\n"))
        self.assertEqual(err.getvalue().count("\n"), 1)
        self.assertIn("is not a linux label", err.getvalue())

    def test_an_absent_label_is_rejected_with_a_clear_message(self):
        for host_os in ("macos", "linux"):
            for options in ("{}", "", '{"product_target": "x"}'):
                with self.subTest(host_os=host_os, options=options):
                    with self.assertRaises(execution.RunnerLabelError) as caught:
                        execution.runner_label(host_os, options)
                    self.assertIn("options.runner_label is required", str(caught.exception))

    def test_no_repository_runner_mapping_remains(self):
        for name in ("repository_host_class", "REPOSITORY_HOST_CLASS", "CLASS_LABEL"):
            self.assertFalse(hasattr(execution, name), name)
        self.assertNotIn("fallback", (ROOT / "scripts/ci/ci_execution_class.py").read_text().lower())

    def test_the_command_prints_the_label_or_exits_non_zero(self):
        def run(*extra):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = execution.main(["runner-label", "--repository", REPOSITORY, *extra])
            return code, out.getvalue(), err.getvalue()

        self.assertEqual(run("--host-os", "linux", "--options", '{"runner_label": "ubuntu-latest-xl"}')[:2],
                         (0, "runner_label=ubuntu-latest-xl\nhost_class=linux-high-capacity\n"))
        code, out, err = run("--host-os", "macos")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("options.runner_label is required", err)
        self.assertEqual(run("--host-os", "macos", "--options", '{"runner_label": "big-mac"}')[:2],
                         (0, "runner_label=big-mac\nhost_class=macos-hosted\n"))

    def test_the_helper_makes_no_network_call(self):
        source = (ROOT / "scripts/ci/ci_execution_class.py").read_text()
        for forbidden in ("urllib", "http", "MIRROR", "CF_ACCESS", "AGENT_STATE", "requests"):
            self.assertNotIn(forbidden, source.replace("https://", ""), forbidden)

    def test_stage_options_never_carry_the_runner_label(self):
        for ecosystem in ("node", "python"):
            result = validate.validate(ecosystem=ecosystem, is_tag="false", operation="build",
                                       options_raw=json.dumps({"runner_label": "ubuntu-latest-xl"}))
            self.assertNotIn("runner_label", result["options"], ecosystem)


class RunnerLabelWiringTests(unittest.TestCase):
    FORBIDDEN = ("MIRROR", "CF_ACCESS", "AGENT_STATE", "get_ci_runner_label\n", "/rest/v1/")

    def test_no_label_workflow_calls_agent_state_or_the_mirror(self):
        for name in ("repository.yml", "maven.yml", "repository-plan.yml", "library-package-release.yml",
                     "central-ci-dispatch.yml", "ci-node.yml", "ci-python.yml"):
            text = (WORKFLOWS / name).read_text()
            if name == "repository.yml":
                # ci-workflows #1291: only the two quality-gated secret expressions of the quality upload step.
                for secret in ("AGENT_STATE_SUPABASE_URL", "AGENT_STATE_SUPABASE_SECRET_KEY"):
                    expression = f"{secret}: ${{{{ inputs.operation == 'quality' && secrets.{secret} || '' }}}}"
                    self.assertEqual(text.count(expression), 1, expression)
                    text = text.replace(expression, "")
                    declaration = f"      {secret}:\n        required: false\n"
                    self.assertEqual(text.count(declaration), 1)
                    document = workflow(name)
                    self.assertEqual((document.get("on") or document[True])["workflow_call"]["secrets"][secret], {"required": False})
                    text = text.replace(declaration, "")
            for forbidden in self.FORBIDDEN:
                self.assertNotIn(forbidden, text, f"{name}: {forbidden}")

    def test_restored_host_jobs_check_the_request_label(self):
        for name in ("repository.yml", "maven.yml"):
            with self.subTest(workflow=name):
                document = workflow(name)
                declared = (document.get("on") or document[True])["workflow_call"]["inputs"]["request_options"]
                self.assertEqual(declared.get("default"), "{}")
                step = next(s for s in document["jobs"]["resolve_host"]["steps"] if s.get("id") == "host")
                self.assertEqual(step["env"]["REQUEST_OPTIONS"], "${{ inputs.request_options }}")
                self.assertIn('resolved="$(python3 central-ci/scripts/ci/ci_execution_class.py runner-label', step["run"])
                self.assertIn('--options "${REQUEST_OPTIONS}"', step["run"])
                self.assertIn("set -Eeuo pipefail", step["run"])
                self.assertNotIn("inputs.", step["run"], "no workflow input is interpolated into shell")

    def test_the_request_options_reach_every_label_reading_workflow(self):
        expected = {
            ("central-ci-dispatch.yml", "repository"): "${{ inputs.options }}",
            ("central-ci-dispatch.yml", "repository_release"): "${{ inputs.options }}",
            ("central-ci-dispatch.yml", "library_package_release"): "${{ inputs.options }}",
            ("repository-plan.yml", "execute"): "${{ inputs.request_options }}",
            ("library-package-release.yml", "readiness"): "${{ inputs.request_options }}",
            ("library-package-release.yml", "release_prepare"): "${{ inputs.request_options }}",
            ("library-package-release.yml", "maven"): "${{ inputs.request_options }}",
        }
        for (name, job), value in expected.items():
            with self.subTest(workflow=name, job=job):
                self.assertEqual(workflow(name)["jobs"][job]["with"]["request_options"], value)

    def test_node_and_python_stage_jobs_run_on_the_plan_label(self):
        for ecosystem in ("node", "python"):
            with self.subTest(ecosystem=ecosystem):
                entry = workflow(f"ci-{ecosystem}.yml")
                plan = entry["jobs"]["plan"]
                self.assertEqual(plan["outputs"]["runner_label"], "${{ steps.runner.outputs.runner_label }}")
                step = next(s for s in plan["steps"] if s.get("id") == "runner")
                self.assertIn("ci_execution_class.py runner-label", step["run"])
                self.assertIn('--host-os linux --options "${OPTIONS}"', step["run"])
                self.assertEqual(step["env"], {"REPOSITORY": "${{ inputs.repository }}", "OPTIONS": "${{ inputs.options }}"})
                for job_name, stage_file, stage_job in ((ecosystem, f"ci-{ecosystem}-stage.yml", "stages"),
                                                        ("release", "ci-oci-release-stage.yml", "stage")):
                    self.assertEqual(entry["jobs"][job_name]["with"]["runner_label"], "${{ needs.plan.outputs.runner_label }}")
                    stage = workflow(stage_file)
                    self.assertTrue((stage.get("on") or stage[True])["workflow_call"]["inputs"]["runner_label"]["required"])
                    self.assertEqual(stage["jobs"][stage_job]["runs-on"], "${{ inputs.runner_label }}")
                    names = [s.get("name", "") for s in stage["jobs"][stage_job]["steps"]]
                    self.assertFalse([n for n in names if n.startswith("Assert reviewed")], "Agent State decides the runner")


class SelfHostedSecretBoundaryTests(unittest.TestCase):
    def test_store_credentials_reach_only_the_hosted_class(self):
        # The restored library-package release (streamscape-media on the persistent Mac) never receives a store credential.
        dispatch = workflow("central-ci-dispatch.yml")["jobs"]["library_package_release"]["secrets"]
        for name in STORE_SECRETS:
            self.assertNotIn(name, dispatch, name)


class PrivateNetworkStateTests(unittest.TestCase):
    def test_tailscale_changes_state_only_on_hosted_runners(self):
        # On a self-hosted runner the private network is persistent: the action only probes reachability, so a job
        # leaves no Tailscale login, route, DNS change or daemon to tear down.
        steps = yaml.safe_load((ROOT / "actions/private-git/action.yml").read_text())["runs"]["steps"]
        probe = [s for s in steps if s.get("name") == "Verify private Git service reachability"]
        self.assertEqual(len(probe), 1)
        self.assertNotIn("if", probe[0])
        for step in steps:
            if step is not probe[0]:
                self.assertIn("runner.environment == 'github-hosted'", step.get("if", ""), step.get("name"))
        for name in ("loki-log-stream", "s3-upload"):
            connects = [s for s in yaml.safe_load((ROOT / "actions" / name / "action.yml").read_text())["runs"]["steps"]
                        if "private-git" in s.get("uses", "")]
            self.assertTrue(connects, name)
            for step in connects:
                self.assertIn("runner.environment == 'github-hosted'", step["if"], name)
        self.assertIn("nothing needs tearing down", (ROOT / "actions/setup-tailscale/action.yml").read_text())


class PersistentHostHygieneTests(unittest.TestCase):
    def test_stage_processes_get_unbuffered_xcodebuild_output_for_every_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            args = argparse.Namespace(stage="test", home="", gradle_user_home="", git_config="", host_os="macos", work_dir=directory)
            self.assertEqual(run_stage.child_environment(args, {})["NSUnbufferedIO"], "YES")

    def test_stage_processes_see_the_hosted_class_of_their_os(self):
        with tempfile.TemporaryDirectory() as directory:
            for host_os in ("macos", "linux"):
                args = argparse.Namespace(stage="build", home="", gradle_user_home="", git_config="",
                                          host_os=host_os, work_dir=directory)
                self.assertEqual(run_stage.child_environment(args, {})["CI_HOST_CLASS"], f"{host_os}-hosted")

if __name__ == "__main__":
    unittest.main()
