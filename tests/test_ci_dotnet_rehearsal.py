"""The production-backup rehearsal gate of the .NET release route (IncomeTax #329)."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci"))
import ci_run_container_job as container  # noqa: E402
import ci_run_dotnet_rehearsal as gate  # noqa: E402

WORKFLOWS = ROOT / ".github/workflows"
BACKUP = ("BACKUP_S3_ENDPOINT", "BACKUP_S3_BUCKET", "BACKUP_S3_REGION", "BACKUP_S3_ACCESS_KEY_ID", "BACKUP_S3_SECRET_ACCESS_KEY")


def workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text())


def repo(directory: str, mode):
    root = Path(directory)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    if mode:
        (root / ".ci").mkdir()
        script = root / gate.SCRIPT
        script.write_text("#!/usr/bin/env bash\n")
        script.chmod(0o755 if mode == "100755" else 0o644)
        subprocess.run(["git", "-C", str(root), "add", "--chmod=" + ("+x" if mode == "100755" else "-x"), gate.SCRIPT], check=True)
    return root


class ResolutionTests(unittest.TestCase):
    def test_a_repository_without_the_script_is_unaffected(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertIsNone(gate.resolve_script(repo(directory, None)))

    def test_a_tracked_executable_script_resolves_and_anything_else_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(gate.resolve_script(repo(directory, "100755")), ".ci/production-backup-rehearsal.sh")
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(SystemExit):
                gate.resolve_script(repo(directory, "100644"))

    def test_main_reports_skipped_without_building_anything(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as work:
            root = repo(directory, None)
            output = Path(work) / "out"
            with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}), \
                    mock.patch.object(container, "prepare_image", side_effect=AssertionError("must not build")):
                self.assertEqual(gate.main(["--source", str(root), "--work-dir", work, "--log-dir", work, "--home", work]), 0)
            self.assertEqual(output.read_text(), "rehearsal=skipped\n")


class CredentialTests(unittest.TestCase):
    def test_four_values_are_required_and_the_region_is_optional(self):
        values, missing = gate.backup_credentials({})
        self.assertEqual(sorted(missing), sorted(["CI_BACKUP_S3_ENDPOINT", "CI_BACKUP_S3_BUCKET", "CI_BACKUP_S3_ACCESS_KEY_ID",
                                                  "CI_BACKUP_S3_SECRET_ACCESS_KEY"]))
        self.assertEqual(set(values), set(gate.NAMES))
        full = {"CI_SECRET_BACKUP_S3_" + n: "v-" + n for n in ("ENDPOINT", "BUCKET", "ACCESS_KEY_ID", "SECRET_ACCESS_KEY")}
        values, missing = gate.backup_credentials(full)
        self.assertEqual(missing, [])
        self.assertEqual(values["CI_BACKUP_S3_REGION"], "")
        self.assertEqual(values["CI_BACKUP_S3_SECRET_ACCESS_KEY"], "v-SECRET_ACCESS_KEY")

    def test_missing_credentials_fail_the_gate_without_running_the_container(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as work:
            root = repo(directory, "100755")
            output = Path(work) / "out"
            environ = {"GITHUB_OUTPUT": str(output)}
            with mock.patch.dict(os.environ, environ, clear=False), \
                    mock.patch.object(container, "prepare_image", side_effect=AssertionError("must not build")):
                for name in ("ENDPOINT", "BUCKET", "REGION", "ACCESS_KEY_ID", "SECRET_ACCESS_KEY"):
                    os.environ.pop("CI_SECRET_BACKUP_S3_" + name, None)
                self.assertEqual(gate.main(["--source", str(root), "--work-dir", work, "--log-dir", work, "--home", work]), 1)
            self.assertEqual(output.read_text(), "rehearsal=failed\n")
            self.assertIn("CI_BACKUP_S3_ENDPOINT", (Path(work) / "stage-rehearsal.log").read_text())

    def run_gate(self, exit_code, secret="s3cr3t-value-123"):
        captured = {}

        def fake_run(argv, source, env, logs):
            captured.update(argv=argv, env=env)
            for log in logs:
                log.add(f"restoring with {secret}\n".encode())
            return exit_code

        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as work:
            root = repo(directory, "100755")
            output = Path(work) / "out"
            environ = {"GITHUB_OUTPUT": str(output), "CI_SECRET_BACKUP_S3_ENDPOINT": "https://s3.example.test",
                       "CI_SECRET_BACKUP_S3_BUCKET": "bucket-x", "CI_SECRET_BACKUP_S3_ACCESS_KEY_ID": "AKIAEXAMPLE0123",
                       "CI_SECRET_BACKUP_S3_SECRET_ACCESS_KEY": secret}
            with mock.patch.dict(os.environ, environ), mock.patch.object(container, "prepare_image", return_value=True), \
                    mock.patch.object(gate.ci_run_job, "run_logged", side_effect=fake_run), \
                    mock.patch.object(gate, "socket_gid", return_value=999):
                code = gate.main(["--source", str(root), "--work-dir", work, "--log-dir", work, "--home", work])
            return code, output.read_text(), (Path(work) / "stage-rehearsal.log").read_text(), captured

    def test_a_passing_script_passes_and_the_credential_is_only_in_the_client_environment(self):
        code, output, log, captured = self.run_gate(0)
        self.assertEqual((code, output), (0, "rehearsal=passed\n"))
        argv, env = captured["argv"], captured["env"]
        self.assertEqual(argv[-2:], [container.IMAGE, "./.ci/production-backup-rehearsal.sh"])
        text = " ".join(argv)
        for value in ("s3cr3t-value-123", "AKIAEXAMPLE0123", "bucket-x", "s3.example.test", "CI_SECRET"):
            self.assertNotIn(value, text)
        for name in gate.NAMES:
            self.assertEqual(argv[argv.index(name) - 1], "-e")  # named without value
        self.assertEqual(env["CI_BACKUP_S3_SECRET_ACCESS_KEY"], "s3cr3t-value-123")
        self.assertFalse([k for k in env if k.startswith("CI_SECRET_")])
        self.assertEqual(env["CI_OPERATION"], "release")
        self.assertNotIn("s3cr3t-value-123", log)  # scrubbed from the log
        self.assertIn("restoring with", log)

    def test_any_non_zero_exit_fails_the_gate(self):
        for exit_code in (2, 130, 143, 1):
            code, output, _, _ = self.run_gate(exit_code)
            self.assertEqual((code, output), (1, "rehearsal=failed\n"))

    def test_the_container_is_the_fixed_one(self):
        _, _, _, captured = self.run_gate(0)
        argv = captured["argv"]
        for flag in ("--rm", "--init", "host", "no-new-privileges", "linux/amd64", "/var/run/docker.sock:/var/run/docker.sock"):
            self.assertIn(flag, argv)
        self.assertNotIn("--privileged", argv)


class WorkflowTests(unittest.TestCase):
    def test_the_gate_sits_between_the_ladder_and_the_release_stage(self):
        entry = workflow("ci-ecosystem.yml")
        job = entry["jobs"]["rehearsal"]
        self.assertEqual(job["uses"], "./.github/workflows/ci-dotnet-rehearsal-stage.yml")
        self.assertEqual(job["needs"], ["plan", "dotnet"])
        self.assertIn("contains(fromJSON(needs.plan.outputs.stages), 'release')", job["if"])  # release operation only
        self.assertIn("needs.dotnet.result == 'success'", job["if"])  # after the full ladder
        self.assertEqual(set(entry["jobs"]["release"]["needs"]), {"plan", "stages", "dotnet", "rehearsal"})
        self.assertIn("needs.rehearsal.result == 'success'", entry["jobs"]["release"]["if"])  # skipped job is not success

    def test_the_backup_credential_reaches_only_the_gate(self):
        entry = workflow("ci-ecosystem.yml")
        self.assertEqual({k for k in entry["jobs"]["rehearsal"]["secrets"] if k.startswith("BACKUP_S3_")}, set(BACKUP))
        for name in ("plan", "stages", "dotnet", "release"):
            self.assertNotIn("BACKUP_S3", yaml.safe_dump(entry["jobs"][name]), name)
        self.assertNotIn("BACKUP_S3", (WORKFLOWS / "ci-dotnet-stage.yml").read_text())
        self.assertNotIn("BACKUP_S3", (WORKFLOWS / "ci-oci-release-stage.yml").read_text())
        called = workflow("ci-dotnet-rehearsal-stage.yml")
        steps = called["jobs"]["rehearsal"]["steps"]
        holders = [s["name"] for s in steps if "BACKUP_S3" in yaml.safe_dump(s)]
        self.assertEqual(holders, ["Run the rehearsal in the fixed .NET container (only when the repository has the script)"])
        run = next(s for s in steps if s.get("id") == "run")
        for name in BACKUP:
            self.assertEqual(run["env"]["CI_SECRET_" + name], "${{ secrets." + name + " }}")
        self.assertIn("ci_run_dotnet_rehearsal.py", run["run"])
        text = (WORKFLOWS / "ci-dotnet-rehearsal-stage.yml").read_text()
        for forbidden in ("secrets: inherit", "FORGEJO_REGISTRY_TOKEN", "setup-dotnet", "container:"):
            self.assertNotIn(forbidden, text)
        secrets = (called.get("on") or called[True])["workflow_call"]["secrets"]
        for name in BACKUP:
            self.assertFalse(secrets[name]["required"])  # a repository without the script needs none

    def test_the_gate_reports_its_result_as_static_steps(self):
        names = [s.get("name") for s in workflow("ci-dotnet-rehearsal-stage.yml")["jobs"]["rehearsal"]["steps"]]
        for name in ("rehearsal passed", "rehearsal failed", "rehearsal skipped"):
            self.assertIn(name, names)

    def test_the_broker_allow_list_files_are_untouched(self):
        # the gate is a reusable workflow of ci-dotnet.yml, not a new dispatchable workflow
        self.assertNotIn("workflow_dispatch", (workflow("ci-dotnet-rehearsal-stage.yml").get("on") or workflow("ci-dotnet-rehearsal-stage.yml")[True]))


if __name__ == "__main__":
    unittest.main()
