"""The .NET container workflow (ci-dotnet.yml, ci-workflows #1302): repository .ci scripts in a Central-fixed container."""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci"))
import ci_run_container_job as job  # noqa: E402
import ci_validate_inputs as validate  # noqa: E402

CONTRACT = json.loads((ROOT / "contracts/repository-ci-v1.json").read_text())
WORKFLOWS = ROOT / ".github/workflows"


def workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text())


def request(operation: str, options: dict | None = None):
    return validate.validate(contract=CONTRACT, ecosystem="dotnet", request_id="req-0123456789", repository="StreamScapeTV/example-app",
                             ref="main", is_tag="false", operation=operation, options_raw=json.dumps(options or {}))


class ValidationTests(unittest.TestCase):
    def test_the_ladder_is_lint_build_test_full(self):
        expected = {"lint": ["lint"], "build": ["lint", "build"], "test": ["lint", "build", "test"],
                    "full": ["lint", "build", "test", "full"]}
        for operation, stages in expected.items():
            self.assertEqual(request(operation)["stages"], stages)

    def test_ui_test_and_foreign_operations_are_not_operations(self):
        for operation in ("ui-test", "quality", "device-test", "rm -rf /"):
            with self.assertRaises(SystemExit):
                request(operation)

    def test_release_runs_the_whole_ladder_then_release_from_a_tag_only(self):
        tag = dict(contract=CONTRACT, ecosystem="dotnet", request_id="req-0123456789", repository="StreamScapeTV/example-app",
                   ref="1.2.3", is_tag="true", operation="release", options_raw="{}")
        self.assertEqual(validate.validate(**tag)["stages"], ["lint", "build", "test", "full", "release"])
        self.assertNotIn("release_options", validate.validate(**tag))
        for refused in ({"is_tag": "false", "ref": "main"}, {"is_tag": "false", "ref": "1.2.3"}):
            with self.assertRaises(SystemExit):
                validate.validate(**{**tag, **refused})
        # other ecosystems keep their own rules (a Node release from main is still accepted by plan)
        node = {**tag, "ecosystem": "node", "is_tag": "false", "ref": "main"}
        self.assertEqual(validate.validate(**node)["stages"], ["lint", "test", "build", "release"])

    def test_only_reviewed_semantic_options_are_accepted(self):
        self.assertEqual(request("test", {"build_configuration": "release", "test_selectors": ["INT-API-001"]})["options"],
                         {"build_configuration": "release", "test_selectors": ["INT-API-001"]})
        for options in ({"command": "ls"}, {"image": "evil"}, {"env": {"A": "b"}}, {"secret_name": "X"}, {"scheme": "App"}):
            with self.assertRaises(SystemExit):
                request("full", options)


class LadderTests(unittest.TestCase):
    def run_ladder(self, stages, top, scripts, failing=()):
        ran = []

        def run_stage(stage):
            ran.append(stage)
            return 1 if stage in failing else 0

        commands = {stage: (f".ci/{stage}.sh" if stage in scripts else None) for stage in stages}
        return job.run_ladder(stages, top, commands, run_stage), ran

    def test_a_missing_lower_script_is_skipped_and_a_missing_top_script_fails(self):
        results, ran = self.run_ladder(["lint", "build", "test"], "test", {"build", "test"})
        self.assertEqual(results, {"lint": "skipped", "build": "passed", "test": "passed"})
        self.assertEqual(ran, ["build", "test"])
        results, _ = self.run_ladder(["lint", "build"], "build", set())
        self.assertEqual(results, {"lint": "skipped", "build": "failed"})
        self.assertFalse(job.request_ok(["lint", "build"], results, "build"))

    def test_a_failed_lint_is_a_warning_and_never_blocks(self):
        results, ran = self.run_ladder(["lint", "build"], "build", {"lint", "build"}, failing={"lint"})
        self.assertEqual(results, {"lint": "failed", "build": "passed"})
        self.assertTrue(job.request_ok(["lint", "build"], results, "build"))
        self.assertFalse(job.request_ok(["lint"], {"lint": "failed"}, "lint"))

    def test_a_failed_build_stops_the_later_stages(self):
        results, ran = self.run_ladder(["lint", "build", "test", "full"], "full", {"build", "test", "full"}, failing={"build"})
        self.assertEqual(results, {"lint": "skipped", "build": "failed", "test": "skipped", "full": "skipped"})
        self.assertEqual(ran, ["build"])
        self.assertFalse(job.request_ok(["lint", "build", "test", "full"], results, "full"))


class ScriptResolutionTests(unittest.TestCase):
    def repo(self, directory: str, mode: str):
        root = Path(directory)
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        (root / ".ci").mkdir()
        (root / ".ci/build.sh").write_text("#!/usr/bin/env bash\n")
        (root / ".ci/build.sh").chmod(0o755 if mode == "100755" else 0o644)
        subprocess.run(["git", "-C", str(root), "add", "--chmod=" + ("+x" if mode == "100755" else "-x"), ".ci/build.sh"], check=True)
        return root

    def test_a_tracked_executable_script_resolves_and_others_do_not(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.repo(directory, "100755")
            self.assertEqual(job.resolve_script(root, "build"), ".ci/build.sh")
            self.assertIsNone(job.resolve_script(root, "test"))
        with tempfile.TemporaryDirectory() as directory:
            root = self.repo(directory, "100644")
            with self.assertRaises(SystemExit):
                job.resolve_script(root, "build")


class DockerRunTests(unittest.TestCase):
    def argv(self):
        return job.docker_run_argv(source=Path("/w/source"), work_dir=Path("/w/ci-work"), home="/w/home", relative=".ci/test.sh",
                                   stage="test", uid=1001, gid=118, socket_gid=999, extra_env={})

    def test_the_command_is_fixed_and_runs_the_tracked_script_in_the_fixed_image(self):
        argv = self.argv()
        self.assertEqual(argv[:2], ["docker", "run"])
        self.assertEqual(argv[-2:], [job.IMAGE, "./.ci/test.sh"])
        for flag in ("--rm", "--init", "--network", "host", "--group-add", "999", "no-new-privileges", "1001:118", "linux/amd64"):
            self.assertIn(flag, argv)
        self.assertIn("/var/run/docker.sock:/var/run/docker.sock", argv)
        self.assertNotIn("--privileged", argv)

    def test_no_secret_value_or_secret_name_reaches_the_container(self):
        text = " ".join(self.argv())
        self.assertNotIn("SECRET", text)
        self.assertNotIn("TOKEN", text)
        for name in job.PASSED_NAMES:
            self.assertFalse(name.startswith("CI_SECRET_"))
        # a name without value: the docker client reads it from its own (already scrubbed) environment
        self.assertEqual(self.argv()[self.argv().index("CI_INPUTS_JSON") - 1], "-e")


class WorkflowTests(unittest.TestCase):
    def test_entry_inputs_match_the_other_ecosystems_and_expose_no_command_surface(self):
        entry = workflow("ci-dotnet.yml")
        node = workflow("ci-node.yml")
        on = entry.get("on") or entry[True]
        self.assertEqual(set(on["workflow_dispatch"]["inputs"]), set((node.get("on") or node[True])["workflow_dispatch"]["inputs"]))
        self.assertEqual(set(entry["jobs"]), {"plan", "dotnet", "release"})
        self.assertEqual(entry["jobs"]["dotnet"]["uses"], "./.github/workflows/ci-dotnet-stage.yml")
        self.assertIn("--ecosystem dotnet", (WORKFLOWS / "ci-dotnet.yml").read_text())
        self.assertEqual(entry["jobs"]["dotnet"]["secrets"], {k: v for k, v in node["jobs"]["node"]["secrets"].items()})

    def test_release_is_the_central_oci_stage_exactly_as_python_and_node_call_it(self):
        entry, python = workflow("ci-dotnet.yml"), workflow("ci-python.yml")
        release = entry["jobs"]["release"]
        self.assertEqual(release["uses"], "./.github/workflows/ci-oci-release-stage.yml")
        self.assertEqual(release["uses"], python["jobs"]["release"]["uses"])
        self.assertEqual(release["with"], python["jobs"]["release"]["with"])
        self.assertEqual(release["secrets"], python["jobs"]["release"]["secrets"])
        self.assertEqual(release["needs"], ["plan", "dotnet"])
        self.assertIn("needs.dotnet.result == 'success'", release["if"])
        self.assertIn("'release'", release["if"])
        self.assertIn("!cancelled()", release["if"])
        # the stages job never receives the release stage, and a release decides on the full ladder
        text = (WORKFLOWS / "ci-dotnet.yml").read_text()
        self.assertIn('map(select(. != "release"))', text)
        self.assertIn("inputs.operation == 'release' && 'full' || inputs.operation", text)
        # the registry write credential exists only in the release job
        self.assertNotIn("FORGEJO_REGISTRY_TOKEN", yaml.safe_dump(entry["jobs"]["dotnet"]))
        self.assertNotIn("FORGEJO_REGISTRY_TOKEN", (WORKFLOWS / "ci-dotnet-stage.yml").read_text())

    def test_the_stage_workflow_installs_no_language_toolchain_and_never_inherits_secrets(self):
        text = (WORKFLOWS / "ci-dotnet-stage.yml").read_text()
        for forbidden in ("setup-dotnet", "setup-node", "setup-java", "setup-python", "secrets: inherit", "container:", "FORGEJO_REGISTRY_TOKEN"):
            self.assertNotIn(forbidden, text)
        steps = workflow("ci-dotnet-stage.yml")["jobs"]["stages"]["steps"]
        run = next(step for step in steps if step.get("id") == "run")
        self.assertIn("ci_run_container_job.py", run["run"])
        for stage in ("lint", "build", "test", "full"):
            names = [s.get("name") for s in steps]
            for name in (f"stage {stage} requested", f"stage {stage} passed", f"stage {stage} failed", f"stage {stage} skipped",
                         f"Start live log stream to Loki ({stage})", f"Stop live log stream and flush the rest ({stage})"):
                self.assertIn(name, names)
        self.assertIn("always()", next(s for s in steps if s["name"].startswith("Stop live log"))["if"])
        stage_secrets = workflow("ci-dotnet-stage.yml")["on" if "on" in workflow("ci-dotnet-stage.yml") else True]["workflow_call"]["secrets"]
        node_secrets = workflow("ci-node-stage.yml")["on" if "on" in workflow("ci-node-stage.yml") else True]["workflow_call"]["secrets"]
        self.assertEqual(stage_secrets, node_secrets)

    def test_the_toolchain_profile_is_pinned(self):
        text = (ROOT / "scripts/ci/dotnet-container/Dockerfile").read_text()
        self.assertRegex(text, r"(?m)^FROM mcr\.microsoft\.com/dotnet/sdk@sha256:[0-9a-f]{64}$")
        self.assertEqual(len(re.findall(r"ARG (?:NODE|HELM)_SHA256=[0-9a-f]{64}", text)), 2)
        self.assertEqual(text.count("sha256sum --check --strict"), 2)

    def test_the_new_files_are_inventoried(self):
        inventory = yaml.safe_load((ROOT / "INVENTORY.yaml").read_text())
        self.assertEqual(inventory["workflows"]["ci_dotnet"], ".github/workflows/ci-dotnet.yml")
        self.assertEqual(inventory["workflows"]["ci_dotnet_stage"], ".github/workflows/ci-dotnet-stage.yml")
        self.assertEqual(inventory["scripts"]["ci_run_container_job"], "scripts/ci/ci_run_container_job.py")
        self.assertIn("ci-dotnet.yml", (WORKFLOWS / "self-check.yml").read_text())
        for name in ("ci-dotnet.yml", "ci-dotnet-stage.yml"):
            text = (WORKFLOWS / name).read_text()
            for forbidden in ("MIRROR", "CF_ACCESS", "AGENT_STATE", "/rest/v1/"):
                self.assertNotIn(forbidden, text)


if __name__ == "__main__":
    unittest.main()
