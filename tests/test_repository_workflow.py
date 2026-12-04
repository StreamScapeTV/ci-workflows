from pathlib import Path
from contextlib import contextmanager
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import unittest
import zipfile

import yaml


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/repository.yml"
DISPATCH = ROOT / ".github/workflows/central-ci-dispatch.yml"
INVENTORY = ROOT / "INVENTORY.yaml"
CONTRACT = ROOT / "contracts/repository-ci-v1.json"


class RepositoryWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        cls.dispatch = yaml.safe_load(DISPATCH.read_text(encoding="utf-8"))
        cls.workflow_text = WORKFLOW.read_text(encoding="utf-8")
        cls.dispatch_text = DISPATCH.read_text(encoding="utf-8")
        cls.contract = json.loads(CONTRACT.read_text(encoding="utf-8"))

    @property
    def steps_by_name(self):
        return {
            step.get("name"): step
            for step in self.workflow["jobs"]["execute"]["steps"]
            if step.get("name")
        }

    def bind_artifact_selection_digest(self, env: dict[str, str], github_output: Path) -> str:
        digests = [
            line.split("=", 1)[1]
            for line in github_output.read_text(encoding="utf-8").splitlines()
            if line.startswith("artifact_selection_sha256=")
        ]
        self.assertEqual(len(digests), 1)
        self.assertRegex(digests[0], r"^[0-9a-f]{64}$")
        env["ARTIFACT_SELECTION_SHA256"] = digests[0]
        return digests[0]

    @contextmanager
    def evidence_fixture(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()  # macOS TMPDIR /var is a symlink to /private/var; the workflow compares resolved roots
            (root / "logs").mkdir()
            (root / "artifacts").mkdir()
            (root / "central.log").write_text("source=test; repository exit=65\n")
            (root / "progress.txt").write_text("tests failed\n")
            (root / "logs/tool.log").write_text("native test failure diagnostic\n")
            (root / "github-output").write_text("")
            yield root, {
                **os.environ,
                "RUNNER_TEMP": str(root),
                "CI_LOG": str(root / "central.log"),
                "CI_LOG_DIR": str(root / "logs"),
                "CI_ARTIFACT_DIR": str(root / "artifacts"),
                "CI_PROGRESS_FILE": str(root / "progress.txt"),
                "GITHUB_OUTPUT": str(root / "github-output"),
                "EVIDENCE_SOURCE_SHA": "a" * 40,
                "EVIDENCE_EXECUTE_OUTCOME": "failure",
            }

    def execute_evidence_fixture(self, env, *, after_scrub=None):
        output = Path(env["GITHUB_OUTPUT"])
        output.write_text("")
        scrubbed = subprocess.run(
            ["bash", "-c", self.steps_by_name["Scrub configured CI secrets from private text evidence"]["run"]],
            cwd=ROOT, env=env, text=True, capture_output=True, check=False,
        )
        self.assertEqual(scrubbed.returncode, 0, scrubbed.stderr)
        self.bind_artifact_selection_digest(env, output)
        if after_scrub is not None:
            after_scrub()
        return subprocess.run(
            ["bash", "-c", self.steps_by_name["Package bounded repository CI evidence"]["run"]],
            cwd=ROOT, env=env, text=True, capture_output=True, check=False,
        )

    def run_repository_request(
        self,
        *,
        operation: str = "build",
        host_os: str = "linux",
        semantic=None,
        release_authorized: str = "false",
        source_is_tag: str = "false",
        caller_repository: str = "StreamScapeTV/ci-workflows",
        caller_ref: str = "refs/heads/main",
        lifecycle_ci_run_id: str = "",
        trusted_capability_ci_run_id: str = "",
        host_class: str = "macos-high-capacity",
        observed_source_sha: str = "a" * 40,
        normalized_inputs: dict | None = None,
    ):
        script = self.steps_by_name["Validate bounded repository operation"]["run"]
        raw = semantic if isinstance(semantic, str) else json.dumps(semantic or {})
        with tempfile.TemporaryDirectory() as td:
            output = Path(td) / "github-output"
            output.write_text("", encoding="utf-8")
            env = {
                **os.environ,
                "OPERATION": operation,
                "HOST_OS": host_os,
                "RAW_SEMANTIC_INPUTS": raw,
                "RELEASE_AUTHORIZED": release_authorized,
                "SOURCE_IS_TAG": source_is_tag,
                "LIFECYCLE_CI_RUN_ID": lifecycle_ci_run_id,
                "TRUSTED_CAPABILITY_CI_RUN_ID": trusted_capability_ci_run_id,
                "CALLER_REPOSITORY": caller_repository,
                "CALLER_REF": caller_ref,
                "CONTRACT": str(CONTRACT),
                "GITHUB_OUTPUT": str(output),
            }
            result = subprocess.run(
                ["bash", "-c", script],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            return result, output.read_text(encoding="utf-8")

    def run_dispatch_request(self, profile: str, inputs: dict):
        steps = self.dispatch["jobs"]["request"]["steps"]
        script = next(
            step["run"]
            for step in steps
            if step.get("name") == "Validate generic repository-owned CI request"
        )
        return subprocess.run(
            ["bash", "-c", script],
            cwd=ROOT,
            env={
                **os.environ,
                "TEST_PROFILE": profile,
                "INPUTS_JSON": json.dumps(inputs),
            },
            text=True,
            capture_output=True,
            check=False,
        )

    def run_capability_resolver(
        self,
        *,
        run_repository: str = "ExampleOrg/apple-application",
        source_repository: str | None = None,
        run_ref: str = "feature",
        source_ref: str | None = None,
        run_is_tag: bool = False,
        source_is_tag: str | None = None,
        operation: str = "build",
        host_os: str = "linux",
        run_profile: str | None = None,
        run_workflow: str = "validation.repository",
        project_state: dict | None = None,
        ci_run_id: str = "11111111-1111-4111-8111-111111111111",
        trusted_capability_ci_run_id: str = "",
        host_class: str = "macos-high-capacity",
        observed_source_sha: str = "a" * 40,
        normalized_inputs: dict | None = None,
    ):
        script = self.steps_by_name[
            "Resolve trusted private infrastructure capabilities"
        ]["run"]
        source_repository = source_repository or run_repository
        source_ref = source_ref or run_ref
        source_is_tag = source_is_tag or ("true" if run_is_tag else "false")
        run_profile = run_profile or operation
        if normalized_inputs is None:
            normalized_inputs = {"schemaVersion": 1, "inputs": {}}
        if project_state is None:
            project_state = {
                "repository_ci": {
                    "schemaVersion": 1,
                    "repository": run_repository,
                    "capabilities": ["private_network", "github_git"],
                }
            }

        claim_response = {
            "ok": True,
            "code": "ok",
            "replayed": True,
            "run": {
                "project_key": "private-project",
                "repository": run_repository,
                "ref": run_ref,
                "is_tag": run_is_tag,
                "workflow_key": run_workflow,
                "test_profile": run_profile,
            },
        }
        project_response = {
            "project_key": "private-project",
            "state": project_state,
            "review_policy": "independent_required",
            "review_policy_version": 1,
        }

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_bin = root / "bin"
            fake_bin.mkdir()
            curl = fake_bin / "curl"
            curl.write_text(
                "#!/usr/bin/env python3\n"
                "import json\n"
                "import sys\n"
                f"claim = {claim_response!r}\n"
                f"project = {project_response!r}\n"
                "url = sys.argv[-1]\n"
                "if url.endswith('/claim_ci_run'):\n"
                "    print(json.dumps(claim))\n"
                "elif url.endswith('/get_project_state'):\n"
                "    print(json.dumps(project))\n"
                "else:\n"
                "    raise SystemExit(97)\n",
                encoding="utf-8",
            )
            curl.chmod(0o755)
            output = root / "github-output"
            output.write_text("", encoding="utf-8")
            result = subprocess.run(
                ["bash", "-c", script],
                cwd=ROOT,
                env={
                    **os.environ,
                    "PATH": f"{fake_bin}:{os.environ['PATH']}",
                    "LIFECYCLE_CI_RUN_ID": ci_run_id,
                    "TRUSTED_CAPABILITY_CI_RUN_ID": trusted_capability_ci_run_id,
                    "SOURCE_REPOSITORY": source_repository,
                    "SOURCE_REF": source_ref,
                    "SOURCE_IS_TAG": source_is_tag,
                    "OPERATION": operation,
                    "HOST_OS": host_os,
                    "HOST_CLASS": host_class,
                    "OBSERVED_SOURCE_SHA": observed_source_sha,
                    "NORMALIZED_INPUTS": json.dumps(normalized_inputs, sort_keys=True, separators=(",", ":")),
                    "CONTRACT": str(CONTRACT),
                    "AGENT_STATE_SUPABASE_URL": "https://agent-state.invalid",
                    "AGENT_STATE_SUPABASE_SECRET_KEY": "fixture-secret",
                    "GITHUB_OUTPUT": str(output),
                },
                text=True,
                capture_output=True,
                check=False,
            )
            values = {}
            for line in output.read_text(encoding="utf-8").splitlines():
                key, value = line.split("=", 1)
                values[key] = value
            return result, values

    def test_lint_is_a_fixed_entrypoint_without_test_or_command_inputs(self) -> None:
        result, output = self.run_repository_request(operation="lint", semantic={"product_target": "app"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("entrypoint=.ci/lint.sh\n", output)
        accepted = self.run_dispatch_request("lint", {"host_os": "linux", "semantic_inputs": "{}"})
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        for semantic in ({"test_selectors": ["Suite/Test"]}, {"command": "echo unsafe"},
                         {"build_configuration": "release"}, {"ui_mode": "capture"}):
            result, _ = self.run_repository_request(operation="lint", semantic=semantic)
            self.assertNotEqual(result.returncode, 0)
            rejected = self.run_dispatch_request("lint", {"host_os": "linux", "semantic_inputs": json.dumps(semantic)})
            self.assertNotEqual(rejected.returncode, 0)

    def test_contract_documents_fixed_entrypoints_hosts_and_versioned_environment(self) -> None:
        self.assertEqual(self.contract["schemaVersion"], 1)
        adoption = self.contract["adoption"]
        self.assertEqual(
            adoption["fixedEntrypoints"],
            {
                "lint": ".ci/lint.sh",
                "quality": "central:quality_report",
                "build": ".ci/build.sh",
                "test": ".ci/test.sh",
                "full": ".ci/test-full.sh",
                "ui-test": ".ci/test-ui.sh",
                "device-test": ".ci/device-test.sh",
                "release": ".ci/release.sh",
            },
        )
        self.assertEqual(
            adoption["hostExecution"],
            {
                "linux": {"defaultHostClass": "linux-hosted"},
                "macos": {"defaultHostClass": "macos-hosted"},
            },
        )
        self.assertEqual(
            list(adoption["hostClasses"]),
            ["linux-hosted", "linux-high-capacity", "macos-hosted", "macos-high-capacity"],
        )
        self.assertIn("CI_HOST_OS", adoption["scriptEnvironment"])
        self.assertIn("CI_HOST_CLASS", adoption["scriptEnvironment"])
        self.assertIn("CI_OPERATION", adoption["scriptEnvironment"])
        self.assertIn("CI_INPUTS_JSON", adoption["scriptEnvironment"])
        self.assertIn("CI_PROTECTED_DEPLOYED_CONFORMANCE", adoption["scriptEnvironment"])
        for name in (
            "CI_BACKUP_S3_ENDPOINT",
            "CI_BACKUP_S3_BUCKET",
            "CI_BACKUP_S3_REGION",
            "CI_BACKUP_S3_ACCESS_KEY_ID",
            "CI_BACKUP_S3_SECRET_ACCESS_KEY",
        ):
            self.assertIn(name, adoption["scriptEnvironment"])
        self.assertIn("CI_DEVICE_CONTEXT_FILE", adoption["scriptEnvironment"])
        self.assertGreaterEqual(len(adoption["adoptionSteps"]), 5)
        self.assertIn("raw_argv", adoption["forbiddenCallerSurface"])
        self.assertIn("runner_label", adoption["forbiddenCallerSurface"])
        self.assertIn(
            "trusted private Agent State configuration",
            adoption["adoptionSteps"][-1],
        )
        self.assertEqual(
            self.contract["migrationLedger"]["source"],
            "Agent State ci-workflows project configuration",
        )
        self.assertEqual(
            self.contract["migrationLedger"]["projectStateKey"],
            "repository_ci_migration_v1",
        )

    def test_fixed_entrypoints_are_the_only_executable_mapping(self) -> None:
        request = self.steps_by_name["Validate bounded repository operation"]["run"]
        for mapping in (
            "build) entrypoint=.ci/build.sh",
            "test) entrypoint=.ci/test.sh",
            "full) entrypoint=.ci/test-full.sh",
            "ui-test) entrypoint=.ci/test-ui.sh",
            "device-test) entrypoint=.ci/device-test.sh",
            "entrypoint=.ci/release.sh",
        ):
            self.assertIn(mapping, request)

        execute = self.steps_by_name["Execute fixed repository-owned entrypoint"]["run"]
        self.assertIn('"./${ENTRYPOINT}"', execute)
        self.assertNotIn("args=(", execute)
        self.assertNotIn("${args[@]}", execute)
        self.assertNotIn("--platform", execute)
        self.assertIn('export CI_HOST_OS="${HOST_OS}"', execute)
        self.assertIn('export CI_HOST_CLASS="${HOST_CLASS}"', execute)
        self.assertIn('export CI_OPERATION="${OPERATION}"', execute)
        self.assertIn('export CI_INPUTS_JSON="${NORMALIZED_INPUTS}"', execute)
        for product_command in (
            "xcodebuild",
            "gradlew",
            "./gradlew",
            "pytest",
            "mvn ",
            "swift test",
            ".xcworkspace",
            ".xcodeproj",
        ):
            self.assertNotIn(product_command, execute)

    def test_repository_request_validator_normalizes_bounded_semantics(self) -> None:
        valid, output = self.run_repository_request(
            operation="test",
            host_os="macos",
            semantic={
                "product_target": "ios",
                "test_selectors": ["Suite/Test", "Suite.Other/test_case"],
            },
        )
        self.assertEqual(valid.returncode, 0, valid.stderr)
        self.assertIn("entrypoint=.ci/test.sh\n", output)
        normalized_line = next(
            line for line in output.splitlines() if line.startswith("semantic_inputs_json=")
        )
        normalized = json.loads(normalized_line.split("=", 1)[1])
        self.assertEqual(normalized["schemaVersion"], 1)
        self.assertEqual(normalized["inputs"]["product_target"], "ios")
        self.assertEqual(
            normalized["inputs"]["test_selectors"],
            ["Suite/Test", "Suite.Other/test_case"],
        )

        for operation in ("build", "test", "full"):
            result, operation_output = self.run_repository_request(
                operation=operation,
                host_os="macos",
                semantic={
                    "product_target": "ios",
                    "build_configuration": "release",
                    **({"test_selectors": ["Suite/Test"]} if operation == "test" else {}),
                },
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            normalized_line = next(
                line
                for line in operation_output.splitlines()
                if line.startswith("semantic_inputs_json=")
            )
            operation_inputs = json.loads(normalized_line.split("=", 1)[1])["inputs"]
            self.assertEqual(operation_inputs["build_configuration"], "release")
            self.assertEqual(operation_inputs["product_target"], "ios")

        rejected_configuration, _ = self.run_repository_request(
            operation="build",
            host_os="macos",
            semantic={"product_target": "ios", "build_configuration": "Release"},
        )
        self.assertNotEqual(rejected_configuration.returncode, 0)
        self.assertIn("outside the reviewed enum", rejected_configuration.stderr)

        ui_configuration, _ = self.run_repository_request(
            operation="ui-test",
            host_os="macos",
            semantic={
                "product_target": "ios",
                "ui_mode": "smoke",
                "build_configuration": "release",
            },
        )
        self.assertNotEqual(ui_configuration.returncode, 0)
        self.assertIn("unknown field", ui_configuration.stderr)

        ui, _ = self.run_repository_request(
            operation="ui-test",
            host_os="macos",
            semantic={"product_target": "tvos", "ui_mode": "full-ordinary"},
        )
        self.assertEqual(ui.returncode, 0, ui.stderr)

        ui_custom, ui_custom_output = self.run_repository_request(
            operation="ui-test",
            host_os="macos",
            semantic={
                "product_target": "ios",
                "test_selectors": [
                    "AppUITests/NavigationRegression/testCredentialFreeRoute",
                    "AppUITests/LaunchSmoke/testSignedOutRoot",
                ],
            },
        )
        self.assertEqual(ui_custom.returncode, 0, ui_custom.stderr)
        ui_inputs = json.loads(
            next(
                line
                for line in ui_custom_output.splitlines()
                if line.startswith("semantic_inputs_json=")
            ).split("=", 1)[1]
        )["inputs"]
        self.assertEqual(
            ui_inputs["test_selectors"],
            [
                "AppUITests/NavigationRegression/testCredentialFreeRoute",
                "AppUITests/LaunchSmoke/testSignedOutRoot",
            ],
        )

        for semantic, message in (
            ({"unknown": "value"}, "unknown field"),
            ({"product_target": "../escape"}, "outside the reviewed bound"),
            ({"test_selectors": ["-only-testing:Injected"]}, "contains a leading-dash item"),
        ):
            result, _ = self.run_repository_request(
                operation="build" if "test_selectors" not in semantic else "test",
                semantic=semantic,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(message, result.stderr)

        duplicate, _ = self.run_repository_request(
            semantic='{"product_target":"ios","product_target":"tvos"}'
        )
        self.assertNotEqual(duplicate.returncode, 0)
        self.assertIn("unambiguous JSON object", duplicate.stderr)

        oversized, _ = self.run_repository_request(semantic="x" * 2049)
        self.assertNotEqual(oversized.returncode, 0)
        self.assertIn("exceeds the reviewed bound", oversized.stderr)

        device, device_output = self.run_repository_request(
            operation="device-test",
            host_os="macos",
            semantic={"device_platform": "ios", "test_selectors": ["physical-core"]},
        )
        self.assertEqual(device.returncode, 0, device.stderr)
        self.assertIn("entrypoint=.ci/device-test.sh\n", device_output)
        device_inputs = json.loads(
            next(line for line in device_output.splitlines() if line.startswith("semantic_inputs_json=")).split("=", 1)[1]
        )["inputs"]
        self.assertEqual(device_inputs, {"device_platform": "ios", "test_selectors": ["physical-core"]})

        missing_device_selector, _ = self.run_repository_request(
            operation="device-test", host_os="macos", semantic={"device_platform": "ios"}
        )
        self.assertNotEqual(missing_device_selector.returncode, 0)
        self.assertIn("omit a required field", missing_device_selector.stderr)

        wrong_device_platform, _ = self.run_repository_request(
            operation="device-test", host_os="macos", semantic={"device_platform": "tvos", "test_selectors": ["physical-core"]}
        )
        self.assertNotEqual(wrong_device_platform.returncode, 0)
        self.assertIn("outside the reviewed enum", wrong_device_platform.stderr)

        invalid_host, _ = self.run_repository_request(host_os="ios")
        self.assertNotEqual(invalid_host.returncode, 0)
        self.assertIn("host_os must be linux or macos", invalid_host.stderr)

    def test_ui_modes_are_repository_owned_and_passed_unchanged(self) -> None:
        for mode in ("screenshots", "account-smoke", "navigation", "smoke", "full-ordinary", "x" * 64):
            result, output = self.run_repository_request(
                operation="ui-test", host_os="macos",
                semantic={"product_target": "ios", "ui_mode": mode},
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            dispatched = self.run_dispatch_request("ui-test", {
                "host_os": "macos",
                "semantic_inputs": json.dumps({"product_target": "ios", "ui_mode": mode}),
            })
            self.assertEqual(dispatched.returncode, 0, dispatched.stderr)
            normalized = json.loads(next(
                line.split("=", 1)[1] for line in output.splitlines()
                if line.startswith("semantic_inputs_json=")
            ))
            self.assertEqual(normalized["inputs"]["ui_mode"], mode)
        for mode in (True, [], "", "x" * 65, "mode;command"):
            result, _ = self.run_repository_request(
                operation="ui-test", host_os="macos",
                semantic={"product_target": "ios", "ui_mode": mode},
            )
            self.assertNotEqual(result.returncode, 0, mode)
            dispatched = self.run_dispatch_request("ui-test", {
                "host_os": "macos",
                "semantic_inputs": json.dumps({"product_target": "ios", "ui_mode": mode}),
            })
            self.assertNotEqual(dispatched.returncode, 0, mode)

    def test_release_configuration_semantic_stays_generic_and_unsigned(self) -> None:
        fields = self.contract["semanticInputs"]["fields"]
        self.assertEqual(
            fields["build_configuration"],
            {"type": "enum", "values": ["debug", "release"]},
        )
        operations = self.contract["semanticInputs"]["operations"]
        for operation in ("build", "test", "full"):
            self.assertIn("build_configuration", operations[operation]["allowed"])
        self.assertIn("test_selectors", operations["ui-test"]["allowed"])
        self.assertNotIn("build_configuration", operations["ui-test"]["allowed"])
        self.assertNotIn("build_configuration", operations["release"]["allowed"])

        self.assertNotIn("release-build", self.workflow_text)
        self.assertNotIn("bootstrap-streamscape-media-binary.sh", self.workflow_text)
        self.assertNotIn("Vendor/StreamscapeMediaApple", self.workflow_text)

        execute = self.steps_by_name["Execute fixed repository-owned entrypoint"]["run"]
        self.assertIn('"./${ENTRYPOINT}"', execute)
        self.assertNotIn("--configuration", execute)
        self.assertNotIn("--platform", execute)
        self.assertNotIn("xcodebuild", execute)
        self.assertNotIn("CODE_SIGNING_ALLOWED", execute)
        self.assertNotIn("CODE_SIGNING_REQUIRED", execute)

    def test_release_contract_remains_separately_authorized_and_tag_bound(self) -> None:
        denied, _ = self.run_repository_request(
            operation="release",
            host_os="macos",
            semantic={"release_kind": "publish", "build_identity": "20260919.1"},
        )
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn("separately authorized Central caller", denied.stderr)

        docs = (ROOT / "docs/repository-ci.md").read_text(encoding="utf-8")
        self.assertIn("Credential presence during macOS validation", docs)
        self.assertIn("does not grant release or publication authority", docs)
        self.assertIn("Linux executions receive none of that secret material", docs)
        self.assertNotIn("Validation and non-macOS release operations receive none", docs)

        allowed, output = self.run_repository_request(
            operation="release",
            host_os="macos",
            semantic={"release_kind": "publish", "build_identity": "20260919.1"},
            release_authorized="true",
            source_is_tag="true",
        )
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        self.assertIn("entrypoint=.ci/release.sh", output)

        missing, _ = self.run_repository_request(
            operation="release",
            host_os="macos",
            semantic={"release_kind": "publish"},
            release_authorized="true",
            source_is_tag="true",
        )
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("omit a required field", missing.stderr)

    def test_mixed_native_selector_list_survives_dispatch_and_normalization(self):
        selectors = ["example.WholeSuite", "example.SharedSuite#firstMethod",
                     "example.SharedSuite#secondMethod", "example.OtherSuite#thirdMethod",
                     "SwiftTests/FeatureTests/testCase"]
        # Central transports native syntax as data; repositories own framework parsing.
        for target, host in (("instrumentation", "linux"), ("jvm", "linux"), ("ios", "macos")):
            semantic = {"product_target": target, "test_selectors": selectors}
            dispatched = self.run_dispatch_request("test", {"host_os": host,
                "semantic_inputs": json.dumps(semantic)})
            self.assertEqual(dispatched.returncode, 0, dispatched.stderr)
            result, output = self.run_repository_request(operation="test", host_os=host, semantic=semantic)
            self.assertEqual(result.returncode, 0, result.stderr)
            normalized = json.loads(next(line.split("=", 1)[1] for line in output.splitlines()
                if line.startswith("semantic_inputs_json=")))
            self.assertEqual(normalized["inputs"]["test_selectors"], selectors)

    def test_dispatch_validates_scalar_transport_and_nested_semantic_json(self) -> None:
        valid = self.run_dispatch_request(
            "test",
            {
                "host_os": "linux",
                "semantic_inputs": json.dumps(
                    {
                        "product_target": "jvm",
                        "test_selectors": ["pkg.Test/test_case"],
                    }
                ),
            },
        )
        self.assertEqual(valid.returncode, 0, valid.stderr)

        no_semantics = self.run_dispatch_request("full", {"host_os": "macos"})
        self.assertEqual(no_semantics.returncode, 0, no_semantics.stderr)

        ui_custom = self.run_dispatch_request(
            "ui-test",
            {
                "host_os": "macos",
                "semantic_inputs": json.dumps(
                    {
                        "product_target": "ios",
                        "test_selectors": ["AppUITests/NavigationRegression/testCredentialFreeRoute"],
                    }
                ),
            },
        )
        self.assertEqual(ui_custom.returncode, 0, ui_custom.stderr)

        ui_injected = self.run_dispatch_request(
            "ui-test",
            {
                "host_os": "macos",
                "semantic_inputs": json.dumps({"test_selectors": ["-only-testing:Injected"]}),
            },
        )
        self.assertNotEqual(ui_injected.returncode, 0)
        self.assertIn("invalid selector", ui_injected.stderr)

        physical = self.run_dispatch_request(
            "device-test",
            {
                "host_os": "macos",
                "semantic_inputs": json.dumps({"device_platform": "ios", "test_selectors": ["physical-core"]}),
            },
        )
        self.assertEqual(physical.returncode, 0, physical.stderr)
        physical_linux = self.run_dispatch_request(
            "device-test",
            {
                "host_os": "linux",
                "semantic_inputs": json.dumps({"device_platform": "ios", "test_selectors": ["physical-core"]}),
            },
        )
        self.assertNotEqual(physical_linux.returncode, 0)
        self.assertIn("device-test requires host_os=macos", physical_linux.stderr)

        provider_operation_id = "provider_" + ("a" * 32)
        replay_cases = (
            (
                "build",
                {
                    "host_os": "linux",
                    "semantic_inputs": json.dumps({"product_target": "jvm"}),
                    "provider_operation_id": provider_operation_id,
                },
            ),
            (
                "test",
                {
                    "host_os": "linux",
                    "semantic_inputs": json.dumps(
                        {"test_selectors": ["pkg.Test/test_case"]}
                    ),
                    "provider_operation_id": provider_operation_id,
                },
            ),
            (
                "full",
                {
                    "host_os": "macos",
                    "provider_operation_id": provider_operation_id,
                },
            ),
            (
                "ui-test",
                {
                    "host_os": "macos",
                    "semantic_inputs": json.dumps({"ui_mode": "smoke"}),
                    "provider_operation_id": provider_operation_id,
                },
            ),
        )
        for profile, inputs in replay_cases:
            with self.subTest(profile=profile):
                replay_metadata = self.run_dispatch_request(profile, inputs)
                self.assertEqual(
                    replay_metadata.returncode,
                    0,
                    replay_metadata.stderr,
                )

        duplicate = self.run_dispatch_request(
            "build",
            {
                "host_os": "linux",
                "semantic_inputs": '{"product_target":"linux","product_target":"macos"}',
            },
        )
        self.assertNotEqual(duplicate.returncode, 0)
        self.assertIn("unambiguous JSON object", duplicate.stderr)

        cases = (
            ({"platform": "linux"}, "accepts only host_os and semantic_inputs"),
            (
                {
                    "host_os": "linux",
                    "provider_operation_id": "provider_" + ("A" * 32),
                },
                "provider_operation_id must match provider_<32 lowercase hex>",
            ),
            (
                {
                    "host_os": "linux",
                    "provider_operation_id": "provider_" + ("a" * 32),
                    "trace_id": "not-a-reviewed-metadata-field",
                },
                "accepts only host_os and semantic_inputs",
            ),
            ({"host_os": "ios"}, "host_os must be linux or macos"),
            (
                {"host_os": "linux", "semantic_inputs": json.dumps({"unknown": "x"})},
                "unknown field",
            ),
            (
                {"host_os": "linux", "semantic_inputs": "x" * 2049},
                "bounded JSON string",
            ),
            (
                {
                    "host_os": "linux",
                    "semantic_inputs": json.dumps(
                        {"test_selectors": ["-danger"]}
                    ),
                },
                "invalid selector",
            ),
        )
        for inputs, message in cases:
            result = self.run_dispatch_request("test", inputs)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(message, result.stderr)

    def test_source_ref_namespace_is_exact_for_same_named_branch_and_tag(self) -> None:
        resolver = self.steps_by_name["Resolve exact repository source ref"]
        checkout = self.steps_by_name["Check out exact repository source"]
        self.assertEqual(
            checkout["with"]["ref"],
            "${{ steps.source_ref.outputs.full_ref }}",
        )
        script = resolver["run"]
        self.assertIn("false) namespace=refs/heads", script)
        self.assertIn("true) namespace=refs/tags", script)
        self.assertIn('git check-ref-format "${full_ref}"', script)

        def resolve(is_tag: str, ref: str):
            with tempfile.TemporaryDirectory() as td:
                output = Path(td) / "github-output"
                output.write_text("", encoding="utf-8")
                result = subprocess.run(
                    ["bash", "-c", script],
                    cwd=ROOT,
                    env={
                        **os.environ,
                        "REQUESTED_REF": ref,
                        "REQUESTED_IS_TAG": is_tag,
                        "GITHUB_OUTPUT": str(output),
                    },
                    text=True,
                    capture_output=True,
                    check=False,
                )
                return result, output.read_text(encoding="utf-8")

        branch, branch_output = resolve("false", "same-name")
        tag, tag_output = resolve("true", "same-name")
        self.assertEqual(branch.returncode, 0, branch.stderr)
        self.assertEqual(tag.returncode, 0, tag.stderr)
        self.assertEqual(branch_output, "full_ref=refs/heads/same-name\n")
        self.assertEqual(tag_output, "full_ref=refs/tags/same-name\n")
        self.assertNotEqual(branch_output, tag_output)

        invalid, _ = resolve("false", "bad..ref")
        self.assertNotEqual(invalid.returncode, 0)

    def test_entrypoint_is_tracked_regular_executable_and_cannot_escape_checkout(self) -> None:
        script = self.steps_by_name[
            "Verify exact source and fixed tracked entrypoint"
        ]["run"]
        self.assertIn("git -C source ls-files --error-unmatch", script)
        self.assertIn('test "${mode}" = 100755', script)
        self.assertIn(
            'test -f "${path}" && test ! -L "${path}" && test -x "${path}"',
            script,
        )
        self.assertIn("Path(sys.argv[1]).resolve(strict=True)", script)
        self.assertIn("os.path.commonpath", script)
        self.assertIn("fixed repository entrypoint escapes the exact checkout", script)
        self.assertIn(
            'test -z "$(git -C source status --porcelain --untracked-files=all)"',
            script,
        )

    def test_linux_gradle_cache_is_target_branch_only_split_and_secret_safe(self) -> None:
        steps = self.workflow["jobs"]["execute"]["steps"]
        by_name = {step.get("name"): step for step in steps if step.get("name")}
        names = [step.get("name") for step in steps]

        expected_order = (
            "Configure ephemeral generic package-manager authentication",
            "Resolve the cache target branch",
            "Resolve bounded Gradle cache identity",
            "Restore Gradle dependency cache",
            "Restore Gradle build-output cache",
            "Record bounded Gradle cache restoration",
            "Set up JDK 25 for Gradle",
            "Execute fixed repository-owned entrypoint",
            "Prepare bounded Gradle cache save",
            "Save Gradle dependency cache",
            "Save Gradle build-output cache",
            "Cleanup ephemeral registry and repository evidence",
        )
        positions = [names.index(name) for name in expected_order]
        self.assertEqual(positions, sorted(positions))

        identity = by_name["Resolve bounded Gradle cache identity"]
        self.assertIn('contains(fromJSON(\'["lint","build","test","full","ui-test","quality"]\'), inputs.operation)', identity["if"])
        self.assertIn("needs.resolve_host.outputs.host_os == 'linux'", identity["if"])
        self.assertIn("steps.capabilities.outputs.gradle_maven == 'true'", identity["if"])
        self.assertEqual(
            identity["env"]["OBSERVED_SOURCE_SHA"],
            "${{ steps.source_identity.outputs.source_sha }}",
        )
        self.assertEqual(identity["env"]["SOURCE_REPOSITORY"], "${{ inputs.repository }}")
        identity_script = identity["run"]
        for token in (
            'relative.startswith("gradle/")',
            'relative.endswith((".gradle", ".gradle.kts"))',
            '{"buildSrc", "build-logic"}',
            '"gradle/wrapper/gradle-wrapper.properties" not in selected',
            "reviewed 512-file limit",
            "exceeds 1 MiB",
            "reviewed 8 MiB total",
            'hashlib.sha256(b"repository-gradle-v3\\0")',
            'output.write(f"deps_key={namespace}deps-{fingerprint}\\n")',
            'output.write(f"outputs_key={namespace}outputs-{fingerprint}-{source_sha}\\n")',
            'environ.get("TARGET_SAVE_REF") == "true"',
        ):
            self.assertIn(token, identity_script)
        self.assertEqual(identity["env"]["TARGET_BRANCH"], "${{ steps.cache_target.outputs.target_branch }}")
        self.assertEqual(identity["env"]["TARGET_SAVE_REF"], "${{ steps.cache_target.outputs.save_ref }}")
        self.assertNotIn("SOURCE_REF", identity["env"])
        for forbidden in ("semantic_inputs_json", "NORMALIZED_INPUTS"):
            self.assertNotIn(forbidden, identity_script)

        # ci-workflows #1219: a dependency group keyed by the fingerprint and a build-output group keyed by commit.
        home = "${{ steps.registry_auth.outputs.auth_home }}/.gradle/"
        deps = by_name["Restore Gradle dependency cache"]
        outputs = by_name["Restore Gradle build-output cache"]
        for restore in (deps, outputs):
            self.assertEqual(restore["uses"], "actions/cache/restore@v4")
            self.assertIn("steps.gradle_cache_identity.outputs.enabled == 'true'", restore["if"])
            for forbidden in ("gradle.properties", ".netrc", "source/build", "REGISTRY_READ_TOKEN"):
                self.assertNotIn(forbidden, restore["with"]["path"])
        self.assertEqual(deps["with"]["key"], "${{ steps.gradle_cache_identity.outputs.deps_key }}")
        self.assertEqual(deps["with"]["restore-keys"], "${{ steps.gradle_cache_identity.outputs.deps_restore_key }}")
        self.assertEqual(deps["with"]["path"].strip().splitlines(), [
            home + "caches/modules-2",
            home + "caches/transforms-*",
            home + "caches/jars-*",
            home + "caches/[0-9]*",
            home + "wrapper/dists",
        ])
        self.assertEqual(outputs["with"]["key"], "${{ steps.gradle_cache_identity.outputs.outputs_key }}")
        self.assertEqual(outputs["with"]["restore-keys"], "${{ steps.gradle_cache_identity.outputs.outputs_restore_keys }}")
        self.assertEqual(outputs["with"]["path"].strip().splitlines(), [home + "caches/build-cache-1"])

        record = by_name["Record bounded Gradle cache restoration"]
        self.assertEqual(record["env"]["GRADLE_DEPS_HIT"], "${{ steps.gradle_deps_restore.outputs.cache-hit }}")
        self.assertEqual(record["env"]["GRADLE_OUTPUTS_HIT"], "${{ steps.gradle_outputs_restore.outputs.cache-hit }}")
        self.assertIn("deps_cache_hit=%s", record["run"])
        self.assertIn("outputs_matched_key=%s", record["run"])
        self.assertIn("fingerprint=%s", record["run"])

        prepare = by_name["Prepare bounded Gradle cache save"]
        self.assertIn("steps.gradle_cache_identity.outputs.save_ref == 'true'", prepare["if"])
        # ci-workflows #1219: both groups save only after a successful target-branch run; the dependency key once.
        self.assertIn("steps.execute_contract.outcome == 'success'", prepare["if"])
        self.assertNotIn("failure", prepare["if"])
        self.assertEqual(prepare["env"]["SAVE_DEPS"], "${{ steps.gradle_deps_restore.outputs.cache-hit != 'true' }}")
        self.assertEqual(prepare["env"]["SAVE_OUTPUTS"], "${{ steps.gradle_outputs_restore.outputs.cache-hit != 'true' }}")
        self.assertEqual(prepare["env"]["CACHE_SECRET_REGISTRY_READ_TOKEN"], "${{ secrets.REGISTRY_READ_TOKEN }}")
        prepare_script = prepare["run"]
        for token in (
            '"cache exceeds the reviewed 400000-file limit"',
            '"cache exceeds the reviewed 4 GiB limit"',
            '"caches/build-cache-1"',
            '"wrapper/dists"',
            '"cache contains a configured credential value"',
            'path.name.endswith(".lock")',
            'path.name == "gc.properties"',
            'values[f"{group}_save_allowed"]',
        ):
            self.assertIn(token, prepare_script)

        for group, restore in (("deps", deps), ("outputs", outputs)):
            save = by_name["Save Gradle dependency cache" if group == "deps" else "Save Gradle build-output cache"]
            self.assertEqual(save["uses"], "actions/cache/save@v4")
            self.assertEqual(save["with"]["key"], restore["with"]["key"])
            self.assertEqual(save["with"]["path"], restore["with"]["path"])
            self.assertIn(f"steps.gradle_cache_save_prepare.outputs.{group}_save_allowed == 'true'", save["if"])
            self.assertIn("always()", save["if"])

        java = by_name["Set up JDK 25 for Gradle"]
        self.assertTrue(java["uses"].startswith("actions/setup-java@"))
        self.assertEqual(java["with"], {"distribution": "temurin", "java-version": "25"})

        cleanup = by_name["Cleanup ephemeral registry and repository evidence"]["run"]
        self.assertIn('"${RUNNER_TEMP}/central-registry-auth"', cleanup)

    def test_gradle_cache_identity_tracks_build_inputs_not_product_source(self) -> None:
        identity = self.steps_by_name["Resolve bounded Gradle cache identity"]
        script = identity["run"]

        with tempfile.TemporaryDirectory() as td:
            workspace = Path(td)
            source = workspace / "source"
            auth_home = workspace / "auth-home"
            (source / "gradle/wrapper").mkdir(parents=True)
            (source / "gradle/libs.versions.toml").write_text("kotlin = '2.2.0'\n", encoding="utf-8")
            (source / "gradle/wrapper/gradle-wrapper.properties").write_text(
                "distributionUrl=https://services.gradle.org/distributions/gradle-9.0-bin.zip\n",
                encoding="utf-8",
            )
            (source / "build.gradle.kts").write_text("plugins {}\n", encoding="utf-8")
            (source / "gradle.lockfile").write_text("example:library:1.0=runtimeClasspath\n", encoding="utf-8")
            (source / ".ci").mkdir()
            (source / ".ci/test.sh").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
            (source / "scripts/ci").mkdir(parents=True)
            (source / "scripts/ci/run-android-gradle.sh").write_text(
                "#!/usr/bin/env bash\nexit 0\n", encoding="utf-8"
            )
            (source / "src").mkdir()
            (source / "src/Main.kt").write_text("fun main() = Unit\n", encoding="utf-8")
            (auth_home / ".gradle").mkdir(parents=True)
            (auth_home / ".gradle/gradle.properties").write_text("credential-fixture\n", encoding="utf-8")
            subprocess.run(["git", "init", "-q"], cwd=source, check=True)
            subprocess.run(["git", "add", "."], cwd=source, check=True)

            def invoke(
                source_sha: str,
                *,
                repository: str = "ExampleOrg/android-application",
                target: str = "develop",
                target_save_ref: str = "true",
                lane: str = "all",
                operation: str = "build",
            ) -> dict[str, str]:
                output = workspace / "github-output"
                output.write_text("", encoding="utf-8")
                result = subprocess.run(
                    ["bash", "-c", script],
                    cwd=ROOT,
                    env={
                        **os.environ,
                        "AUTH_HOME": str(auth_home),
                        "OBSERVED_SOURCE_SHA": source_sha,
                        "SOURCE_REPOSITORY": repository,
                        "TARGET_BRANCH": target,
                        "TARGET_SAVE_REF": target_save_ref,
                        "LANE": lane,
                        "OPERATION": operation,
                        "GITHUB_WORKSPACE": str(workspace),
                        "GITHUB_OUTPUT": str(output),
                        "RUNNER_OS": "Linux",
                        "RUNNER_ARCH": "X64",
                    },
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                values: dict[str, str] = {}
                lines = iter(output.read_text(encoding="utf-8").splitlines())
                for line in lines:
                    if "<<" in line and "=" not in line:
                        name, _, marker = line.partition("<<")
                        collected = []
                        for item in lines:
                            if item == marker:
                                break
                            collected.append(item)
                        values[name] = "\n".join(collected)
                    else:
                        name, _, value = line.partition("=")
                        values[name] = value
                return values

            baseline = invoke("a" * 40)
            namespace = "repository-gradle-v3-Linux-X64-ExampleOrg-android-application-develop-"
            fingerprint = baseline["fingerprint"]
            self.assertEqual(baseline["enabled"], "true")
            # ci-workflows #1219: no date in any key; dependencies by fingerprint, outputs by target commit.
            self.assertEqual(baseline["deps_key"], f"{namespace}deps-{fingerprint}")
            self.assertEqual(baseline["deps_restore_key"], f"{namespace}deps-")
            self.assertEqual(baseline["outputs_key"], f"{namespace}outputs-{fingerprint}-{'a' * 40}")
            self.assertEqual(
                baseline["outputs_restore_keys"].split("\n"),
                [f"{namespace}outputs-{fingerprint}-", f"{namespace}outputs-"],
            )
            self.assertEqual(baseline["save_ref"], "true")
            (source / "src/Main.kt").write_text('fun main() = println("changed")\n', encoding="utf-8")
            source_only = invoke("b" * 40)
            # A second target-branch commit with the same dependency files: same dependency key (saved once),
            # a new output key.
            self.assertEqual(source_only["fingerprint"], fingerprint)
            self.assertEqual(source_only["deps_key"], baseline["deps_key"])
            self.assertEqual(source_only["outputs_restore_keys"], baseline["outputs_restore_keys"])
            self.assertNotEqual(source_only["outputs_key"], baseline["outputs_key"])

            # Only a target-branch run saves (step cache_target); other refs restore the same namespace.
            feature = invoke("b" * 40, target_save_ref="false")
            self.assertEqual(feature["save_ref"], "false")
            self.assertEqual(feature["deps_key"], baseline["deps_key"])
            self.assertEqual(feature["outputs_restore_keys"], baseline["outputs_restore_keys"])
            self.assertEqual(invoke("b" * 40, lane="lint")["save_ref"], "false")
            self.assertEqual(invoke("b" * 40, operation="lint")["save_ref"], "false")
            # The target branch comes from the repository (its default branch), not a fixed name.
            main = invoke("b" * 40, target="main")
            self.assertEqual(main["deps_key"], f"repository-gradle-v3-Linux-X64-ExampleOrg-android-application-main-deps-{fingerprint}")
            self.assertEqual(main["save_ref"], "true")
            unknown = invoke("b" * 40, target="")
            self.assertEqual((unknown["enabled"], unknown["save_ref"]), ("false", "false"))

            different_repository_values = invoke("b" * 40, repository="ExampleOrg/other-android-application")
            self.assertNotEqual(different_repository_values["deps_key"], baseline["deps_key"])

            for relative, replacement in (
                ("build.gradle.kts", 'plugins { id("java") }\n'),
                ("gradle/libs.versions.toml", "kotlin = '2.3.0'\n"),
                ("gradle.lockfile", "example:library:2.0=runtimeClasspath\n"),
                (
                    "gradle/wrapper/gradle-wrapper.properties",
                    "distributionUrl=https://services.gradle.org/distributions/gradle-9.1-bin.zip\n",
                ),
            ):
                target = source / relative
                original = target.read_text(encoding="utf-8")
                target.write_text(replacement, encoding="utf-8")
                changed = invoke("b" * 40)
                self.assertNotEqual(changed["fingerprint"], baseline["fingerprint"], relative)
                target.write_text(original, encoding="utf-8")

            for relative in (".ci/test.sh", "scripts/ci/run-android-gradle.sh"):
                (source / relative).write_text("#!/bin/sh\necho changed\n", encoding="utf-8")
                self.assertEqual(invoke("c" * 40)["fingerprint"], baseline["fingerprint"])

    def test_gradle_cache_save_rejects_secret_bytes_and_prunes_locks(self) -> None:
        prepare = self.steps_by_name["Prepare bounded Gradle cache save"]
        script = prepare["run"]

        def invoke(
            cache_bytes: bytes, *, secret: str, cached_relative: str = "caches/modules-2/files-2.1/example/module/1.0"
        ) -> tuple[subprocess.CompletedProcess[str], dict[str, str], bool]:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                gradle = root / ".gradle"
                cache_dir = gradle / cached_relative
                cache_dir.mkdir(parents=True)
                (gradle / "gradle.properties").write_text("credential-file-outside-cache\n", encoding="utf-8")
                (cache_dir / "artifact.jar").write_bytes(cache_bytes)
                metadata = gradle / "caches/modules-2/metadata-2.100/descriptors/example/module/1.0"
                metadata.mkdir(parents=True)
                (metadata / "descriptor.bin").write_bytes(b"resolution metadata")
                # Gradle user-home state outside the reviewed cache paths is neither saved nor scanned.
                for relative in ("caches/journal-1", "native", "daemon/9.0"):
                    excluded = gradle / relative
                    excluded.mkdir(parents=True)
                    (excluded / "excluded.bin").write_bytes(secret.encode())
                lock = cache_dir / "artifact.jar.lock"
                lock.write_text("lock\n", encoding="utf-8")
                output = root / "github-output"
                output.write_text("", encoding="utf-8")
                result = subprocess.run(
                    ["bash", "-c", script],
                    cwd=ROOT,
                    env={
                        **os.environ,
                        "AUTH_HOME": str(root),
                        "CACHE_SECRET_SOURCE_TOKEN": secret,
                        "CACHE_SECRET_REGISTRY_READ_TOKEN": "",
                        "SAVE_DEPS": "true",
                        "SAVE_OUTPUTS": "true",
                        "CI_LOG": str(root / "ci.log"),
                        "GITHUB_OUTPUT": str(output),
                    },
                    text=True,
                    capture_output=True,
                    check=False,
                )
                values = dict(
                    line.split("=", 1)
                    for line in output.read_text(encoding="utf-8").splitlines()
                )
                return result, values, lock.exists()

        unsafe, unsafe_values, _ = invoke(b"prefix-secret-value-suffix", secret="secret-value")
        self.assertEqual(unsafe.returncode, 0, unsafe.stderr)
        self.assertEqual(unsafe_values["deps_save_allowed"], "false")
        self.assertIn("configured credential value", unsafe.stdout)

        safe, safe_values, lock_exists = invoke(b"safe-gradle-cache-bytes", secret="secret-value")
        self.assertEqual(safe.returncode, 0, safe.stderr)
        self.assertEqual(safe_values["deps_save_allowed"], "true")
        # No build-cache-1 entries were produced: the output group has nothing to save.
        self.assertEqual(safe_values["outputs_save_allowed"], "false")
        self.assertFalse(lock_exists)

        # Every cached Gradle path is scanned, the warm-build paths included (AS#1229).
        for cached_relative in (
            "caches/build-cache-1",
            "caches/transforms-4/abc",
            "caches/jars-9",
            "caches/9.1.0/kotlin-dsl",
            "wrapper/dists/gradle-9.1-bin/xyz",
        ):
            group = "outputs" if cached_relative == "caches/build-cache-1" else "deps"
            leaked, leaked_values, _ = invoke(
                b"prefix-secret-value-suffix", secret="secret-value", cached_relative=cached_relative
            )
            self.assertEqual(leaked.returncode, 0, leaked.stderr)
            self.assertEqual(leaked_values[f"{group}_save_allowed"], "false", cached_relative)
            clean, clean_values, _ = invoke(b"safe", secret="secret-value", cached_relative=cached_relative)
            self.assertEqual(clean_values[f"{group}_save_allowed"], "true", cached_relative)

        split_secret = b"x" * (1024 * 1024 - 4) + b"secr" + b"et-value"
        split, split_values, _ = invoke(split_secret, secret="secret-value")
        self.assertEqual(split.returncode, 0, split.stderr)
        self.assertEqual(split_values["deps_save_allowed"], "false")
        self.assertIn("configured credential value", split.stdout)

    def test_backup_s3_secret_is_scrubbed_and_secret_artifact_is_quarantined(self) -> None:
        scrub = self.steps_by_name["Scrub configured CI secrets from private text evidence"]["run"]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            log_dir = root / "logs"
            artifact_dir = root / "artifacts"
            log_dir.mkdir()
            artifact_dir.mkdir()
            secret = "backup-secret-value"
            ci_log = root / "central.log"
            ci_log.write_text(f"restore credential={secret}\n", encoding="utf-8")
            progress = root / "progress.txt"
            progress.write_text("running\n", encoding="utf-8")
            secret_artifact = artifact_dir / "unsafe.json"
            secret_artifact.write_text(json.dumps({"credential": secret}), encoding="utf-8")
            safe_artifact = artifact_dir / "safe.json"
            safe_artifact.write_text('{"status":"ok"}\n', encoding="utf-8")
            github_output = root / "github-output"
            github_output.write_text("", encoding="utf-8")
            result = subprocess.run(
                ["bash", "-c", scrub],
                cwd=ROOT,
                env={
                    **os.environ,
                    "RUNNER_TEMP": str(root),
                    "CI_LOG": str(ci_log),
                    "CI_PROGRESS_FILE": str(progress),
                    "CI_LOG_DIR": str(log_dir),
                    "CI_ARTIFACT_DIR": str(artifact_dir),
                    "CI_SECRET_BACKUP_S3_SECRET_ACCESS_KEY": secret,
                    "GITHUB_OUTPUT": str(github_output),
                },
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn(secret, ci_log.read_text(encoding="utf-8"))
            self.assertIn("[REDACTED]", ci_log.read_text(encoding="utf-8"))
            selection = json.loads((root / "central-repository-ci-artifact-selection.json").read_text(encoding="utf-8"))
            selected = [item["path"] for item in selection["artifacts"]]
            self.assertEqual(selected, ["safe.json"])

    def test_physical_device_p12_secrets_cross_all_reusable_workflow_hops(self) -> None:
        # Secrets are fixed Central bindings: never caller semantic inputs or release credentials.
        plan = yaml.safe_load((ROOT / ".github/workflows/repository-plan.yml").read_text(encoding="utf-8"))
        dispatcher = self.dispatch["jobs"]["repository"]["secrets"]
        plan_secrets = plan["on"]["workflow_call"]["secrets"]
        execute = plan["jobs"]["execute"]["secrets"]
        child_secrets = self.workflow["on"]["workflow_call"]["secrets"]
        child_env = self.steps_by_name["Execute fixed repository-owned entrypoint"]["env"]
        scrub_env = self.steps_by_name["Scrub configured CI secrets from private text evidence"]["env"]

        for name in ("APPLE_DEVELOPMENT_P12_BASE64", "APPLE_DEVELOPMENT_P12_PASSWORD"):
            with self.subTest(secret_name=name):
                self.assertEqual(plan_secrets[name]["required"], False)
                self.assertEqual(child_secrets[name]["required"], False)
                self.assertEqual(
                    dispatcher[name],
                    "${{ needs.request.outputs.test_profile == 'device-test' && secrets." + name + " || '' }}",
                )
                self.assertEqual(
                    execute[name],
                    "${{ inputs.operation == 'device-test' && matrix.host_os == 'macos' && secrets." + name + " || '' }}",
                )
                self.assertEqual(
                    child_env["CI_" + name],
                    "${{ inputs.operation == 'device-test' && needs.resolve_host.outputs.host_os == 'macos' && secrets." + name + " || '' }}",
                )
                self.assertEqual(scrub_env["CI_SECRET_" + name], child_env["CI_" + name])
                self.assertNotIn(name, plan["on"]["workflow_call"]["inputs"])
                self.assertNotIn(name, self.workflow["on"]["workflow_call"]["inputs"])
                self.assertNotIn(name, self.dispatch["jobs"]["repository_release"]["secrets"])
                self.assertNotIn(name, plan["jobs"]["plan"].get("env", {}))

    def test_macos_device_test_preserves_runner_home_with_isolated_git_auth(self) -> None:
        execute = self.steps_by_name["Execute fixed repository-owned entrypoint"]
        script = execute["run"]
        start = script.index('runner_home="${HOME}"')
        end = script.index('export CI_HOST_OS="${HOST_OS}"')
        auth_fragment = script[start:end]

        self.assertIn('if test "${HOST_OS}" = macos && test "${OPERATION}" = device-test; then', auth_fragment)
        self.assertIn('export HOME="${runner_home}"', auth_fragment)
        self.assertIn('export HOME="${AUTH_HOME}"', auth_fragment)
        self.assertIn('export GIT_CONFIG_GLOBAL="${AUTH_GIT_CONFIG}"', auth_fragment)
        self.assertIn('export GIT_TERMINAL_PROMPT=0', auth_fragment)

        def invoke(host_os: str, operation: str) -> dict[str, str]:
            probe = auth_fragment + """
printf 'HOME=%s\\n' "${HOME}"
printf 'GIT_CONFIG_GLOBAL=%s\\n' "${GIT_CONFIG_GLOBAL:-}"
printf 'GIT_TERMINAL_PROMPT=%s\\n' "${GIT_TERMINAL_PROMPT:-}"
"""
            result = subprocess.run(
                ["bash", "-c", probe],
                cwd=ROOT,
                env={
                    **os.environ,
                    "HOME": "/runner/home",
                    "AUTH_ENABLED": "true",
                    "AUTH_HOME": "/tmp/central-auth-home",
                    "AUTH_GIT_CONFIG": "/tmp/central-auth/gitconfig",
                    "HOST_OS": host_os,
                    "OPERATION": operation,
                },
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            return dict(
                line.split("=", 1)
                for line in result.stdout.splitlines()
                if "=" in line
            )

        physical = invoke("macos", "device-test")
        self.assertEqual(physical["HOME"], "/runner/home")
        self.assertEqual(physical["GIT_CONFIG_GLOBAL"], "/tmp/central-auth/gitconfig")
        self.assertEqual(physical["GIT_TERMINAL_PROMPT"], "0")

        macos_test = invoke("macos", "test")
        self.assertEqual(macos_test["HOME"], "/tmp/central-auth-home")
        self.assertEqual(macos_test["GIT_CONFIG_GLOBAL"], "/tmp/central-auth/gitconfig")
        self.assertEqual(macos_test["GIT_TERMINAL_PROMPT"], "0")

        linux_test = invoke("linux", "test")
        self.assertEqual(linux_test["HOME"], "/tmp/central-auth-home")
        self.assertEqual(linux_test["GIT_CONFIG_GLOBAL"], "/tmp/central-auth/gitconfig")
        self.assertEqual(linux_test["GIT_TERMINAL_PROMPT"], "0")

    def test_package_auth_is_generic_file_configuration_not_product_secret_env(self) -> None:
        auth = self.steps_by_name[
            "Configure ephemeral generic package-manager authentication"
        ]
        script = auth["run"]
        self.assertIn("USE_GITHUB_GIT", auth["env"])
        self.assertIn("USE_REGISTRY_NETRC", auth["env"])
        self.assertIn("USE_GRADLE_MAVEN", auth["env"])
        self.assertIn("machine github.com", script)
        self.assertIn("machine git.faruqi.dev", script)
        self.assertIn("centralRegistryUsername=", script)
        self.assertIn("centralRegistryReadToken=", script)

        execute = self.steps_by_name["Execute fixed repository-owned entrypoint"]
        execute_env = execute["env"]
        for forbidden in (
            "REGISTRY_USERNAME",
            "REGISTRY_READ_TOKEN",
            "GITHUB_SOURCE_TOKEN",
            "TS_OAUTH_CLIENT_ID",
            "TS_OAUTH_SECRET",
            "S3_GITHUB_TRANSPORT_ACCESS_KEY",
            "S3_GITHUB_TRANSPORT_SECRET_KEY",
            "S3_ENDPOINT",
            "S3_BUCKET",
            "AGENT_STATE_SUPABASE_URL",
            "AGENT_STATE_SUPABASE_SECRET_KEY",
        ):
            self.assertNotIn(forbidden, execute_env)

        checkpoint_only = {
            name
            for name in execute_env
            if name.startswith("CHECKPOINT_S3_") or name.startswith("CI_SECRET_")
        }
        self.assertTrue(checkpoint_only)
        script = execute["run"]
        product_index = script.index('"./${ENTRYPOINT}"')
        unset_index = script.index("unset \\")
        self.assertLess(unset_index, product_index)
        for name in checkpoint_only:
            self.assertIn(name, script[unset_index:product_index])

    def test_repository_log_streams_to_loki_while_the_entrypoint_runs(self) -> None:
        # ci-workflows #1289: the pusher follows the private log from inside the entrypoint step (it holds the
        # CI_SECRET_* values there and scrubs each line), never only after the run
        steps = self.workflow["jobs"]["execute"]["steps"]
        names = [step.get("name") for step in steps]
        by_name = self.steps_by_name
        connect = by_name["Connect Loki for the live CI log stream"]
        execute = by_name["Execute fixed repository-owned entrypoint"]
        stop = by_name["Stop the live CI log stream to Loki"]
        fallback_start = by_name["Start pushing the scrubbed private repository CI log to Loki"]
        scrub = by_name["Scrub configured CI secrets from private text evidence"]
        self.assertLess(names.index(connect["name"]), names.index(execute["name"]))
        self.assertLess(names.index(execute["name"]), names.index(stop["name"]))
        self.assertLess(names.index(stop["name"]), names.index(scrub["name"]))
        self.assertEqual(connect["uses"], "StreamScapeTV/ci-workflows/actions/loki-log-stream@main")
        self.assertEqual(connect["with"]["phase"], "connect")
        self.assertEqual(stop["with"]["phase"], "stop")
        self.assertEqual(stop["with"]["stage"], "${{ inputs.log_stage || inputs.operation }}")
        self.assertIn("always()", stop["if"])
        self.assertIn("steps.execute_contract.outputs.loki_live == 'true'", stop["if"])
        self.assertIn("inputs.operation != 'device-test'", connect["if"])
        script = execute["run"]
        launch = script.index("loki_stream.py stream")
        self.assertLess(launch, script.index("unset \\"))  # while CI_SECRET_* is still in the environment
        self.assertLess(launch, script.index('"./${ENTRYPOINT}"'))
        self.assertIn('--stop-file "${loki_state}.stop"', script)
        # the pusher holds no credential in its environment: values on stdin, minimal environment
        self.assertIn("--secrets-stdin", script)
        self.assertIn("env -i PATH=", script)
        self.assertIn('LOKI_ALLOY_DIR="${LOKI_ALLOY_DIR:-}"', script)  # the cached Alloy release (set by the connect phase)
        # an unreachable Loki does not stop the product; the end-of-run push reports it
        self.assertTrue(connect["continue-on-error"])
        self.assertEqual(execute["env"]["LOKI_LIVE"], "${{ steps.loki_connect.outcome == 'success' && 'true' || 'false' }}")
        self.assertEqual(execute["env"]["NSUnbufferedIO"], "YES")  # xcodebuild flushes live through the pipe, for every repository
        # the end-of-run push stays only for runs that did not stream live (device-test)
        self.assertIn("steps.execute_contract.outputs.loki_live != 'true'", fallback_start["if"])

    def test_repository_log_checkpointing_replaces_one_seeded_s3_object(self) -> None:
        by_name = self.steps_by_name
        seed = by_name["Seed stable private repository CI log object"]
        execute = by_name["Execute fixed repository-owned entrypoint"]
        final_start = by_name["Start pushing the scrubbed private repository CI log to Loki"]
        final_stop = by_name["Flush the private repository CI log to Loki"]

        self.assertTrue(seed["continue-on-error"])
        self.assertEqual(
            seed["if"],
            "${{ inputs.request_id != '' || inputs.upload_private_log }}",
        )
        self.assertEqual(
            seed["uses"],
            "StreamScapeTV/ci-workflows/actions/s3-upload@main",
        )
        # One stable key per child under the stage folder agent-runner ci logs --stage reads (AS ci-workflows#1228):
        # final.log when the child is the stage's only log producer, an OS-distinct name otherwise.
        stable_name = (
            "${{ inputs.log_final_name && 'final.log' || format('{0}-{1}-repository-{2}-{3}.txt', "
            "github.run_id, github.run_attempt, inputs.lane == 'lint' && 'lint' || inputs.operation, needs.resolve_host.outputs.host_os) }}"
        )
        self.assertEqual(seed["with"]["file_name"], stable_name)
        # the final log is pushed to Loki under the same stage label, never uploaded to S3 (ci-workflows#1290)
        for step in (final_start, final_stop):
            self.assertEqual(step["uses"], "StreamScapeTV/ci-workflows/actions/loki-log-stream@main")
            self.assertNotIn("file_name", step["with"])
        self.assertEqual(final_start["with"]["phase"], "start")
        self.assertEqual(final_stop["with"]["phase"], "stop")
        self.assertEqual(final_stop["id"], "log_upload")
        self.assertEqual(final_start["with"]["log_path"], "${{ runner.temp }}/central-repository-ci.log")
        evidence_upload = by_name["Upload bounded repository CI evidence to S3"]
        for step in (seed, final_start, final_stop, evidence_upload):
            self.assertEqual(step["with"]["stage"], "${{ inputs.log_stage || inputs.operation }}")
        inputs = self.workflow["on"]["workflow_call"]["inputs"]
        self.assertEqual(inputs["log_stage"]["default"], "")
        self.assertEqual(inputs["log_final_name"], {**inputs["log_final_name"], "type": "boolean", "default": False})
        self.assertEqual(
            seed["with"]["file_path"],
            "${{ runner.temp }}/central-repository-ci-log-checkpoint-seed.txt",
        )
        init = by_name["Initialize private execution paths"]["run"]
        self.assertIn('checkpoint_seed="${RUNNER_TEMP}/central-repository-ci-log-checkpoint-seed.txt"', init)
        self.assertIn(': > "${checkpoint_seed}"', init)
        self.assertNotEqual(seed["with"]["file_path"], "${{ runner.temp }}/central-repository-ci.log")

        env = execute["env"]
        self.assertEqual(env["CHECKPOINT_OBJECT_KEY"], "${{ steps.log_seed.outputs.object_key }}")
        self.assertEqual(
            env["CHECKPOINT_SEED_SHA256"],
            "${{ steps.log_seed.outputs.file_sha256 }}",
        )
        script = execute["run"]
        self.assertIn("central-ci/scripts/ci/repository_log_checkpoint.py", script)
        self.assertIn('--object-key "${CHECKPOINT_OBJECT_KEY}"', script)
        self.assertIn('--seed-sha256 "${CHECKPOINT_SEED_SHA256}"', script)
        self.assertIn('--timeline-state-path "${RUNNER_TEMP}/central-repository-ci-timeline.json"', script)
        self.assertIn('--progress-path "${CI_PROGRESS_FILE}"', script)
        checkpoint_start = script.index("central-ci/scripts/ci/repository_log_checkpoint.py")
        checkpoint_end = script.index("checkpoint_pid=$!", checkpoint_start)
        checkpoint_command = script[checkpoint_start:checkpoint_end]
        self.assertNotIn("--repository", checkpoint_command)
        self.assertNotIn("--file-name", checkpoint_command)
        self.assertNotIn("--folder-id", checkpoint_command)
        self.assertIn('kill -TERM "${checkpoint_pid}"', script)
        self.assertIn("trap terminate_with_checkpoint TERM INT", script)
        self.assertLess(
            script.index("stop_checkpoint", script.index('"./${ENTRYPOINT}"')),
            script.index("printf 'exit_code=%s"),
        )

        timeline_seed = by_name["Record private-capabilities completion and start repository entrypoint"]["run"]
        self.assertIn('cp -- "${CI_LOG}" "${seed}"', timeline_seed)
        self.assertLess(
            [step.get("name") for step in self.workflow["jobs"]["execute"]["steps"]].index(
                "Record private-capabilities completion and start repository entrypoint"
            ),
            [step.get("name") for step in self.workflow["jobs"]["execute"]["steps"]].index(
                "Seed stable private repository CI log object"
            ),
        )

        cleanup = by_name["Cleanup ephemeral registry and repository evidence"]["run"]
        self.assertIn("central-repository-ci-log-checkpoint-seed.txt", cleanup)
        self.assertIn("central-repository-ci-log-checkpoint-status.json", cleanup)
        self.assertNotIn("central-repository-ci-timeline.json", cleanup)
        retained_cleanup = by_name["Cleanup retained repository progress evidence"]
        self.assertEqual(retained_cleanup["if"], "${{ always() }}")
        self.assertIn("central-repository-ci-timeline.json", retained_cleanup["run"])
        self.assertIn("central-repository-ci.log", retained_cleanup["run"])
        self.assertIn("repository-ci-progress.txt", retained_cleanup["run"])

    def test_central_owns_log_paths_scrubbing_transport_and_cleanup(self) -> None:
        by_name = self.steps_by_name
        init = by_name["Initialize private execution paths"]["run"]
        for name in ("CI_LOG_DIR", "CI_ARTIFACT_DIR", "CI_PROGRESS_FILE"):
            self.assertIn(name, init)

        scrub = by_name["Scrub configured CI secrets from private text evidence"]
        self.assertEqual(scrub["if"], "${{ always() }}")
        self.assertIn('log_root = Path(os.environ["CI_LOG_DIR"])', scrub["run"])
        self.assertIn('artifact_root = Path(os.environ["CI_ARTIFACT_DIR"])', scrub["run"])
        self.assertIn("central-repository-ci-artifact-selection.json", scrub["run"])
        self.assertIn("artifact_selection_sha256=", scrub["run"])
        self.assertNotIn('for name in ("CI_LOG_DIR", "CI_ARTIFACT_DIR")', scrub["run"])

        package = by_name["Package bounded repository CI evidence"]
        self.assertEqual(
            package["env"]["ARTIFACT_SELECTION_SHA256"],
            "${{ steps.scrub.outputs.artifact_selection_sha256 }}",
        )
        self.assertIn("central-repository-ci-artifact-selection.json", package["run"])
        self.assertIn("artifact selection changed after scrub", package["run"])
        self.assertLess(
            package["run"].index("hashlib.sha256(artifact_selection_bytes)"),
            package["run"].index("json.loads(artifact_selection_bytes.decode"),
        )
        self.assertNotIn('for path in sorted(artifact_root.rglob("*"))', package["run"])
        self.assertIn("evidence exceeds 256 files", package["run"])
        self.assertIn("evidence exceeds 64 MiB", package["run"])
        self.assertIn("artifact evidence symlink escapes its Central-owned root", package["run"])
        self.assertIn("stat.S_IFLNK", package["run"])

        upload = by_name["Start pushing the scrubbed private repository CI log to Loki"]
        self.assertEqual(
            upload["uses"],
            "StreamScapeTV/ci-workflows/actions/loki-log-stream@main",
        )
        self.assertNotIn("content_type", upload["with"])
        evidence_upload = by_name[
            "Upload bounded repository CI evidence to S3"
        ]
        self.assertEqual(evidence_upload["with"]["content_type"], "application/zip")

        cleanup = by_name[
            "Cleanup ephemeral registry and repository evidence"
        ]
        self.assertEqual(cleanup["if"], "${{ always() }}")
        self.assertIn("central-registry-auth", cleanup["run"])
        self.assertIn("central-oci-publish", cleanup["run"])
        self.assertIn("central-repository-ci-artifact-selection.json", cleanup["run"])

    def test_macos_repository_test_without_runtime_probe_keeps_fixed_entrypoint_reachable(self) -> None:
        valid, output = self.run_repository_request(
            operation="test",
            host_os="macos",
            semantic={
                "product_target": "ios",
                "test_selectors": [
                    "streamscapetvTests/AboutLicensesProductionPathIntegrationTests"
                ],
            },
        )
        self.assertEqual(valid.returncode, 0, valid.stderr)
        self.assertIn("entrypoint=.ci/test.sh\n", output)

        execute = self.steps_by_name["Execute fixed repository-owned entrypoint"]["run"]
        self.assertIn(
            'if test "${HOST_OS}" = macos && test "${OPERATION}" = ui-test; then',
            execute,
        )
        self.assertIn("runtime_probe_options=()", execute)
        self.assertIn(
            '"${runtime_probe_options[@]+"${runtime_probe_options[@]}"}" &',
            execute,
        )
        self.assertIn('"./${ENTRYPOINT}"', execute)

    def test_macos_ui_runtime_probe_is_central_owned_and_bounded(self) -> None:
        execute = self.steps_by_name["Execute fixed repository-owned entrypoint"]["run"]
        self.assertIn(
            'if test "${HOST_OS}" = macos && test "${OPERATION}" = ui-test; then',
            execute,
        )
        self.assertIn(
            'runtime_probe_path="${CI_LOG_DIR}/central-runtime-probe.txt"',
            execute,
        )
        self.assertIn("repository_runtime_probe.py run", execute)
        self.assertIn("--runtime-probe-path", execute)
        self.assertIn("repository_runtime_probe.py summary", execute)
        self.assertNotIn("CI_RUNTIME_PROBE", self.workflow["on"]["workflow_call"]["inputs"])

    def test_evidence_archive_output_is_one_existing_regular_file_path(self) -> None:
        by_name = self.steps_by_name
        scrub = by_name["Scrub configured CI secrets from private text evidence"]["run"]
        package = by_name["Package bounded repository CI evidence"]
        evidence_upload = by_name["Upload bounded repository CI evidence to S3"]
        self.assertEqual(
            evidence_upload["with"]["file_path"],
            "${{ steps.evidence.outputs.archive }}",
        )

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            log_dir = root / "logs"
            artifact_dir = root / "artifacts"
            log_dir.mkdir()
            artifact_dir.mkdir()
            ci_log = root / "central.log"
            ci_log.write_text("central log\n", encoding="utf-8")
            (log_dir / "tool.log").write_text("bounded log\n", encoding="utf-8")
            (artifact_dir / "result.json").write_text("{}\n", encoding="utf-8")
            progress = root / "progress.txt"
            progress.write_text("complete\n", encoding="utf-8")
            github_output = root / "github-output"
            github_output.write_text("", encoding="utf-8")
            env = {
                **os.environ,
                "RUNNER_TEMP": str(root),
                "CI_LOG": str(ci_log),
                "CI_LOG_DIR": str(log_dir),
                "CI_ARTIFACT_DIR": str(artifact_dir),
                "CI_PROGRESS_FILE": str(progress),
                "GITHUB_OUTPUT": str(github_output),
            }

            scrubbed = subprocess.run(
                ["bash", "-c", scrub],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(scrubbed.returncode, 0, scrubbed.stderr)
            self.bind_artifact_selection_digest(env, github_output)
            result = subprocess.run(
                ["bash", "-c", package["run"]],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            output_lines = github_output.read_text(encoding="utf-8").splitlines()
            archive_lines = [line for line in output_lines if line.startswith("archive=")]
            self.assertEqual(len(archive_lines), 1)
            archive_value = archive_lines[0].split("=", 1)[1]
            self.assertNotIn("\\n", archive_value)
            archive = Path(archive_value)
            self.assertEqual(archive, root / "central-repository-ci-evidence.zip")
            self.assertTrue(archive.is_file())
            self.assertFalse(archive.is_symlink())

    def test_framework_style_artifact_symlinks_survive_scrub_and_package_without_dereference(self) -> None:
        by_name = self.steps_by_name
        scrub = by_name["Scrub configured CI secrets from private text evidence"]["run"]
        package = by_name["Package bounded repository CI evidence"]["run"]
        drive_if = by_name["Start pushing the scrubbed private repository CI log to Loki"]["if"]
        evidence_if = by_name["Upload bounded repository CI evidence to S3"]["if"]
        self.assertNotIn("steps.execute_contract.outcome == 'success'", drive_if)
        self.assertNotIn("steps.execute_contract.outcome == 'success'", evidence_if)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()  # macOS TMPDIR /var is a symlink to /private/var
            log_dir = root / "logs"
            artifact_dir = root / "artifacts"
            framework = artifact_dir / "Example.framework"
            headers = framework / "Versions" / "A" / "Headers"
            headers.mkdir(parents=True)
            log_dir.mkdir()
            (headers / "Example.h").write_bytes(b"binary-safe-header\n")
            (framework / "Versions" / "Current").symlink_to("A", target_is_directory=True)
            (framework / "Headers").symlink_to(
                "Versions/Current/Headers",
                target_is_directory=True,
            )
            secret = "registry-secret-value"
            ci_log = root / "central.log"
            ci_log.write_text(f"timeout {secret}\n", encoding="utf-8")
            (log_dir / "tool.log").write_text(f"tool {secret}\n", encoding="utf-8")
            progress = root / "progress.txt"
            progress.write_text("timed-out\n", encoding="utf-8")
            github_output = root / "github-output"
            github_output.write_text("", encoding="utf-8")
            env = {
                **os.environ,
                "RUNNER_TEMP": str(root),
                "CI_LOG": str(ci_log),
                "CI_PROGRESS_FILE": str(progress),
                "CI_LOG_DIR": str(log_dir),
                "CI_ARTIFACT_DIR": str(artifact_dir),
                "CI_SECRET_TEST": secret,
                "GITHUB_OUTPUT": str(github_output),
            }

            scrubbed = subprocess.run(
                ["bash", "-c", scrub],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(scrubbed.returncode, 0, scrubbed.stderr)
            self.bind_artifact_selection_digest(env, github_output)
            self.assertTrue((framework / "Headers").is_symlink())
            self.assertNotIn(secret, ci_log.read_text(encoding="utf-8"))
            self.assertNotIn(secret, (log_dir / "tool.log").read_text(encoding="utf-8"))

            packaged = subprocess.run(
                ["bash", "-c", package],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(packaged.returncode, 0, packaged.stderr)
            archive = root / "central-repository-ci-evidence.zip"
            self.assertTrue(archive.is_file())
            with zipfile.ZipFile(archive) as bundle:
                for name, target in (
                    ("artifacts/Example.framework/Headers", b"Versions/Current/Headers"),
                    ("artifacts/Example.framework/Versions/Current", b"A"),
                ):
                    info = bundle.getinfo(name)
                    self.assertEqual((info.external_attr >> 16) & 0o170000, stat.S_IFLNK)
                    self.assertEqual(bundle.read(name), target)
                self.assertEqual(
                    bundle.read("artifacts/Example.framework/Versions/A/Headers/Example.h"),
                    b"binary-safe-header\n",
                )

    def test_secret_bearing_artifacts_are_quarantined_without_suppressing_safe_diagnostics(self) -> None:
        by_name = self.steps_by_name
        scrub = by_name["Scrub configured CI secrets from private text evidence"]["run"]
        package = by_name["Package bounded repository CI evidence"]["run"]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            log_dir = root / "logs"
            artifact_dir = root / "artifacts"
            log_dir.mkdir()
            artifact_dir.mkdir()
            secret = "registry-secret-value"
            multiline_secret = "registry-line-one\nregistry-line-two"
            ci_log = root / "central.log"
            ci_log.write_text("timeout diagnostics\n", encoding="utf-8")
            (log_dir / "tool.log").write_text("bounded log\n", encoding="utf-8")
            unsafe = artifact_dir / "arm64-apple-macos.abi.json"
            unsafe.write_bytes(
                b'{"credential":"' + secret.encode() + b'"}\n'
            )
            escaped_unsafe = artifact_dir / "escaped.json"
            escaped_unsafe.write_bytes(
                multiline_secret.encode().replace(b"\n", b"\\n")
            )
            safe = artifact_dir / "result.json"
            safe.write_text('{"status":"cancelled"}\n', encoding="utf-8")
            progress = root / "progress.txt"
            progress.write_text("cancelled\n", encoding="utf-8")
            github_output = root / "github-output"
            github_output.write_text("", encoding="utf-8")
            env = {
                **os.environ,
                "RUNNER_TEMP": str(root),
                "CI_LOG": str(ci_log),
                "CI_PROGRESS_FILE": str(progress),
                "CI_LOG_DIR": str(log_dir),
                "CI_ARTIFACT_DIR": str(artifact_dir),
                "CI_SECRET_TEST": secret,
                "CI_SECRET_MULTILINE": multiline_secret,
                "GITHUB_OUTPUT": str(github_output),
            }

            scrubbed = subprocess.run(
                ["bash", "-c", scrub],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(scrubbed.returncode, 0, scrubbed.stderr)
            self.bind_artifact_selection_digest(env, github_output)
            selection_path = root / "central-repository-ci-artifact-selection.json"
            selection = json.loads(selection_path.read_text(encoding="utf-8"))
            retained = [item["path"] for item in selection["artifacts"]]
            self.assertNotIn(unsafe.name, retained)
            self.assertNotIn(escaped_unsafe.name, retained)
            self.assertIn(safe.name, retained)
            self.assertIn("quarantined 2 secret-bearing", scrubbed.stdout)

            packaged = subprocess.run(
                ["bash", "-c", package],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(packaged.returncode, 0, packaged.stderr)
            archive = root / "central-repository-ci-evidence.zip"
            self.assertTrue(archive.is_file())
            with zipfile.ZipFile(archive) as bundle:
                names = set(bundle.namelist())
                self.assertNotIn(f"artifacts/{unsafe.name}", names)
                self.assertNotIn(f"artifacts/{escaped_unsafe.name}", names)
                self.assertIn(f"artifacts/{safe.name}", names)
                self.assertIn("logs/tool.log", names)
                self.assertIn("progress.txt", names)
                retained_bytes = b"".join(bundle.read(name) for name in names)
                self.assertNotIn(secret.encode(), retained_bytes)
                self.assertNotIn(
                    multiline_secret.encode().replace(b"\n", b"\\n"),
                    retained_bytes,
                )

            self.assertIn(
                "steps.scrub.outcome == 'success'",
                by_name["Start pushing the scrubbed private repository CI log to Loki"]["if"],
            )
            self.assertIn(
                "steps.evidence.outcome == 'success'",
                by_name["Upload bounded repository CI evidence to S3"]["if"],
            )

    def test_artifact_selection_rejects_post_scrub_mutation(self) -> None:
        scrub = self.steps_by_name["Scrub configured CI secrets from private text evidence"]["run"]
        package = self.steps_by_name["Package bounded repository CI evidence"]["run"]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            log_dir = root / "logs"
            artifact_dir = root / "artifacts"
            log_dir.mkdir()
            artifact_dir.mkdir()
            secret = "registry-secret-value"
            ci_log = root / "central.log"
            ci_log.write_text("bounded diagnostics\n", encoding="utf-8")
            (log_dir / "tool.log").write_text("bounded tool log\n", encoding="utf-8")
            artifact = artifact_dir / "result.json"
            artifact.write_text('{"status":"safe"}\n', encoding="utf-8")
            progress = root / "progress.txt"
            progress.write_text("running\n", encoding="utf-8")
            github_output = root / "github-output"
            github_output.write_text("", encoding="utf-8")
            env = {
                **os.environ,
                "RUNNER_TEMP": str(root),
                "CI_LOG": str(ci_log),
                "CI_PROGRESS_FILE": str(progress),
                "CI_LOG_DIR": str(log_dir),
                "CI_ARTIFACT_DIR": str(artifact_dir),
                "CI_SECRET_TEST": secret,
                "GITHUB_OUTPUT": str(github_output),
            }

            scrubbed = subprocess.run(
                ["bash", "-c", scrub],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(scrubbed.returncode, 0, scrubbed.stderr)
            self.bind_artifact_selection_digest(env, github_output)
            artifact.write_bytes(secret.encode())

            packaged = subprocess.run(
                ["bash", "-c", package],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(packaged.returncode, 0)
            self.assertIn("artifact selection changed after scrub", packaged.stderr)
            self.assertFalse((root / "central-repository-ci-evidence.zip").exists())
            self.assertNotIn("archive=", github_output.read_text(encoding="utf-8"))

    def test_artifact_selection_manifest_tamper_is_rejected_before_parse(self) -> None:
        scrub = self.steps_by_name["Scrub configured CI secrets from private text evidence"]["run"]
        package = self.steps_by_name["Package bounded repository CI evidence"]["run"]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            log_dir = root / "logs"
            artifact_dir = root / "artifacts"
            log_dir.mkdir()
            artifact_dir.mkdir()
            secret = "registry-secret-value"
            ci_log = root / "central.log"
            ci_log.write_text("bounded diagnostics\n", encoding="utf-8")
            (log_dir / "tool.log").write_text("bounded tool log\n", encoding="utf-8")
            unsafe = artifact_dir / "arm64-apple-macos.abi.json"
            unsafe_bytes = b'{"credential":"' + secret.encode() + b'"}\n'
            unsafe.write_bytes(unsafe_bytes)
            safe = artifact_dir / "result.json"
            safe.write_text('{"status":"cancelled"}\n', encoding="utf-8")
            progress = root / "progress.txt"
            progress.write_text("cancelled\n", encoding="utf-8")
            github_output = root / "github-output"
            github_output.write_text("", encoding="utf-8")
            env = {
                **os.environ,
                "RUNNER_TEMP": str(root),
                "CI_LOG": str(ci_log),
                "CI_PROGRESS_FILE": str(progress),
                "CI_LOG_DIR": str(log_dir),
                "CI_ARTIFACT_DIR": str(artifact_dir),
                "CI_SECRET_TEST": secret,
                "GITHUB_OUTPUT": str(github_output),
            }

            scrubbed = subprocess.run(
                ["bash", "-c", scrub],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(scrubbed.returncode, 0, scrubbed.stderr)
            original_digest = self.bind_artifact_selection_digest(env, github_output)
            selection_path = root / "central-repository-ci-artifact-selection.json"
            selection = json.loads(selection_path.read_text(encoding="utf-8"))
            self.assertNotIn(unsafe.name, [item["path"] for item in selection["artifacts"]])
            selection["artifacts"].append(
                {
                    "kind": "file",
                    "path": unsafe.name,
                    "sha256": hashlib.sha256(unsafe_bytes).hexdigest(),
                    "size": len(unsafe_bytes),
                }
            )
            selection["artifacts"] = sorted(selection["artifacts"], key=lambda item: item["path"])
            selection_path.write_text(
                json.dumps(selection, sort_keys=True, separators=(",", ":")) + "\n",
                encoding="utf-8",
            )
            self.assertNotEqual(
                hashlib.sha256(selection_path.read_bytes()).hexdigest(),
                original_digest,
            )

            packaged = subprocess.run(
                ["bash", "-c", package],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(packaged.returncode, 0)
            self.assertIn("artifact selection changed after scrub", packaged.stderr)
            self.assertFalse((root / "central-repository-ci-evidence.zip").exists())
            self.assertNotIn("archive=", github_output.read_text(encoding="utf-8"))

    def test_oversized_artifact_is_excluded_without_suppressing_timeout_diagnostics(self) -> None:
        scrub = self.steps_by_name["Scrub configured CI secrets from private text evidence"]["run"]
        package = self.steps_by_name["Package bounded repository CI evidence"]["run"]

        artifact_guard = scrub.index(
            "if path.stat().st_size > 16 * 1024 * 1024:",
            scrub.index("resolved_artifact_root"),
        )
        artifact_read = scrub.index("data = path.read_bytes()", artifact_guard)
        self.assertIn("continue", scrub[artifact_guard:artifact_read])

        self.assertIn("central-repository-ci-artifact-selection.json", scrub)
        self.assertIn("central-repository-ci-artifact-selection.json", package)
        self.assertNotIn('for path in sorted(artifact_root.rglob("*"))', package)
        self.assertIn("artifact selection changed after scrub", package)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            log_dir = root / "logs"
            artifact_dir = root / "artifacts"
            log_dir.mkdir()
            artifact_dir.mkdir()

            secret = "registry-secret-value"
            ci_log = root / "central.log"
            ci_log.write_text(f"timeout {secret}\n", encoding="utf-8")
            (log_dir / "tool.log").write_text("bounded tool log\n", encoding="utf-8")
            progress = root / "progress.txt"
            progress.write_text("timed-out\n", encoding="utf-8")

            oversized = artifact_dir / "build.db"
            oversized.write_bytes(b"oversized-artifact-prefix")
            with oversized.open("r+b") as handle:
                handle.truncate(16 * 1024 * 1024 + 1)
            small = artifact_dir / "result.json"
            small.write_text('{"status":"failed"}\n', encoding="utf-8")

            github_output = root / "github-output"
            github_output.write_text("", encoding="utf-8")
            env = {
                **os.environ,
                "RUNNER_TEMP": str(root),
                "CI_LOG": str(ci_log),
                "CI_PROGRESS_FILE": str(progress),
                "CI_LOG_DIR": str(log_dir),
                "CI_ARTIFACT_DIR": str(artifact_dir),
                "CI_SECRET_TEST": secret,
                "GITHUB_OUTPUT": str(github_output),
            }

            scrubbed = subprocess.run(
                ["bash", "-c", scrub],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(scrubbed.returncode, 0, scrubbed.stderr)
            self.bind_artifact_selection_digest(env, github_output)
            self.assertNotIn(secret, ci_log.read_text(encoding="utf-8"))
            self.assertEqual(oversized.stat().st_size, 16 * 1024 * 1024 + 1)

            packaged = subprocess.run(
                ["bash", "-c", package],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(packaged.returncode, 0, packaged.stderr)

            archive = root / "central-repository-ci-evidence.zip"
            self.assertTrue(archive.is_file())
            with zipfile.ZipFile(archive) as bundle:
                names = set(bundle.namelist())
                self.assertNotIn("artifacts/build.db", names)
                self.assertIn("artifacts/result.json", names)
                self.assertIn("logs/tool.log", names)
                self.assertIn("progress.txt", names)
                self.assertNotIn(
                    b"oversized-artifact-prefix",
                    b"".join(bundle.read(name) for name in names),
                )

            self.assertIn(
                "steps.scrub.outcome == 'success'",
                self.steps_by_name["Start pushing the scrubbed private repository CI log to Loki"]["if"],
            )

    def test_large_result_directory_preserves_core_diagnostics_and_explicit_omission(self) -> None:
        with self.evidence_fixture() as (root, env):
            result = root / "artifacts/native-result.bundle/records"
            result.mkdir(parents=True)
            for number in range(300):
                (result / f"record-{number:04}.json").write_text('{"failed":true}\n')
            (root / "artifacts/summary.json").write_text('{"failures":3}\n')
            manifests = []
            for _ in range(2):
                packaged = self.execute_evidence_fixture(env)
                self.assertEqual(packaged.returncode, 0, packaged.stderr)
                with zipfile.ZipFile(root / "central-repository-ci-evidence.zip") as bundle:
                    names = set(bundle.namelist())
                    self.assertEqual(names, {"central.log", "progress.txt", "logs/tool.log", "artifacts/summary.json", "evidence-manifest.json"})
                    manifests.append(bundle.read("evidence-manifest.json"))
                    report = json.loads(manifests[-1])
                    self.assertFalse(report["complete"])
                    self.assertEqual(report["source_sha"], "a" * 40)
                    self.assertEqual(report["repository_entrypoint_outcome"], "failure")
                    self.assertEqual(report["omitted"]["artifacts"]["files"], 300)
                    self.assertEqual(report["omitted_groups_by_reason"], {"file_count": 1})
                    self.assertIn(b"exit=65", bundle.read("central.log"))
                    self.assertIn(b"failed", bundle.read("progress.txt"))
            self.assertEqual(manifests[0], manifests[1])
            self.assertEqual(len(list(result.iterdir())), 300)

    def test_packet_budget_prioritizes_diagnostics_and_bounds_omission_report(self) -> None:
        with self.evidence_fixture() as (root, env):
            (root / "logs/central-runtime-probe.txt").write_text("fixed failure probe\n")
            for number in range(300):
                (root / "logs" / f"a-{number:04}.log").write_text("optional log\n")
                (root / "artifacts" / f"record-{number:04}.json").write_text("{}\n")
            packaged = self.execute_evidence_fixture(env)
            self.assertEqual(packaged.returncode, 0, packaged.stderr)
            with zipfile.ZipFile(root / "central-repository-ci-evidence.zip") as bundle:
                names = bundle.namelist()
                self.assertEqual(len(names), 256)
                self.assertIn("central.log", names)
                self.assertIn("progress.txt", names)
                self.assertIn("logs/central-runtime-probe.txt", names)
                self.assertFalse(any(name.startswith("artifacts/") for name in names))
                report_bytes = bundle.read("evidence-manifest.json")
                self.assertLessEqual(len(report_bytes), 64 * 1024)
                report = json.loads(report_bytes)
                self.assertEqual(report["omitted"]["logs"]["files"], 49)
                self.assertEqual(report["omitted"]["artifacts"]["files"], 300)
                self.assertTrue(report["omission_details_truncated"])
                self.assertEqual(len(report["omission_details"]), 64)
                self.assertFalse(report["complete"])

    def test_unicode_omission_paths_keep_report_inside_reserved_budget(self) -> None:
        with self.evidence_fixture() as (root, env):
            for number in range(253):
                (root / "logs" / f"a-{number:04}.log").write_text("retained log\n")
            nested = root / "logs" / ("\U0001f4c1" * 60) / ("\U0001f4c1" * 60)
            nested.mkdir(parents=True)
            for number in range(64):
                (nested / f"log-{number:04}.txt").write_text("omitted log\n")
            packaged = self.execute_evidence_fixture(env)
            self.assertEqual(packaged.returncode, 0, packaged.stderr)
            with zipfile.ZipFile(root / "central-repository-ci-evidence.zip") as bundle:
                report_bytes = bundle.read("evidence-manifest.json")
                self.assertLessEqual(len(report_bytes), 64 * 1024)
                report = json.loads(report_bytes)
                self.assertEqual(report["omitted"]["logs"]["files"], 65)
                self.assertTrue(any(item["path_truncated"] for item in report["omission_details"]))
                self.assertTrue(all(len(json.dumps(item["path"]).encode()) <= 512 for item in report["omission_details"]))

    def test_aggregate_budget_omits_whole_artifact_group_and_keeps_small_summary(self) -> None:
        with self.evidence_fixture() as (root, env):
            group = root / "artifacts/large-result.bundle"
            group.mkdir()
            for number in range(4):
                with (group / f"record-{number}").open("wb") as handle:
                    handle.truncate(16 * 1024 * 1024)
            (root / "artifacts/summary.json").write_text("{}\n")
            packaged = self.execute_evidence_fixture(env)
            self.assertEqual(packaged.returncode, 0, packaged.stderr)
            with zipfile.ZipFile(root / "central-repository-ci-evidence.zip") as bundle:
                self.assertLessEqual(sum(item.file_size for item in bundle.infolist()), 64 * 1024 * 1024)
                self.assertFalse(any("large-result.bundle/" in name for name in bundle.namelist()))
                self.assertIn("artifacts/summary.json", bundle.namelist())
                report = json.loads(bundle.read("evidence-manifest.json"))
                self.assertEqual(report["omitted_groups_by_reason"], {"aggregate_bytes": 1})
                self.assertEqual(report["omitted"]["artifacts"], {"groups": 1, "files": 4, "bytes": 64 * 1024 * 1024})
                self.assertEqual(report["oversized_artifact_files"], 0)

    def test_unsafe_member_omits_whole_directory(self) -> None:
        for mode in ("quarantine", "per_file_bytes"):
            with self.subTest(mode=mode), self.evidence_fixture() as (root, env):
                secret = "private-fixture-credential"
                env["CI_SECRET_TEST"] = secret
                group = root / "artifacts/result.bundle"
                group.mkdir()
                (group / "safe.json").write_text("{}\n")
                unsafe = group / "unsafe.bin"
                if mode == "quarantine":
                    unsafe.write_text(secret)
                else:
                    with unsafe.open("wb") as handle:
                        handle.truncate(16 * 1024 * 1024 + 1)
                (root / "artifacts/summary.json").write_text("{}\n")
                packaged = self.execute_evidence_fixture(env)
                self.assertEqual(packaged.returncode, 0, packaged.stderr)
                with zipfile.ZipFile(root / "central-repository-ci-evidence.zip") as bundle:
                    self.assertEqual([name for name in bundle.namelist() if name.startswith("artifacts/")], ["artifacts/summary.json"])
                    self.assertNotIn(secret.encode(), b"".join(bundle.read(name) for name in bundle.namelist()))
                    report = json.loads(bundle.read("evidence-manifest.json"))
                    self.assertFalse(report["complete"])
                    self.assertEqual(report["omitted"]["artifacts"]["files"], 2)
                    self.assertEqual(report["omitted_groups_by_reason"], {mode: 1})
                    self.assertEqual(report["quarantined_artifact_files"], int(mode == "quarantine"))
                    self.assertEqual(report["oversized_artifact_files"], int(mode == "per_file_bytes"))

    def test_secret_filenames_and_parent_names_are_omitted_and_redacted(self) -> None:
        for secret_source in ("configured", "dynamic"):
            for kind in ("logs", "artifacts"):
                for location in ("filename", "nested-parent"):
                    with self.subTest(secret_source=secret_source, kind=kind, location=location), self.evidence_fixture() as (root, env):
                        secret = "private-fixture-credential"
                        if secret_source == "configured":
                            env["CI_SECRET_TEST"] = secret
                        else:
                            dynamic = root / "dynamic-secrets.txt"
                            dynamic.write_text(secret + "\n")
                            env["CI_DYNAMIC_SECRET_FILE"] = str(dynamic)
                        relative = f"{secret}.json" if location == "filename" else f"result-{secret}.bundle/nested/safe.json"
                        path = root / kind / relative
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_text("safe diagnostic content\n")
                        if location == "nested-parent":
                            (path.parent / "another.json").write_text("safe sibling content\n")
                        (root / "artifacts/summary.json").write_text("{}\n")
                        packaged = self.execute_evidence_fixture(env)
                        self.assertEqual(packaged.returncode, 0, packaged.stderr)
                        with zipfile.ZipFile(root / "central-repository-ci-evidence.zip") as bundle:
                            self.assertTrue(all(secret not in name for name in bundle.namelist()))
                            self.assertNotIn(secret.encode(), b"".join(bundle.read(name) for name in bundle.namelist()))
                            self.assertIn("artifacts/summary.json", bundle.namelist())
                            report = json.loads(bundle.read("evidence-manifest.json"))
                            self.assertFalse(report["complete"])
                            self.assertEqual(report["omitted"][kind]["files"], 1 if location == "filename" else 2)
                            self.assertEqual(set(report["omitted_groups_by_reason"]), {"quarantine"})
                            self.assertTrue(all("[REDACTED]" in item["path"] for item in report["omission_details"]))

    def test_secret_bearing_error_paths_do_not_reach_console(self) -> None:
        for mode in ("log-symlink", "oversized-log", "artifact-escape"):
            with self.subTest(mode=mode), self.evidence_fixture() as (root, env):
                secret = "private-fixture-credential"
                env["CI_SECRET_TEST"] = secret
                kind = "artifacts" if mode == "artifact-escape" else "logs"
                path = root / kind / f"{secret}.log"
                if mode == "oversized-log":
                    with path.open("wb") as handle:
                        handle.truncate(16 * 1024 * 1024 + 1)
                else:
                    path.symlink_to(root / "central.log")
                scrubbed = subprocess.run(
                    ["bash", "-c", self.steps_by_name["Scrub configured CI secrets from private text evidence"]["run"]],
                    env=env, text=True, capture_output=True, check=False,
                )
                self.assertNotEqual(scrubbed.returncode, 0)
                self.assertNotIn(secret, scrubbed.stdout + scrubbed.stderr)
                self.assertIn("repository CI", scrubbed.stderr)

    def test_secret_bearing_symlink_loop_never_exposes_filesystem_paths(self) -> None:
        for secret_source in ("configured", "dynamic"):
            with self.subTest(secret_source=secret_source), self.evidence_fixture() as (root, env):
                secret = "private-fixture-credential"
                if secret_source == "configured":
                    env["CI_SECRET_TEST"] = secret
                else:
                    dynamic = root / "dynamic-secrets.txt"
                    dynamic.write_text(secret + "\n")
                    env["CI_DYNAMIC_SECRET_FILE"] = str(dynamic)
                path = root / "artifacts" / f"{secret}.link"
                path.symlink_to(path.name)
                scrubbed = subprocess.run(
                    ["bash", "-c", self.steps_by_name["Scrub configured CI secrets from private text evidence"]["run"]],
                    env=env, text=True, capture_output=True, check=False,
                )
                self.assertNotIn(secret, scrubbed.stdout + scrubbed.stderr)
                self.assertNotIn("Traceback", scrubbed.stdout + scrubbed.stderr)
                if scrubbed.returncode == 0:
                    # Path.resolve(strict=False) tolerates loops on Python 3.13+.
                    selection = json.loads((root / "central-repository-ci-artifact-selection.json").read_text())
                    self.assertEqual(selection["artifacts"], [])
                    self.assertEqual(selection["retained_groups"], [])
                    self.assertEqual(selection["report"]["quarantined_artifact_files"], 1)
                    self.assertEqual(selection["report"]["omitted_groups_by_reason"], {"quarantine": 1})
                else:
                    self.assertIn("repository CI evidence processing failed:", scrubbed.stderr)

    def test_selected_evidence_mutation_after_scrub_fails_closed(self) -> None:
        for mode in ("new-member", "core-log", "product-log", "log-directory-symlink"):
            with self.subTest(mode=mode), self.evidence_fixture() as (root, env):
                group = root / "artifacts/result.bundle"
                group.mkdir()
                (group / "result.json").write_text("{}\n")
                nested_logs = root / "logs/nested"
                nested_logs.mkdir()
                (nested_logs / "diagnostic.log").write_text("selected diagnostic\n")
                def mutate():
                    if mode == "new-member":
                        (group / "late.json").write_text("{}\n")
                    elif mode == "core-log":
                        (root / "central.log").write_text("late unreviewed content\n")
                    elif mode == "product-log":
                        (root / "logs/tool.log").write_text("late unreviewed content\n")
                    else:
                        moved = root / "logs/moved"
                        nested_logs.rename(moved)
                        nested_logs.symlink_to(moved, target_is_directory=True)
                packaged = self.execute_evidence_fixture(env, after_scrub=mutate)
                self.assertNotEqual(packaged.returncode, 0)
                self.assertIn("selection changed after scrub", packaged.stderr)
                self.assertFalse((root / "central-repository-ci-evidence.zip").exists())
                self.assertNotIn("archive=", Path(env["GITHUB_OUTPUT"]).read_text())

    def test_artifact_symlink_escape_is_rejected_without_reading_outside_bytes(self) -> None:
        scrub = self.steps_by_name["Scrub configured CI secrets from private text evidence"]["run"]
        package = self.steps_by_name["Package bounded repository CI evidence"]["run"]
        self.assertIn("artifact evidence symlink escapes its Central-owned root", package)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            log_dir = root / "logs"
            artifact_dir = root / "artifacts"
            log_dir.mkdir()
            artifact_dir.mkdir()
            ci_log = root / "central.log"
            ci_log.write_text("bounded central log\n", encoding="utf-8")
            (log_dir / "tool.log").write_text("bounded log\n", encoding="utf-8")
            outside = root / "outside-secret.bin"
            outside_bytes = b"must-never-enter-archive"
            outside.write_bytes(outside_bytes)
            (artifact_dir / "Headers").symlink_to(outside)
            progress = root / "progress.txt"
            progress.write_text("failed\n", encoding="utf-8")
            github_output = root / "github-output"
            github_output.write_text("", encoding="utf-8")
            env = {
                **os.environ,
                "RUNNER_TEMP": str(root),
                "CI_LOG": str(ci_log),
                "CI_LOG_DIR": str(log_dir),
                "CI_ARTIFACT_DIR": str(artifact_dir),
                "CI_PROGRESS_FILE": str(progress),
                "GITHUB_OUTPUT": str(github_output),
            }

            result = subprocess.run(
                ["bash", "-c", scrub],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("artifact evidence symlink escapes its Central-owned root", result.stderr)
            self.assertEqual(outside.read_bytes(), outside_bytes)
            selection = root / "central-repository-ci-artifact-selection.json"
            self.assertFalse(selection.exists())
            archive = root / "central-repository-ci-evidence.zip"
            self.assertFalse(archive.exists())
            self.assertEqual(github_output.read_text(encoding="utf-8"), "")

    def test_text_evidence_scrub_fails_closed_on_oversize_or_symlink_and_redacts_normal_log(self) -> None:
        by_name = self.steps_by_name
        script = by_name[
            "Scrub configured CI secrets from private text evidence"
        ]["run"]
        drive_if = by_name["Start pushing the scrubbed private repository CI log to Loki"]["if"]
        evidence_if = by_name[
            "Upload bounded repository CI evidence to S3"
        ]["if"]
        self.assertIn("steps.scrub.outcome == 'success'", drive_if)
        self.assertIn("steps.evidence.outcome == 'success'", evidence_if)

        def run_case(
            *,
            oversized_log: bool = False,
            oversized_progress: bool = False,
            symlink_log: bool = False,
        ):
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                log_dir = root / "logs"
                artifact_dir = root / "artifacts"
                log_dir.mkdir()
                artifact_dir.mkdir()
                secret = "registry-secret-value"
                target = root / "target.log"
                target.write_text(f"prefix {secret} suffix\n", encoding="utf-8")
                ci_log = root / "central.log"
                if symlink_log:
                    ci_log.symlink_to(target)
                else:
                    ci_log.write_text(
                        f"prefix {secret} suffix\n",
                        encoding="utf-8",
                    )
                    if oversized_log:
                        with ci_log.open("r+b") as handle:
                            handle.truncate(16 * 1024 * 1024 + 1)
                progress = root / "progress.txt"
                progress.write_text("ok\n", encoding="utf-8")
                if oversized_progress:
                    with progress.open("r+b") as handle:
                        handle.truncate(16 * 1024 * 1024 + 1)
                github_output = root / "github-output"
                github_output.write_text("", encoding="utf-8")
                env = {
                    **os.environ,
                    "RUNNER_TEMP": str(root),
                    "CI_LOG": str(ci_log),
                    "CI_PROGRESS_FILE": str(progress),
                    "CI_LOG_DIR": str(log_dir),
                    "CI_ARTIFACT_DIR": str(artifact_dir),
                    "CI_SECRET_TEST": secret,
                    "GITHUB_OUTPUT": str(github_output),
                }
                result = subprocess.run(
                    ["bash", "-c", script],
                    env=env,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                log_text = (
                    ci_log.read_text(encoding="utf-8", errors="replace")
                    if ci_log.exists()
                    else ""
                )
                target_text = target.read_text(
                    encoding="utf-8",
                    errors="replace",
                )
                return result, log_text, target_text, secret

        normal, log_text, _, secret = run_case()
        self.assertEqual(normal.returncode, 0, normal.stderr)
        self.assertNotIn(secret, log_text)
        self.assertIn("[REDACTED]", log_text)

        oversized_log, _, _, _ = run_case(oversized_log=True)
        self.assertNotEqual(oversized_log.returncode, 0)
        self.assertIn("exceeds 16 MiB before scrub", oversized_log.stderr)

        oversized_progress, _, _, _ = run_case(oversized_progress=True)
        self.assertNotEqual(oversized_progress.returncode, 0)
        self.assertIn("exceeds 16 MiB before scrub", oversized_progress.stderr)

        symlinked, _, target_text, secret = run_case(symlink_log=True)
        self.assertNotEqual(symlinked.returncode, 0)
        self.assertIn("regular non-symlink file", symlinked.stderr)
        self.assertIn(secret, target_text)

    def test_repository_macos_operations_receive_fixed_apple_credentials_without_release_authority(self) -> None:
        secret_names = (
            "APPLE_TEAM_ID",
            "APP_STORE_CONNECT_KEY_ID",
            "APP_STORE_CONNECT_ISSUER_ID",
            "APP_STORE_CONNECT_API_KEY_P8_BASE64",
        )
        workflow_secrets = self.workflow["on"]["workflow_call"]["secrets"]
        for name in secret_names:
            self.assertIn(name, workflow_secrets)
            self.assertFalse(workflow_secrets[name]["required"])

        release_secrets = self.dispatch["jobs"]["repository_release"]["secrets"]
        validation_job = self.dispatch["jobs"]["repository"]
        validation_secrets = validation_job["secrets"]
        for name in secret_names:
            self.assertEqual(release_secrets[name], f"${{{{ secrets.{name} }}}}")
            self.assertEqual(
                validation_secrets[name],
                f"${{{{ needs.request.outputs.test_profile != 'quality' && secrets.{name} || '' }}}}",
            )
        self.assertNotIn("release_authorized", validation_job["with"])
        self.assertTrue(self.dispatch["jobs"]["repository_release"]["with"]["release_authorized"])

        plan = yaml.safe_load(
            (ROOT / ".github/workflows/repository-plan.yml").read_text(encoding="utf-8")
        )
        child_secrets = plan["jobs"]["execute"]["secrets"]
        for name in secret_names:
            expression = child_secrets[name]
            self.assertIn("matrix.host_os == 'macos'", expression)
            self.assertIn("inputs.operation != 'quality'", expression)
            self.assertIn(f"secrets.{name}", expression)

        execute_env = self.steps_by_name["Execute fixed repository-owned entrypoint"]["env"]
        expected_product_vars = {
            "CI_APPLE_TEAM_ID": "APPLE_TEAM_ID",
            "CI_APP_STORE_CONNECT_KEY_ID": "APP_STORE_CONNECT_KEY_ID",
            "CI_APP_STORE_CONNECT_ISSUER_ID": "APP_STORE_CONNECT_ISSUER_ID",
            "CI_APP_STORE_CONNECT_API_KEY_P8_BASE64": "APP_STORE_CONNECT_API_KEY_P8_BASE64",
        }
        for env_name, secret_name in expected_product_vars.items():
            expression = execute_env[env_name]
            self.assertNotIn("inputs.operation == 'release'", expression)
            self.assertIn("needs.resolve_host.outputs.host_os == 'macos'", expression)
            self.assertIn("inputs.operation != 'quality'", expression)
            self.assertIn(f"secrets.{secret_name}", expression)

        for scrub_step in (
            "Execute fixed repository-owned entrypoint",
            "Scrub configured CI secrets from private text evidence",
        ):
            scrub_env = self.steps_by_name[scrub_step]["env"]
            expected_scrub = {
                "CI_SECRET_APPLE_TEAM_ID": "APPLE_TEAM_ID",
                "CI_SECRET_APP_STORE_CONNECT_KEY_ID": "APP_STORE_CONNECT_KEY_ID",
                "CI_SECRET_APP_STORE_CONNECT_ISSUER_ID": "APP_STORE_CONNECT_ISSUER_ID",
                "CI_SECRET_APP_STORE_CONNECT_API_KEY": "APP_STORE_CONNECT_API_KEY_P8_BASE64",
            }
            for env_name, secret_name in expected_scrub.items():
                expression = scrub_env[env_name]
                self.assertNotIn("inputs.operation == 'release'", expression)
                self.assertIn("needs.resolve_host.outputs.host_os == 'macos'", expression)
                self.assertIn("inputs.operation != 'quality'", expression)
                self.assertIn(f"secrets.{secret_name}", expression)

        execute_script = self.steps_by_name["Execute fixed repository-owned entrypoint"]["run"]
        self.assertIn('if test "${HOST_OS}" = macos && test "${OPERATION}" = device-test; then', execute_script)
        self.assertIn('export HOME="${runner_home}"', execute_script)

        denied, _ = self.run_repository_request(
            operation="release",
            host_os="macos",
            semantic={"release_kind": "publish", "build_identity": "20260919.1"},
        )
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn("separately authorized Central caller", denied.stderr)


if __name__ == "__main__":
    unittest.main()
