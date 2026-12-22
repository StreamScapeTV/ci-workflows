# LEGACY_MIGRATION_RESIDUE: the release route of each consumer repository is the restored pre-20 Nov routing (AS#1225).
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
QUALITY_UPLOAD_SECRETS = {"AGENT_STATE_SUPABASE_URL": "AGENT_STATE_SUPABASE_URL",
                          "AGENT_STATE_SUPABASE_SECRET_KEY": "AGENT_STATE_SUPABASE_SECRET_KEY"}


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
    def test_directus_signing_secrets_are_isolated_and_redacted(self):
        document = workflow("android.yml")
        text = (WORKFLOWS / "android.yml").read_text()
        declared = document["on"]["workflow_call"]["secrets"]
        for key in ("ANDROID_PLAY_UPLOAD_KEYSTORE_BASE64", "ANDROID_PLAY_UPLOAD_KEYSTORE_PASSWORD",
                    "ANDROID_PLAY_UPLOAD_KEY_ALIAS", "ANDROID_PLAY_UPLOAD_KEY_PASSWORD"):
            self.assertIn("DIRECTUS_" + key, declared)
            selector = "secrets[inputs.repository == 'StreamScapeTV/directus-front' && 'DIRECTUS_" + key + "' || '" + key + "']"
            self.assertIn(selector, text)
            redaction = next(line for line in text.splitlines() if "CI_SECRET_" + key + ":" in line)
            self.assertIn(selector, redaction)


    def test_directus_google_services_config_is_scoped_materialised_and_redacted(self):
        document = workflow("android.yml")
        name = "DIRECTUS_ANDROID_GOOGLE_SERVICES_JSON_BASE64"
        self.assertIn(name, document["on"]["workflow_call"]["secrets"])
        scoped = "inputs.repository == 'StreamScapeTV/directus-front' && secrets." + name + " || ''"
        steps = {step.get("id"): step for job in document["jobs"].values() for step in job.get("steps", [])}
        prepare = steps["play_prepare"]
        self.assertIn(scoped, prepare["env"]["ANDROID_GOOGLE_SERVICES_JSON_BASE64"])
        self.assertIn('google_services_path="${release_root}/google-services.json"', prepare["run"])
        self.assertIn("CI_ANDROID_PLAY_GOOGLE_SERVICES_PATH", steps["commands"]["env"])
        text = (WORKFLOWS / "android.yml").read_text()
        redaction = next(line for line in text.splitlines() if "CI_SECRET_" + name + ":" in line)
        self.assertIn(scoped, redaction)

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

    def test_a_release_takes_the_route_each_repository_had_and_no_inputs(self):
        routes = {
            "StreamScapeTV/iptv-android": ("gradle", "release.android", "play"),
            "StreamScapeTV/directus-front": ("xcode", "release.mobile", "internal"),
            "StreamScapeTV/iptv-apple": ("xcode", "release.apple", "testflight"),
            "StreamScapeTV/kubepilot": ("xcode", "release.apple", "testflight"),
            "StreamScapeTV/streamscape-media": ("xcode", "release.library-package", "publish"),
            "StreamScapeTV/example-service": ("gradle", "release.repository", "linux"),
            "StreamScapeTV/example-app": ("xcode", "release.repository", "macos"),
            "Other/iptv-apple": ("xcode", "release.repository", "macos"),
        }
        for repository, (ecosystem, workflow_key, profile) in routes.items():
            result = resolve(ecosystem=ecosystem, repository=repository, ref="1.2.3_45", is_tag="true",
                             operation="release", options_raw='{"release_kind":"publish"}')
            self.assertEqual((result["workflow_key"], result["test_profile"]), (workflow_key, profile), repository)
            self.assertEqual(result["inputs_json"], "{}")

    def test_only_a_push_relay_version_tag_of_directus_front_takes_the_component_route(self):
        def route(repository, ref):
            result = request.resolve(ecosystem="xcode", repository=repository, ref=ref, is_tag="true",
                                     operation="release", options_raw="{}")
            return result["workflow_key"], result["test_profile"]

        self.assertEqual(route("StreamScapeTV/directus-front", "push-relay-0.1.0"), ("release.oci-component", "push-relay"))
        for ref in ("1.4.0_57", "push-relay", "push-relay-0.1", "push-relay-0.1.0_2", "push-relay-0.1.0/x", "other-0.1.0"):
            self.assertEqual(route("StreamScapeTV/directus-front", ref), ("release.mobile", "internal"), ref)
        self.assertEqual(route("StreamScapeTV/iptv-apple", "push-relay-0.1.0"), ("release.apple", "testflight"))
        self.assertEqual(route("Elsewhere/directus-front", "push-relay-0.1.0")[0], "release.repository")
        with self.assertRaises(SystemExit):
            request.resolve(ecosystem="xcode", repository="StreamScapeTV/directus-front", ref="push-relay-0.1.0",
                            is_tag="false", operation="release", options_raw="{}")

    def test_the_component_route_pins_directory_tag_and_artifact(self):
        jobs = workflow("central-ci-dispatch.yml")["jobs"]
        job = jobs["push_relay_release"]
        self.assertEqual(job["uses"], "./.github/workflows/ci-oci-release-stage.yml")
        self.assertEqual(
            {key: job["with"][key] for key in ("source_subdir", "tag_prefix", "artifact")},
            {"source_subdir": "services/push-relay",
             "tag_prefix": "push-relay-", "artifact": "push-relay"})
        gate = jobs["push_relay_host"]["if"]
        self.assertIn("workflow_key == 'release.oci-component'", gate)
        self.assertIn("test_profile == 'push-relay'", gate)
        self.assertIn("push_relay_host", job["needs"])
        steps = workflow("ci-oci-release-stage.yml")["jobs"]["stage"]["steps"]
        names = [step["name"] for step in steps]
        guard = names.index("Require the tagged commit to be on main")
        self.assertLess(guard, names.index("Build images and charts (no registry credential)"))
        self.assertLess(guard, names.index("Publish immutable images and charts"))
        self.assertNotIn("FORGEJO", str(steps[guard]))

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
            # lint/build/test/ui-test run the convention (ci-ecosystem.yml); release and quality stay on the dispatch
            self.assertEqual(list(entry["jobs"]), ["ci", "dispatch", "prepare", "dispatch_prepared"])
            self.assertEqual(entry["jobs"]["ci"]["uses"], "./.github/workflows/ci-ecosystem.yml")
            self.assertIn("!contains(", entry["jobs"]["dispatch"]["if"])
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
            if name == "repository.yml":
                # ci-workflows #1291 (owner, 3 Dec 2026): the one Agent State call is the quality report upload,
                # exactly these two quality-gated secret expressions in the upload_quality job's upload step.
                for var, secret in QUALITY_UPLOAD_SECRETS.items():
                    expression = f"{var}: ${{{{ inputs.operation == 'quality' && secrets.{secret} || '' }}}}"
                    self.assertEqual(text.count(expression), 1, expression)
                    text = text.replace(expression, "")
                    declaration = f"      {secret}:\n        required: false\n"
                    self.assertEqual(text.count(declaration), 1)
                    self.assertEqual(workflow(name)["on"]["workflow_call"]["secrets"][secret], {"required": False})
                    text = text.replace(declaration, "")
                call = "python3 central-ci/scripts/ci/quality_report.py upload --report quality-report/report.json"
                self.assertEqual(text.count(call), 1)
                text = text.replace(call, "")
            for forbidden in ("actions/agent-state", "claim_ci_run", "get_project_state", "transition_ci_run",
                              "resolve_repository_ci_host_class", "AGENT_STATE_SUPABASE", "inputs.ci_run_id",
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

    def test_quality_upload_wiring(self):
        repository = workflow("repository.yml")
        jobs = repository["jobs"]
        # the analyzers (execute job) never see the Agent State access; no step of any other job does either
        for name, job in jobs.items():
            if name == "upload_quality":
                continue
            self.assertNotIn("AGENT_STATE_SUPABASE", yaml.safe_dump(job), name)
        job = jobs["upload_quality"]
        self.assertEqual(job["needs"], ["resolve_host", "execute"])
        self.assertIn("inputs.operation == 'quality'", job["if"])
        steps = {step["name"]: step for step in job["steps"]}
        upload = steps["Upload the quality report"]
        # the secrets are gated on quality, set only on the upload step, and that step runs only the upload command
        self.assertEqual(set(upload["env"]), set(QUALITY_UPLOAD_SECRETS))
        for var, secret in QUALITY_UPLOAD_SECRETS.items():
            self.assertEqual(upload["env"][var], f"${{{{ inputs.operation == 'quality' && secrets.{secret} || '' }}}}")
        self.assertEqual(upload["run"], "python3 central-ci/scripts/ci/quality_report.py upload --report quality-report/report.json")
        for name, step in steps.items():
            if step is not upload:
                self.assertNotIn("AGENT_STATE_SUPABASE", yaml.safe_dump(step), name)
        # a failed upload fails the stage: no continue-on-error on the job or the step, and no `|| true`
        self.assertNotIn("continue-on-error", job)
        self.assertNotIn("continue-on-error", upload)
        self.assertNotIn("||", upload["run"])
        # the upload runs after `execute` ended (a later job), and execute hands the report over as an artifact
        handoff = next(s for s in jobs["execute"]["steps"] if s.get("name") == "Hand the quality report to the upload job")
        self.assertEqual(handoff["if"], "${{ always() && inputs.operation == 'quality' }}")
        self.assertEqual(handoff["with"]["name"], steps["Download the quality report"]["with"]["name"])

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
