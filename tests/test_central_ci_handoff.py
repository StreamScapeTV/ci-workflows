"""ci-broker entry workflows hand off to the restored pre-20 Nov workflows (AS#1225).

The request the Agent State ci_runs claim used to return now comes from the broker's inputs
(scripts/ci/central_ci_request.py); the restored workflows keep no Agent State call (owner
decisions 149 and 157).
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
RESTORED = (
    "central-ci-dispatch.yml", "repository-plan.yml", "repository.yml", "android.yml", "apple.yml",
    "apple-swiftpm.yml", "maven.yml", "library-package-release.yml",
)
SCRIPT = ROOT / "scripts/ci/central_ci_request.py"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts/ci" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


request = load("central_ci_request")


def workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def resolve(**overrides) -> dict:
    values = {
        "ecosystem": "xcode", "repository": "StreamScapeTV/example-app", "ref": "develop",
        "is_tag": "false", "operation": "test", "options_raw": "{}",
    }
    values.update(overrides)
    return request.resolve(**values)


class RequestMappingTests(unittest.TestCase):
    def test_validation_operations_map_to_the_repository_route_with_the_ecosystem_host(self):
        for operation in ("lint", "build", "test", "ui-test", "quality"):
            for ecosystem, host_os in (("gradle", "linux"), ("xcode", "macos")):
                result = resolve(ecosystem=ecosystem, operation=operation)
                self.assertEqual(result["workflow_key"], "validation.repository")
                self.assertEqual(result["test_profile"], operation)
                inputs = json.loads(result["inputs_json"])
                self.assertEqual(inputs, {"host_os": host_os, "semantic_inputs": "{}"})

    def test_quality_rejects_tag_and_product_semantic_options(self):
        for overrides in ({"is_tag": "true"}, {"options_raw": '{"product_target":"App"}'},
                          {"options_raw": '{"test_selectors":["AppTests/Foo"]}'}):
            with self.subTest(overrides=overrides), self.assertRaises(SystemExit):
                resolve(operation="quality", **overrides)
        result = resolve(operation="quality", options_raw='{"runner_label":"macos-latest"}')
        self.assertEqual(json.loads(result["inputs_json"])["semantic_inputs"], "{}")

    def test_only_the_pre_refactor_semantic_options_reach_the_repository_scripts(self):
        options = {"product_target": "App", "test_selectors": ["AppTests/Foo"], "ui_mode": "smoke",
                   "scheme": "App", "build_configuration": "Debug", "release_kind": "publish"}
        result = resolve(operation="ui-test", options_raw=json.dumps(options))
        semantic = json.loads(json.loads(result["inputs_json"])["semantic_inputs"])
        self.assertEqual(semantic, {"product_target": "App", "test_selectors": ["AppTests/Foo"], "ui_mode": "smoke"})

    def test_targeted_test_selectors_reach_the_stage_inputs_for_gradle_and_xcode(self):
        # proves: ci-workflows #1298 (the request's test_selectors are carried to the repository script, never dropped)
        selectors = ["com.example.FooTest", "com.example.BarTest#baz", ":lib::pkg.QuxTest", "AppTests/Suite/testCase"]
        for ecosystem in ("gradle", "xcode"):
            for operation in ("test", "ui-test"):
                with self.subTest(ecosystem=ecosystem, operation=operation):
                    result = resolve(ecosystem=ecosystem, operation=operation,
                                     options_raw=json.dumps({"test_selectors": selectors, "runner_label": "x"}))
                    semantic = json.loads(json.loads(result["inputs_json"])["semantic_inputs"])
                    self.assertEqual(semantic, {"test_selectors": selectors})

    def test_unusable_test_selectors_fail_the_request_with_a_named_line(self):
        # proves: ci-workflows #1298 (a typo or an unsupported argument never turns into an unfiltered run)
        cases = (
            ({"test_selectors": []}, "test", "non-empty list"),
            ({"test_selectors": "Foo"}, "test", "non-empty list"),
            ({"test_selectors": ["--tests"]}, "test", "invalid selector"),
            ({"test_selectors": ["a b"]}, "test", "invalid selector"),
            ({"test_selectors": [1]}, "test", "invalid selector"),
            ({"test_selectors": ["a.B", "a.B"]}, "test", "duplicate"),
            ({"test_selectors": [f"a.T{n}" for n in range(65)]}, "test", "at most 64"),
            ({"test_selectors": [f"{n}" + "x" * 239 for n in range(10)]}, "test", "more than 2048 bytes"),
            ({"test_selectors": ["a.B"]}, "build", "only to the test and ui-test"),
            ({"test_args": ["--tests", "a.B"]}, "test", "test_args is not supported"),
        )
        for options, operation, expected in cases:
            for ecosystem in ("gradle", "xcode"):
                with self.subTest(options=str(options)[:60], operation=operation, ecosystem=ecosystem):
                    with self.assertRaises(SystemExit) as raised:
                        resolve(ecosystem=ecosystem, operation=operation, options_raw=json.dumps(options))
                    self.assertIn(expected, str(raised.exception))
                    self.assertTrue(str(raised.exception).startswith("central CI request: "))

    def test_the_requested_stage_logs_its_test_selectors(self):
        # proves: ci-workflows #1298 (the log shows the selectors the stage received)
        text = (WORKFLOWS / "repository.yml").read_text()
        self.assertIn('## test_selectors (%d): %s', text)
        self.assertIn('if test "${stage}" = "${OPERATION}"; then\n                # ci-workflows #1298', text)

    def test_a_release_takes_one_route_by_ecosystem_never_by_repository_name(self):
        for repository in ("StreamScapeTV/example-service", "StreamScapeTV/example-app", "Other/example-app"):
            for ecosystem, host_os in (("gradle", "linux"), ("xcode", "macos")):
                result = resolve(ecosystem=ecosystem, repository=repository, ref="1.2.3_45", is_tag="true",
                                 operation="release", options_raw='{"release_kind":"publish"}')
                self.assertEqual((result["workflow_key"], result["test_profile"]), ("release.repository", host_os), repository)
                self.assertEqual(result["inputs_json"], "{}")
        self.assertFalse([name for name in dir(request) if name in ("RELEASE_ROUTES", "COMPONENT_RELEASES")])

    def test_a_release_from_a_branch_is_refused(self):
        with self.assertRaises(SystemExit):
            request.resolve(ecosystem="xcode", repository="StreamScapeTV/example-app", ref="main", is_tag="false",
                            operation="release", options_raw="{}")

    def test_requests_outside_the_bound_fail_closed(self):
        for overrides in (
            {"operation": "release"},  # a release needs a tag
            {"operation": "deploy"},
            {"ecosystem": "node"},
            {"repository": "no-slash"},
            {"ref": ""},
            {"is_tag": "yes"},
            {"options_raw": "[]"},
            {"options_raw": "{"},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(SystemExit):
                resolve(**overrides)

    def test_the_cli_writes_the_claim_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            env = {**os.environ, "GITHUB_OUTPUT": str(output), "REPOSITORY": "StreamScapeTV/example-app",
                   "REF": "develop", "IS_TAG": "false", "OPERATION": "build", "OPTIONS": "{}"}
            subprocess.run([sys.executable, str(SCRIPT), "--ecosystem", "xcode"], check=True, env=env,
                           capture_output=True, text=True)
            lines = dict(line.split("=", 1) for line in output.read_text().splitlines())
        self.assertEqual(set(lines), {"repository", "ref", "is_tag", "workflow_key", "test_profile", "inputs_json"})
        self.assertEqual(lines["workflow_key"], "validation.repository")


class HandOffWiringTests(unittest.TestCase):
    def test_entry_workflows_call_the_restored_dispatch_with_the_broker_inputs(self):
        for ecosystem in ("gradle", "xcode"):
            entry = workflow(f"ci-{ecosystem}.yml")
            self.assertEqual(list(entry["jobs"]), ["dispatch"])
            job = entry["jobs"]["dispatch"]
            self.assertEqual(job["uses"], "./.github/workflows/central-ci-dispatch.yml")
            self.assertEqual(job["with"]["ecosystem"], ecosystem)
            for name in ("request_id", "repository", "ref", "is_tag", "operation", "options"):
                self.assertEqual(job["with"][name], f"${{{{ inputs.{name} }}}}")
            self.assertEqual(job["secrets"], "inherit")

    def test_the_dispatch_derives_the_request_without_agent_state_and_routes_to_the_restored_workflows(self):
        dispatch = workflow("central-ci-dispatch.yml")
        on = dispatch.get("on") or dispatch[True]
        self.assertEqual(set(on), {"workflow_call"})
        claim = next(step for step in dispatch["jobs"]["request"]["steps"] if step.get("id") == "claim")
        self.assertEqual(claim["run"], 'python3 central-ci/scripts/ci/central_ci_request.py --ecosystem "${ECOSYSTEM}"')
        routes = {
            "repository": "./.github/workflows/repository-plan.yml",
            "repository_release": "./.github/workflows/repository-plan.yml",
            "apple_release": "./.github/workflows/apple.yml",
            "library_package_release": "./.github/workflows/library-package-release.yml",
            "android_release": "./.github/workflows/android.yml",
        }
        for job, uses in routes.items():
            self.assertEqual(dispatch["jobs"][job]["uses"], uses, job)
            self.assertEqual(dispatch["jobs"][job]["with"]["request_id"], "${{ inputs.request_id }}", job)

    def test_restored_workflows_keep_no_agent_state_call(self):
        for name in RESTORED:
            text = (WORKFLOWS / name).read_text(encoding="utf-8")
            for forbidden in ("actions/agent-state", "claim_ci_run", "get_project_state", "transition_ci_run",
                              "resolve_repository_ci_host_class", "AGENT_STATE_SUPABASE", "agent_api", "inputs.ci_run_id",
                              "trusted_capability_ci_run_id", "GOOGLE_DRIVE"):
                self.assertNotIn(forbidden, text, f"{name}: {forbidden}")

    def test_nested_calls_pass_only_declared_inputs(self):
        for name in RESTORED + ("ci-gradle.yml", "ci-xcode.yml"):
            for job_name, job in workflow(name)["jobs"].items():
                uses = job.get("uses", "")
                if not uses.startswith("./"):
                    continue
                callee = yaml.safe_load((ROOT / uses[2:]).read_text(encoding="utf-8"))
                declared = set((callee.get("on") or callee[True])["workflow_call"].get("inputs") or {})
                self.assertFalse(set(job.get("with") or {}) - declared, f"{name}:{job_name}")

    def test_inventory_lists_every_workflow_and_helper(self):
        inventory = yaml.safe_load((ROOT / "INVENTORY.yaml").read_text(encoding="utf-8"))
        listed = {path for section in ("workflows", "actions", "scripts", "contracts")
                  for path in inventory[section].values()}
        for path in [*sorted(WORKFLOWS.glob("*.yml")), *sorted((ROOT / "scripts/ci").glob("*.py"))]:
            self.assertIn(path.relative_to(ROOT).as_posix(), listed)
        for path in listed:
            self.assertTrue((ROOT / path).is_file(), path)

    def test_older_quality_entry_uploads_nothing(self):
        # ASS#829: the older quality operation writes its report only; Agent State records quality runs from the
        # convention quality stage (quality_runs.py send, ci-workflows #1334) and the old agent_api schema is dropped.
        repository = workflow("repository.yml")
        self.assertNotIn("upload_quality", repository["jobs"])
        self.assertNotIn("quality_report.py upload", (WORKFLOWS / "repository.yml").read_text(encoding="utf-8"))

    def test_private_infrastructure_is_granted_as_before_without_agent_state(self):
        repository = workflow("repository.yml")
        step = next(s for s in repository["jobs"]["execute"]["steps"] if s.get("id") == "capabilities")
        script = step["run"]
        self.assertIn('enabled = {"private_network", "github_git", "registry_netrc", "gradle_maven"}', script)
        self.assertIn('if stages & {"test", "ui-test"} and parent != "library-package":', script)
        for off in ("backup_s3_read", "protected_deployed_conformance", "apple_physical_device"):
            self.assertNotIn(f'enabled.add("{off}")', script)


if __name__ == "__main__":
    unittest.main()
