"""The restored native workflows store their CI log under logs/<project>/<request_id>/<stage>/ (AS ci-workflows#1228).

agent-runner reads a stage log only from that folder of the Agent State log store; the stage is the broker
operation the entry workflow's dispatch job is named after (ci-xcode.yml / ci-gradle.yml).
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
sys.path.insert(0, str(ROOT / "scripts/ci"))


def load(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    loaded = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = loaded
    spec.loader.exec_module(loaded)
    return loaded


s3_put = module(ROOT / "scripts/ci/s3_put.py", "s3_put_for_log_stage")
checkpoint = module(ROOT / "scripts/ci/repository_log_checkpoint.py", "checkpoint_for_log_stage")


def log_uploads(workflow: dict) -> list[dict]:
    return [
        step
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if str(step.get("uses", "")).startswith("StreamScapeTV/ci-workflows/actions/s3-upload@")
        and step["with"]["kind"] == "logs"
    ]


class RestoredLogStageTests(unittest.TestCase):
    def test_entry_workflows_name_the_dispatch_job_after_the_operation(self) -> None:
        for name in ("ci-xcode.yml", "ci-gradle.yml"):
            dispatch = load(name)["jobs"]["dispatch"]
            self.assertEqual(dispatch["name"], "${{ inputs.operation }}")
            self.assertEqual(dispatch["with"]["operation"], "${{ inputs.operation }}")

    def test_every_restored_log_upload_has_a_stage_folder(self) -> None:
        expected = {
            "repository.yml": "${{ inputs.log_stage || inputs.operation }}",
            "android.yml": "${{ inputs.log_stage }}",
            "apple.yml": "${{ inputs.log_stage }}",
            "apple-binary.yml": "${{ inputs.log_stage }}",
            "apple-swiftpm.yml": "${{ inputs.log_stage }}",
            "maven.yml": "${{ inputs.log_stage }}",
        }
        for name, stage in expected.items():
            with self.subTest(workflow=name):
                uploads = log_uploads(load(name))
                self.assertTrue(uploads)
                for step in uploads:
                    self.assertEqual(step["with"]["stage"], stage, step.get("name"))

    def test_release_only_workflows_default_the_stage_to_release(self) -> None:
        for name in ("android.yml", "apple.yml", "apple-binary.yml", "apple-swiftpm.yml", "maven.yml"):
            with self.subTest(workflow=name):
                log_stage = load(name)["on"]["workflow_call"]["inputs"]["log_stage"]
                self.assertEqual(log_stage["type"], "string")
                self.assertEqual(log_stage["default"], "release")

    def test_store_logs_and_checkpoints_have_distinct_owned_names(self) -> None:
        for name in ("android.yml", "apple.yml"):
            uploads = [step for step in log_uploads(load(name)) if step["with"]["content_type"] == "text/plain"]
            expected_name = "apple-checkpoint.log" if name == "apple.yml" else "final.log"
            final = [step for step in uploads if step["with"]["file_name"] == expected_name]
            with self.subTest(workflow=name):
                # Android owns final.log; Apple owns a separate checkpoint seed, with its final log in Loki.
                self.assertEqual(len(final), 1)

    def test_repository_plan_threads_the_operation_and_final_name_of_a_single_os_plan(self) -> None:
        plan = load("repository-plan.yml")
        self.assertEqual(plan["jobs"]["plan"]["outputs"]["single_os"], "${{ steps.plan.outputs.single_os }}")
        execute = plan["jobs"]["execute"]["with"]
        # ci-workflows #1234: each matrix child names its log folder (lint for the parallel lint job) and whether it is final.log
        self.assertEqual(execute["log_stage"], "${{ matrix.log_stage }}")
        self.assertEqual(execute["log_final_name"], "${{ matrix.log_final }}")
        script = next(step["run"] for step in plan["jobs"]["plan"]["steps"] if step.get("id") == "plan")
        self.assertIn("""single_os="$(jq -r 'length == 1' <<<"${os_json}")\"""", script)
        for operating_systems, single in ((["macos"], "true"), (["linux"], "true"), (["macos", "linux"], "false")):
            result = subprocess.run(
                ["jq", "-r", "length == 1"], input=json.dumps(operating_systems), text=True, capture_output=True, check=True
            )
            self.assertEqual(result.stdout.strip(), single)

    def test_dispatch_hands_repository_plan_the_broker_operation(self) -> None:
        dispatch = load("central-ci-dispatch.yml")["jobs"]
        self.assertEqual(dispatch["repository"]["with"]["operation"], "${{ needs.request.outputs.test_profile }}")
        self.assertEqual(dispatch["repository_release"]["with"]["operation"], "release")
        resolver = (ROOT / "scripts/ci/central_ci_request.py").read_text(encoding="utf-8")
        self.assertIn('workflow_key, test_profile = "validation.repository", operation', resolver)

    def test_library_package_release_logs_all_land_in_the_release_stage(self) -> None:
        jobs = load("library-package-release.yml")["jobs"]
        for name in ("readiness", "release_prepare", "maven"):
            self.assertEqual(jobs[name]["with"]["log_stage"], "release", name)
            self.assertNotIn("log_final_name", jobs[name]["with"])
        self.assertNotIn("log_stage", jobs["apple_swiftpm"]["with"])  # input default: release

    def test_stage_keys_are_the_layout_the_runner_reads_and_the_checkpoint_accepts(self) -> None:
        request_id = "16fb9bbf-fc13-4174-b0a4-6b2b545e8c66"
        key = s3_put.object_key("logs", "StreamScapeTV/example-app", request_id, "final.log", "test")
        self.assertEqual(key, f"logs/example-app/{request_id}/test/final.log")
        self.assertIsNotNone(checkpoint.OBJECT_KEY_PATTERN.fullmatch(key))
        multi = s3_put.object_key("logs", "StreamScapeTV/example-service", request_id, "1-1-repository-full-linux.txt", "full")
        self.assertIsNotNone(checkpoint.OBJECT_KEY_PATTERN.fullmatch(multi))
        self.assertIsNotNone(re.fullmatch(r"logs/example-service/[0-9a-f-]+/full/[^/]+\.txt", multi))


if __name__ == "__main__":
    unittest.main()
