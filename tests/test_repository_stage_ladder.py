"""Hosted Gradle stage ladder and develop-only cache warm-up (AS#1229, owner decision 429)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/repository.yml"
WARMUP = ROOT / ".github/workflows/gradle-develop-warmup.yml"
CONTRACT = ROOT / "contracts/repository-ci-v1.json"


def _outputs(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        name, _, value = line.partition("=")
        values[name] = value
    return values


class StageLadderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        cls.steps = {s.get("name"): s for s in workflow["jobs"]["execute"]["steps"] if s.get("name")}

    def request(self, operation: str, *, parent: str = "repository-plan", host_os: str = "linux",
                semantic: dict | None = None, lane: str = "all") -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as td:
            output = Path(td) / "out"
            output.write_text("", encoding="utf-8")
            result = subprocess.run(
                ["bash", "-c", self.steps["Validate bounded repository operation"]["run"]],
                cwd=ROOT,
                env={**os.environ, "OPERATION": operation, "HOST_OS": host_os,
                     "RAW_SEMANTIC_INPUTS": json.dumps(semantic or {}), "RELEASE_AUTHORIZED": "false",
                     "SOURCE_IS_TAG": "false", "PARENT": parent, "LANE": lane,
                     "CALLER_REPOSITORY": "StreamScapeTV/ci-workflows", "CALLER_REF": "refs/heads/main",
                     "CONTRACT": str(CONTRACT), "GITHUB_OUTPUT": str(output)},
                text=True, capture_output=True, check=False,
            )
            result.outputs = _outputs(output)  # type: ignore[attr-defined]
            return result

    def test_ladder_follows_the_runner_order_for_hosted_gradle(self) -> None:
        # ci-workflows #1234 (owner, 1 Dec 2026): build first, test, full and ui-test reuse it.
        expected = {
            "lint": "lint=.ci/lint.sh",
            "build": "lint=.ci/lint.sh build=.ci/build.sh",
            "test": "lint=.ci/lint.sh build=.ci/build.sh test=.ci/test.sh",
            "full": "lint=.ci/lint.sh build=.ci/build.sh test=.ci/test.sh full=.ci/test-full.sh",
            "ui-test": "lint=.ci/lint.sh build=.ci/build.sh test=.ci/test.sh ui-test=.ci/test-ui.sh",
        }
        for operation, ladder in expected.items():
            with self.subTest(operation=operation):
                result = self.request(operation)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.outputs["stage_ladder"], ladder)

    def test_lanes_split_lint_into_its_own_job(self) -> None:
        main = {
            "build": "build=.ci/build.sh",
            "test": "build=.ci/build.sh test=.ci/test.sh",
            "full": "build=.ci/build.sh full=.ci/test-full.sh",
            "ui-test": "build=.ci/build.sh test=.ci/test.sh ui-test=.ci/test-ui.sh",
            "lint": "lint=.ci/lint.sh",
        }
        for operation, ladder in main.items():
            with self.subTest(lane="main", operation=operation):
                result = self.request(operation, lane="main")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.outputs["stage_ladder"], ladder)
            with self.subTest(lane="lint", operation=operation):
                result = self.request(operation, lane="lint")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.outputs["stage_ladder"], "lint=.ci/lint.sh")
        for lane, host_os, parent in (("bogus", "linux", "repository-plan"), ("lint", "macos", "repository-plan"), ("main", "linux", "")):
            with self.subTest(lane=lane, host_os=host_os, parent=parent):
                self.assertNotEqual(self.request("test", lane=lane, host_os=host_os, parent=parent).returncode, 0)

    def test_plan_matrix_runs_lint_in_parallel_only_for_linux_validation_above_lint(self) -> None:
        plan = yaml.safe_load((ROOT / ".github/workflows/repository-plan.yml").read_text(encoding="utf-8"))
        script = next(s["run"] for s in plan["jobs"]["plan"]["steps"] if s.get("id") == "plan")
        program = script[script.index("jq -cn --argjson operating_systems"):].split("'", 1)[1].rsplit("')\"", 1)[0]
        def matrix(operation: str, systems: list[str]) -> list[dict]:
            single = "true" if len(systems) == 1 else "false"
            out = subprocess.run(["jq", "-cn", "--argjson", "operating_systems", json.dumps(systems), "--arg", "operation", operation,
                                  "--argjson", "single", single, program], text=True, capture_output=True, check=True)
            return json.loads(out.stdout)["include"]
        self.assertEqual(matrix("test", ["linux"]), [
            {"host_os": "linux", "lane": "lint", "log_stage": "lint", "log_final": True},
            {"host_os": "linux", "lane": "main", "log_stage": "test", "log_final": True}])
        self.assertEqual(matrix("lint", ["linux"]), [{"host_os": "linux", "lane": "all", "log_stage": "lint", "log_final": True}])
        for host in ("linux", "macos"):
            self.assertEqual(matrix("quality", [host]), [{"host_os": host, "lane": "all", "log_stage": "quality", "log_final": True}])
        self.assertEqual(matrix("full", ["macos"]), [{"host_os": "macos", "lane": "all", "log_stage": "full", "log_final": True}])
        self.assertEqual(matrix("full", ["linux"]), [{"host_os": "linux", "lane": "main", "log_stage": "full", "log_final": True}], "full lints and tests itself: one job")
        self.assertEqual([m["lane"] for m in matrix("build", ["linux", "macos"])], ["lint", "main", "all"])
        self.assertEqual([m["log_final"] for m in matrix("build", ["linux", "macos"])], [True, False, False])
        execute = plan["jobs"]["execute"]["with"]
        self.assertEqual((execute["lane"], execute["log_stage"], execute["log_final_name"]), ("${{ matrix.lane }}", "${{ matrix.log_stage }}", "${{ matrix.log_final }}"))

    def test_the_lint_job_gets_only_the_capabilities_lint_needs(self) -> None:
        workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        step = next(s for s in workflow["jobs"]["execute"]["steps"] if "PY_CAPABILITIES" in s.get("run", ""))
        self.assertEqual(step["env"]["LANE"], "${{ inputs.lane }}")
        def caps(lane: str) -> dict[str, str]:
            with tempfile.TemporaryDirectory() as td:
                out = Path(td) / "out"; out.write_text("", encoding="utf-8")
                subprocess.run(["bash", "-c", step["run"]], env={**os.environ, "PARENT": "repository-plan", "SOURCE_REPOSITORY": "example/app",
                               "OPERATION": "test", "STAGE_LADDER": "lint=.ci/lint.sh", "HOST_OS": "linux", "LANE": lane, "GITHUB_OUTPUT": str(out)}, check=True)
                return _outputs(out)
        self.assertEqual(caps("lint")["integration_test_fixtures"], "false")
        self.assertEqual(caps("all")["integration_test_fixtures"], "true")

    def test_quality_does_not_get_fixture_or_publication_capabilities(self) -> None:
        workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        step = next(s for s in workflow["jobs"]["execute"]["steps"] if "PY_CAPABILITIES" in s.get("run", ""))
        for host in ("linux", "macos"):
            with self.subTest(host=host), tempfile.TemporaryDirectory() as td:
                out = Path(td) / "out"
                out.write_text("", encoding="utf-8")
                subprocess.run(["bash", "-c", step["run"]], env={**os.environ, "PARENT": "repository-plan",
                               "SOURCE_REPOSITORY": "example/app", "OPERATION": "quality",
                               "STAGE_LADDER": "quality=central:quality_report", "HOST_OS": host,
                               "LANE": "all", "GITHUB_OUTPUT": str(out)}, check=True)
                capabilities = _outputs(out)
                for name in ("integration_test_fixtures", "registry_oci_publish", "apple_physical_device",
                             "backup_s3_read", "protected_deployed_conformance"):
                    self.assertEqual(capabilities[name], "false", name)

    def test_only_the_main_lane_saves_the_develop_gradle_cache(self) -> None:
        run = self.steps["Resolve bounded Gradle cache identity"]
        self.assertEqual(run["env"]["LANE"], "${{ inputs.lane }}")
        self.assertIn('environ.get("LANE", "all") != "lint"', run["run"])

    def test_ladder_is_single_stage_outside_hosted_gradle_repository_plan(self) -> None:
        for operation, parent, host_os in (
            ("build", "repository-plan", "macos"),
            ("full", "library-package", "linux"),
            ("build", "", "linux"),
        ):
            with self.subTest(operation=operation, parent=parent, host_os=host_os):
                result = self.request(operation, parent=parent, host_os=host_os)
                self.assertEqual(result.returncode, 0, result.stderr)
                entry = json.loads(CONTRACT.read_text())["adoption"]["fixedEntrypoints"][operation]
                self.assertEqual(result.outputs["stage_ladder"], f"{operation}={entry}")

    def test_quality_is_one_fixed_report_only_stage_on_both_hosts(self) -> None:
        for host in ("linux", "macos"):
            with self.subTest(host=host):
                result = self.request("quality", host_os=host)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.outputs["stage_ladder"], "quality=central:quality_report")
                self.assertEqual(json.loads(result.outputs["semantic_inputs_json"])["inputs"], {})
                self.assertNotEqual(self.request("quality", host_os=host, semantic={"product_target": "App"}).returncode, 0)
        for lane in ("lint", "main"):
            self.assertNotEqual(self.request("quality", lane=lane).returncode, 0)

    def test_only_the_requested_stage_gets_the_request_inputs(self) -> None:
        result = self.request("ui-test", semantic={"ui_mode": "smoke"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.outputs["semantic_inputs_json"])["inputs"], {"ui_mode": "smoke"})
        script = self.steps["Execute fixed repository-owned entrypoint"]["run"]
        self.assertIn('export CI_INPUTS_JSON=\'{"inputs":{},"schemaVersion":1}\'', script)

    def source_identity(self, root: Path, ladder: str, entrypoint: str) -> subprocess.CompletedProcess[str]:
        output = root / "out"
        output.write_text("", encoding="utf-8")
        result = subprocess.run(
            ["bash", "-c", self.steps["Verify exact source and fixed tracked entrypoint"]["run"]],
            cwd=root,
            env={**os.environ, "ENTRYPOINT": entrypoint, "STAGE_LADDER": ladder,
                 "EXPECTED_SOURCE_SHA": "", "GITHUB_WORKSPACE": str(root), "GITHUB_OUTPUT": str(output)},
            text=True, capture_output=True, check=False,
        )
        result.outputs = _outputs(output)  # type: ignore[attr-defined]
        return result

    def make_source(self, root: Path, scripts: dict[str, str], *, mode: int = 0o755) -> None:
        source = root / "source"
        (source / ".ci").mkdir(parents=True)
        for name, body in scripts.items():
            path = source / ".ci" / name
            path.write_text(f"#!/bin/bash\n{body}\n", encoding="utf-8")
            path.chmod(mode)
        git = ["git", "-C", str(source), "-c", "user.email=t@example.invalid", "-c", "user.name=t"]
        subprocess.run(git + ["init", "-q"], check=True)
        subprocess.run(git + ["add", "."], check=True)
        subprocess.run(git + ["commit", "-q", "-m", "fixture"], check=True)

    def test_lower_stage_without_tracked_entrypoint_is_skipped_and_named(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.make_source(root, {"test.sh": "exit 0", "build.sh": "exit 0"})
            result = self.source_identity(
                root, "lint=.ci/lint.sh test=.ci/test.sh build=.ci/build.sh", ".ci/build.sh")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.outputs["stage_ladder"], "test=.ci/test.sh build=.ci/build.sh")
            self.assertEqual(result.outputs["skipped_stages"], "lint")

    def test_lower_stage_that_is_not_executable_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.make_source(root, {"build.sh": "exit 0"})
            lint = root / "source/.ci/lint.sh"
            lint.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
            lint.chmod(0o644)
            subprocess.run(["git", "-C", str(root / "source"), "add", "."], check=True)
            subprocess.run(["git", "-C", str(root / "source"), "-c", "user.email=t@example.invalid",
                            "-c", "user.name=t", "commit", "-q", "-m", "lint"], check=True)
            result = self.source_identity(root, "lint=.ci/lint.sh build=.ci/build.sh", ".ci/build.sh")
            self.assertEqual(result.returncode, 2)
            self.assertIn("stage lint entrypoint must be a tracked regular executable file", result.stderr)

    def execute(self, root: Path, operation: str, ladder: str) -> tuple[subprocess.CompletedProcess[str], str]:
        step = self.steps["Execute fixed repository-owned entrypoint"]
        (root / "central-ci").symlink_to(ROOT, target_is_directory=True)
        log = root / "private.log"
        log.write_text("", encoding="utf-8")
        (root / "logs").mkdir()
        (root / "artifacts").mkdir()
        entrypoint = ladder.split()[-1].partition("=")[2]
        env = {**os.environ, **{key: "" for key in step["env"]},
               "OPERATION": operation, "HOST_OS": "linux", "HOST_CLASS": "hosted",
               "ENTRYPOINT": entrypoint, "STAGE_LADDER": ladder, "SKIPPED_STAGES": "",
               "NORMALIZED_INPUTS": '{"inputs":{"ui_mode":"smoke"},"schemaVersion":1}',
               "AUTH_ENABLED": "false", "CHECKPOINT_ENABLED": "false",
               "RUNNER_TEMP": str(root), "GITHUB_WORKSPACE": str(root),
               "CI_LOG": str(log), "CI_LOG_DIR": str(root / "logs"),
               "CI_ARTIFACT_DIR": str(root / "artifacts"), "CI_PROGRESS_FILE": str(root / "progress"),
               "GITHUB_OUTPUT": str(root / "outputs"), "GITHUB_STEP_SUMMARY": str(root / "summary")}
        result = subprocess.run(["bash", "-c", step["run"]], cwd=root, env=env,
                                capture_output=True, text=True, timeout=30)
        return result, log.read_text(encoding="utf-8")

    def test_stages_run_in_order_with_their_own_operation_and_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            body = 'echo "ran ${CI_OPERATION} ${CI_INPUTS_JSON}"'
            self.make_source(root, {"lint.sh": body, "test.sh": body, "build.sh": body, "test-ui.sh": body})
            result, log = self.execute(
                root, "ui-test",
                "lint=.ci/lint.sh test=.ci/test.sh build=.ci/build.sh ui-test=.ci/test-ui.sh")
            self.assertEqual(result.returncode, 0, result.stderr)
            empty = '{"inputs":{},"schemaVersion":1}'
            ran = [line for line in log.splitlines() if line.startswith("ran ")]
            self.assertEqual(ran, [f"ran lint {empty}", f"ran test {empty}", f"ran build {empty}",
                                   'ran ui-test {"inputs":{"ui_mode":"smoke"},"schemaVersion":1}'])
            self.assertLess(log.index("## stage lint"), log.index("## stage ui-test"))
            self.assertIn("===== stage-results =====", log)
            for stage in ("lint", "test", "build", "ui-test"):
                self.assertRegex(log, rf"\n{stage} exit=0 seconds=\d+\n")
            self.assertIn("ui-test exit=0", (root / "summary").read_text())
            self.assertIn("stage_results=lint exit=0", (root / "outputs").read_text())

    def execute_quality(self, root: Path, files: dict[str, str], stub_exit: int, *, upload: bool = True):
        """Runs the quality stage with a stub quality_report.py (the real one has its own tests)."""
        source = root / "source"
        source.mkdir()
        for name, body in files.items():
            (source / name).write_text(body, encoding="utf-8")
        git = ["git", "-C", str(source), "-c", "user.email=t@example.invalid", "-c", "user.name=t"]
        subprocess.run(git + ["init", "-q"], check=True)
        subprocess.run(git + ["add", "."], check=True)
        subprocess.run(git + ["commit", "-q", "-m", "fixture"], check=True)
        central = root / "central-real"
        scripts = central / "scripts/ci"
        scripts.mkdir(parents=True)
        for item in (ROOT / "scripts/ci").iterdir():
            if item.name != "quality_report.py":
                (scripts / item.name).symlink_to(item)
        (scripts / "quality_report.py").write_text(
            "import os, sys\n"
            "print('stub quality args', *sys.argv[1:])\n"
            "print('stub env', sorted(k for k in os.environ if k.startswith('QUALITY_UPLOAD')))\n"
            f"raise SystemExit({stub_exit})\n", encoding="utf-8")
        step = self.steps["Execute fixed repository-owned entrypoint"]
        (root / "central-ci").symlink_to(central, target_is_directory=True)
        log = root / "private.log"
        log.write_text("", encoding="utf-8")
        for name in ("logs", "artifacts"):
            (root / name).mkdir()
        env = {**os.environ, **{key: "" for key in step["env"]},
               "OPERATION": "quality", "HOST_OS": "linux", "HOST_CLASS": "hosted",
               "ENTRYPOINT": "central:quality_report", "STAGE_LADDER": "quality=central:quality_report",
               "SKIPPED_STAGES": "", "NORMALIZED_INPUTS": '{"inputs":{},"schemaVersion":1}',
               "AUTH_ENABLED": "false", "CHECKPOINT_ENABLED": "false",
               "SOURCE_REPOSITORY": "organization/example-app", "QUALITY_SOURCE_REF": "develop",
               "QUALITY_REQUEST_ID": "req-1",
               "RUNNER_TEMP": str(root), "GITHUB_WORKSPACE": str(root),
               "CI_LOG": str(log), "CI_LOG_DIR": str(root / "logs"),
               "CI_ARTIFACT_DIR": str(root / "artifacts"), "CI_PROGRESS_FILE": str(root / "progress"),
               "GITHUB_OUTPUT": str(root / "outputs"), "GITHUB_STEP_SUMMARY": str(root / "summary")}
        result = subprocess.run(["bash", "-c", step["run"]], cwd=root, env=env,
                                capture_output=True, text=True, timeout=30)
        return result, log.read_text(encoding="utf-8")

    def test_quality_runs_the_central_entry_for_the_detected_family_and_needs_no_repository_script(self) -> None:
        # ci-workflows #1286: no .ci/quality.sh is tracked; the family comes from the tracked build files.
        for files, family in (({"build.gradle.kts": "x"}, "kotlin"), ({"Package.swift": "x"}, "swift")):
            with self.subTest(family=family), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                result, log = self.execute_quality(root, files, 0)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"stub quality args run --family {family} --source . --out {root}/artifacts/quality "
                              "--project example-app --repository organization/example-app "
                              "--request-id req-1 --branch develop", log)
                self.assertIn("stub env []", log)
                self.assertRegex(log, r"\nquality exit=0 seconds=\d+\n")

    def test_quality_tool_failure_fails_the_request(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            result, log = self.execute_quality(Path(td), {"build.gradle": "x"}, 1)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("quality exit=1", log)

    def test_quality_without_one_language_family_fails_and_runs_no_analyzer(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            result, log = self.execute_quality(Path(td), {"README.md": "x"}, 0)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("cannot choose one language family", log)
            self.assertNotIn("stub quality args", log)

    def test_quality_reads_no_quality_specific_secret(self) -> None:
        # owner, 3 Dec 2026: no QUALITY_UPLOAD_URL/TOKEN; the upload is ci-workflows #1291.
        for name in ("repository.yml", "repository-plan.yml", "central-ci-dispatch.yml"):
            self.assertNotIn("QUALITY_UPLOAD", (ROOT / ".github/workflows" / name).read_text(encoding="utf-8"))
        for path in (ROOT / "docs").rglob("*.md"):
            text = path.read_text(encoding="utf-8").lower()
            self.assertNotIn("quality upload secret", text, str(path))
            self.assertNotIn("quality_upload", text, str(path))

    def test_quality_source_admission_needs_no_tracked_entrypoint(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.make_source(root, {"build.sh": "exit 0"})
            result = self.source_identity(root, "quality=central:quality_report", "central:quality_report")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.outputs["stage_ladder"], "quality=central:quality_report")
            self.assertEqual(result.outputs["skipped_stages"], "")

    def test_lint_below_the_request_does_not_block(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.make_source(root, {"lint.sh": "exit 3", "test.sh": "echo test-ran", "build.sh": "echo build-ran"})
            result, log = self.execute(root, "build", "lint=.ci/lint.sh test=.ci/test.sh build=.ci/build.sh")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("# lint exited 3 (not blocking: the request does not depend on lint)", log)
            self.assertIn("build-ran", log)
            self.assertIn("lint exit=3", log)

    def test_requested_lint_failure_fails_the_request(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.make_source(root, {"lint.sh": "exit 3"})
            result, _ = self.execute(root, "lint", "lint=.ci/lint.sh")
            self.assertEqual(result.returncode, 3)

    def test_first_red_stage_above_lint_stops_the_ladder(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.make_source(root, {"lint.sh": "exit 0", "test.sh": "exit 5", "build.sh": "echo build-ran"})
            result, log = self.execute(root, "build", "lint=.ci/lint.sh test=.ci/test.sh build=.ci/build.sh")
            self.assertEqual(result.returncode, 5)
            self.assertNotIn("build-ran", log)
            self.assertIn("test exit=5", log)
            self.assertNotIn("build exit=", log)

    def test_fixtures_are_granted_when_the_ladder_reaches_a_test_stage(self) -> None:
        script = self.steps["Resolve private infrastructure capabilities"]["run"]
        for operation, ladder, expected in (
            ("build", "lint=.ci/lint.sh test=.ci/test.sh build=.ci/build.sh", "true"),
            ("build", "build=.ci/build.sh", "false"),
            ("lint", "lint=.ci/lint.sh", "false"),
        ):
            with self.subTest(ladder=ladder), tempfile.TemporaryDirectory() as td:
                output = Path(td) / "out"
                output.write_text("", encoding="utf-8")
                subprocess.run(["bash", "-c", script], cwd=ROOT, check=True,
                               env={**os.environ, "PARENT": "repository-plan", "OPERATION": operation,
                                    "STAGE_LADDER": ladder, "HOST_OS": "linux",
                                    "SOURCE_REPOSITORY": "ExampleOrg/app", "GITHUB_OUTPUT": str(output)})
                self.assertEqual(_outputs(output)["integration_test_fixtures"], expected)


class DevelopCacheTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        cls.steps = {s.get("name"): s for s in workflow["jobs"]["execute"]["steps"] if s.get("name")}

    def test_android_sdk_cache_is_restored_for_ui_test_and_saved_only_by_develop(self) -> None:
        identity = self.steps["Resolve Android SDK cache identity"]
        self.assertIn("contains(steps.source_identity.outputs.stage_ladder, 'ui-test=')", identity["if"])
        self.assertEqual(identity["env"]["SAVE_REF"], "${{ steps.gradle_cache_identity.outputs.save_ref }}")
        restore = self.steps["Restore Android SDK packages"]
        save = self.steps["Save Android SDK packages"]
        self.assertTrue(restore["uses"].startswith("actions/cache/restore@"))
        self.assertTrue(save["uses"].startswith("actions/cache/save@"))
        self.assertEqual(restore["with"]["path"], save["with"]["path"])
        self.assertIn("steps.android_sdk_cache_identity.outputs.save_ref == 'true'", save["if"])
        for directory in ("cmdline-tools", "emulator", "system-images"):
            self.assertIn(f"/{directory}", restore["with"]["path"])

    def test_android_sdk_identity_names_the_develop_namespace(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "sdk").mkdir()
            (root / "source/.ci").mkdir(parents=True)
            (root / "source/.ci/lib.sh").write_text("image=api-37\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root / "source"), "init", "-q"], check=True)
            subprocess.run(["git", "-C", str(root / "source"), "add", "."], check=True)
            output = root / "out"
            output.write_text("", encoding="utf-8")
            subprocess.run(["bash", "-c", self.steps["Resolve Android SDK cache identity"]["run"]], cwd=root,
                           check=True, env={**os.environ, "ANDROID_SDK_ROOT": str(root / "sdk"),
                                            "SOURCE_REPOSITORY": "ExampleOrg/app", "SAVE_REF": "false",
                                            "TARGET_BRANCH": "develop",
                                            "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64",
                                            "GITHUB_OUTPUT": str(output)})
            values = _outputs(output)
            namespace = "repository-android-sdk-v1-Linux-X64-ExampleOrg-app-develop-"
            self.assertEqual(values["restore_key"], namespace)
            self.assertRegex(values["cache_key"], rf"^{namespace}[0-9a-f]{{32}}$")
            self.assertEqual(values["save_ref"], "false")
            self.assertEqual(values["sdk_root"], str(root / "sdk"))


class CacheTargetBranchTests(unittest.TestCase):
    """ci-workflows #1219 (owner decision 131): the source's default branch saves the CI caches, others restore."""

    @classmethod
    def setUpClass(cls) -> None:
        workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        cls.steps = {s.get("name"): s for s in workflow["jobs"]["execute"]["steps"] if s.get("name")}

    def target(self, ref: str, *, is_tag: str = "false", reply: str = '{"default_branch": "develop"}',
               curl_status: int = 0, workflow_ref: str = "refs/heads/main", central_default: str = "main") -> dict[str, str]:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake = root / "bin/curl"
            fake.parent.mkdir()
            fake.write_text(f"#!/bin/sh\nprintf '%s' '{reply}'\nexit {curl_status}\n", encoding="utf-8")
            fake.chmod(0o755)
            output = root / "out"
            output.write_text("", encoding="utf-8")
            step = self.steps["Resolve the cache target branch"]
            subprocess.run(["bash", "-c", step["run"]], check=True, capture_output=True, text=True,
                           env={**os.environ, "PATH": f"{fake.parent}:{os.environ['PATH']}",
                                "SOURCE_REPOSITORY": "ExampleOrg/app", "SOURCE_REF": ref, "SOURCE_IS_TAG": is_tag,
                                "SOURCE_TOKEN": "token", "GITHUB_OUTPUT": str(output),
                                "WORKFLOW_REF": workflow_ref, "CENTRAL_DEFAULT_BRANCH": central_default})
            return _outputs(output)

    def test_only_the_default_branch_saves(self) -> None:
        self.assertEqual(self.target("develop"), {"target_branch": "develop", "save_ref": "true"})
        self.assertEqual(self.target("refs/heads/develop")["save_ref"], "true")
        self.assertEqual(self.target("issue-12-feature"), {"target_branch": "develop", "save_ref": "false"})
        self.assertEqual(self.target("develop", is_tag="true")["save_ref"], "false")
        self.assertEqual(self.target("main", reply='{"default_branch": "main"}'),
                         {"target_branch": "main", "save_ref": "true"})
        self.assertEqual(self.target("develop", reply='{"default_branch": "main"}')["save_ref"], "false")

    def test_a_run_on_a_central_feature_branch_saves_nothing(self) -> None:
        # A ci-workflows feature-branch test run of a develop build restores the caches and saves none: its caches would
        # sit on its own ref, unreadable by production runs, counted against the 10 GB limit (owner, 4 Dec 2026).
        self.assertEqual(self.target("develop", workflow_ref="refs/heads/issue-1219-target-branch-ci-caches"),
                         {"target_branch": "develop", "save_ref": "false"})
        self.assertEqual(self.target("develop", workflow_ref="refs/pull/258/merge")["save_ref"], "false")
        self.assertEqual(self.target("develop", central_default="")["save_ref"], "false")
        self.assertEqual(self.target("develop", workflow_ref="refs/heads/main")["save_ref"], "true")

    def test_an_unreadable_default_branch_saves_nothing(self) -> None:
        self.assertEqual(self.target("develop", curl_status=22), {"target_branch": "", "save_ref": "false"})
        self.assertEqual(self.target("develop", reply="{}"), {"target_branch": "", "save_ref": "false"})

    def test_every_cache_save_follows_the_target_branch(self) -> None:
        step = self.steps["Resolve the cache target branch"]
        self.assertEqual(step["env"]["SOURCE_REF"], "${{ inputs.ref }}")
        self.assertEqual(step["env"]["SOURCE_IS_TAG"], "${{ inputs.source_is_tag }}")
        # Only a run on ci-workflows' own default branch saves; a feature-branch test run of a develop build must not
        # leave caches on its own ref (unreadable by production runs, counted against the 10 GB limit).
        self.assertEqual(step["env"]["WORKFLOW_REF"], "${{ github.ref }}")
        self.assertEqual(step["env"]["CENTRAL_DEFAULT_BRANCH"], "${{ github.event.repository.default_branch }}")
        self.assertIn('test "${WORKFLOW_REF}" = "refs/heads/${CENTRAL_DEFAULT_BRANCH}"', step["run"])
        self.assertEqual(self.steps["Resolve bounded Gradle cache identity"]["env"]["TARGET_SAVE_REF"],
                         "${{ steps.cache_target.outputs.save_ref }}")
        for name in ("Save native Apple binary artifacts", "Record Swift compilation cache size"):
            self.assertIn("steps.cache_target.outputs.save_ref == 'true'", self.steps[name]["if"])
        # A lint request only restores (docs/repository-ci.md), the Apple dependency cache too.
        self.assertIn("inputs.operation != 'lint'", self.steps["Save native Apple binary artifacts"]["if"])
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertNotIn("inputs.ref == 'develop'", text)
        self.assertNotIn('environ.get("SOURCE_REF") == "develop"', text)

    def test_swift_compilation_cache_is_an_output_cache_keyed_by_the_target_commit(self) -> None:
        identity = self.steps["Resolve Swift compilation cache identity"]
        self.assertIn("runner.environment == 'github-hosted'", identity["if"])
        self.assertIn("steps.cache_target.outputs.target_branch != ''", identity["if"])
        with tempfile.TemporaryDirectory() as td:
            output = Path(td) / "out"
            output.write_text("", encoding="utf-8")
            subprocess.run(["bash", "-c", identity["run"]], check=True,
                           env={**os.environ, "HOME": td, "SOURCE_REPOSITORY": "ExampleOrg/app", "SOURCE_SHA": "a" * 40,
                                "TARGET_BRANCH": "develop", "RUNNER_OS": "macOS", "RUNNER_ARCH": "ARM64",
                                "GITHUB_OUTPUT": str(output)})
            values = _outputs(output)
        namespace = "apple-compilation-v1-macOS-ARM64-ExampleOrg-app-develop-"
        self.assertEqual(values["cache_key"], namespace + "a" * 40)
        self.assertEqual(values["restore_key"], namespace)
        self.assertEqual(values["path"], f"{td}/Library/Caches/streamscape-ci-compilation-cache")
        restore = self.steps["Restore Swift compilation cache"]
        save = self.steps["Save Swift compilation cache"]
        self.assertEqual(restore["with"]["path"], save["with"]["path"])
        self.assertEqual(save["with"]["key"], restore["with"]["key"])
        self.assertIn("steps.apple_compilation_cache_size.outputs.save_allowed == 'true'", save["if"])
        size = self.steps["Record Swift compilation cache size"]
        self.assertIn("steps.execute_contract.outcome == 'success'", size["if"])
        self.assertNotIn("failure", size["if"])
        self.assertIn("$((4 * 1024 * 1024))", size["run"])
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td) / "cache"
            cache.mkdir()
            def allowed(kib: str | None) -> str:
                bindir = Path(td) / "bin"
                bindir.mkdir(exist_ok=True)
                fake = bindir / "du"
                if kib is None:
                    fake.unlink(missing_ok=True)
                else:
                    fake.write_text(f"#!/bin/sh\nprintf '%s\\t%s\\n' {kib} \"$2\"\n", encoding="utf-8")
                    fake.chmod(0o755)
                output = Path(td) / "out"
                output.write_text("", encoding="utf-8")
                subprocess.run(["bash", "-c", size["run"]], check=True, capture_output=True,
                               env={**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "CACHE_PATH": str(cache),
                                    "CI_LOG": str(Path(td) / "ci.log"), "GITHUB_OUTPUT": str(output)})
                return _outputs(output)["save_allowed"]
            self.assertEqual(allowed(None), "false")  # empty cache
            (cache / "entry").write_bytes(b"x")
            self.assertEqual(allowed("1024"), "true")
            self.assertEqual(allowed(str(4 * 1024 * 1024 + 1)), "false")
        execute = self.steps["Execute fixed repository-owned entrypoint"]
        self.assertEqual(execute["env"]["COMPILATION_CACHE_DIR"], "${{ steps.apple_compilation_cache.outputs.path }}")
        self.assertIn('export CI_COMPILATION_CACHE_DIR="${COMPILATION_CACHE_DIR}"', execute["run"])


class FlutterSdkCacheTests(unittest.TestCase):
    """ci-workflows #1297 (owner, 7 Dec 2026): one shared cache of the pinned Flutter SDK, nothing else."""

    @classmethod
    def setUpClass(cls) -> None:
        workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        cls.steps = {s.get("name"): s for s in workflow["jobs"]["execute"]["steps"] if s.get("name")}

    def identity(self, fvmrc: str | None, *, save_ref: str = "true") -> dict[str, str]:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "source").mkdir()
            if fvmrc is not None:
                (root / "source/.fvmrc").write_text(fvmrc, encoding="utf-8")
            output = root / "out"
            output.write_text("", encoding="utf-8")
            subprocess.run(["bash", "-c", self.steps["Resolve Flutter SDK cache identity"]["run"]], cwd=root,
                           check=True, capture_output=True,
                           env={**os.environ, "SAVE_REF": save_ref, "RUNNER_TEMP": "/tmp/rt", "RUNNER_OS": "Linux",
                                "RUNNER_ARCH": "X64", "GITHUB_OUTPUT": str(output)})
            return _outputs(output)

    def test_key_is_the_pinned_version_shared_by_every_repository(self) -> None:
        values = self.identity('{"flutter": "3.47.3"}')
        self.assertEqual(values["enabled"], "true")
        self.assertEqual(values["cache_key"], "flutter-sdk-v1-Linux-X64-3.47.3")
        self.assertEqual(values["sdk_dir"], "/tmp/rt/streamscape-ci-flutter-sdk/3.47.3")
        self.assertEqual(values["save_ref"], "true")
        self.assertEqual(self.identity('{"flutter": "3.47.3"}', save_ref="false")["save_ref"], "false")

    def test_no_exact_pin_means_no_cache(self) -> None:
        for fvmrc in (None, "{}", "not json", '{"flutter": "stable"}', '{"flutter": "3.47"}',
                      '{"flutter": "3.47.3/../x"}', '{"flutter": 3}', '{"flutter": "3.47.3 x"}'):
            with self.subTest(fvmrc=fvmrc):
                self.assertEqual(self.identity(fvmrc), {"enabled": "false"})

    def test_restore_and_save_use_one_path_and_one_key_and_cache_only_the_sdk(self) -> None:
        identity = self.steps["Resolve Flutter SDK cache identity"]
        self.assertIn("runner.environment == 'github-hosted'", identity["if"])
        restore = self.steps["Restore Flutter SDK"]
        save = self.steps["Save Flutter SDK"]
        self.assertTrue(restore["uses"].startswith("actions/cache/restore@"))
        self.assertTrue(save["uses"].startswith("actions/cache/save@"))
        self.assertEqual(restore["with"], save["with"])
        self.assertEqual(restore["with"]["path"], "${{ steps.flutter_sdk_cache.outputs.sdk_dir }}")
        self.assertNotIn("restore-keys", restore["with"])
        self.assertNotIn("pub", restore["with"]["path"])
        self.assertNotIn("pub-cache", WORKFLOW.read_text(encoding="utf-8"))
        guard = self.steps["Check Flutter SDK is safe to save"]
        for needle in ("steps.flutter_sdk_cache.outputs.save_ref == 'true'",
                       "steps.flutter_sdk_cache_restore.outputs.cache-hit != 'true'",
                       "steps.execute_contract.outcome == 'success'", "inputs.operation != 'lint'",
                       "inputs.lane != 'lint'"):
            self.assertIn(needle, guard["if"])
        self.assertIn("steps.flutter_sdk_cache_guard.outputs.save_allowed == 'true'", save["if"])
        execute = self.steps["Execute fixed repository-owned entrypoint"]
        self.assertEqual(execute["env"]["FLUTTER_SDK_DIR"], "${{ steps.flutter_sdk_cache.outputs.sdk_dir }}")
        self.assertIn('export CI_FLUTTER_SDK_DIR="${FLUTTER_SDK_DIR}"', execute["run"])

    def test_save_guard_accepts_only_a_clean_checkout_of_the_pinned_tag(self) -> None:
        guard = self.steps["Check Flutter SDK is safe to save"]

        def allowed(prepare) -> str:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                sdk = root / "sdk"
                prepare(sdk)
                output = root / "out"
                output.write_text("", encoding="utf-8")
                subprocess.run(["bash", "-c", guard["run"]], check=True, capture_output=True,
                               env={**os.environ, "SDK_DIR": str(sdk), "SDK_VERSION": "3.47.3",
                                    "CI_LOG": str(root / "ci.log"), "GITHUB_OUTPUT": str(output)})
                return _outputs(output)["save_allowed"]

        def checkout(sdk: Path, tag: str = "3.47.3") -> None:
            (sdk / "bin").mkdir(parents=True)
            flutter = sdk / "bin/flutter"
            flutter.write_text("#!/bin/sh\n", encoding="utf-8")
            flutter.chmod(0o755)
            git = ["git", "-C", str(sdk)]
            subprocess.run([*git, "init", "-q"], check=True)
            subprocess.run([*git, "add", "."], check=True)
            subprocess.run([*git, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x"], check=True)
            subprocess.run([*git, "tag", tag], check=True)

        def tampered(sdk: Path) -> None:
            checkout(sdk)
            (sdk / "bin/flutter").write_text("#!/bin/sh\necho changed\n", encoding="utf-8")

        self.assertEqual(allowed(checkout), "true")
        self.assertEqual(allowed(lambda sdk: checkout(sdk, "3.47.2")), "false")
        self.assertEqual(allowed(tampered), "false")
        self.assertEqual(allowed(lambda sdk: None), "false")  # .ci did not provision the SDK at the cache path


class WarmupWorkflowTests(unittest.TestCase):
    def test_warmup_requests_one_build_of_develop_through_ci_gradle(self) -> None:
        workflow = yaml.safe_load(WARMUP.read_text(encoding="utf-8"))
        triggers = workflow["on"]
        self.assertIn("schedule", triggers)
        self.assertEqual(set(triggers["workflow_dispatch"]["inputs"]), {"repository"})
        self.assertEqual(workflow["permissions"], {"contents": "read", "actions": "write"})
        script = workflow["jobs"]["warmup"]["steps"][-1]["run"]
        for token in (
            "gh workflow run ci-gradle.yml",
            "-f ref=develop",
            "-f is_tag=false",
            "-f operation=build",
            "-f options='{}'",
            'request_id="warmup-${name}-${sha:0:12}"',
            'grep -Fxq "CI gradle ${request_id}"',
            'repository-gradle-v3-Linux-X64-${OWNER}-',
        ):
            self.assertIn(token, script)
        for forbidden in ("command", "script_path", "-f target"):
            self.assertNotIn(forbidden, script)

    def test_warmup_namespace_matches_the_repository_cache_namespace(self) -> None:
        repository = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn('f"repository-gradle-v3-{environ[\'RUNNER_OS\']}-{environ[\'RUNNER_ARCH\']}-"', repository)
        # The warm-up lists develop keys; the namespace names the target branch (develop for the Gradle apps).
        self.assertIn("f\"{source_repository.replace('/', '-')}-{target.replace('/', '-')}-\"", repository)



class LintLaneWithoutLintScriptTests(unittest.TestCase):
    """ci-workflows #1234: an older source without .ci/lint.sh leaves the lint job nothing to run; it ends green."""

    def test_verify_marks_an_empty_lint_ladder_none_and_execute_runs_nothing(self) -> None:
        workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        steps = {s.get("name"): s for s in workflow["jobs"]["execute"]["steps"] if s.get("name")}
        verify = steps["Verify exact source and fixed tracked entrypoint"]
        self.assertEqual(verify["env"]["LANE"], "${{ inputs.lane }}")
        guard = verify["run"]
        self.assertIn('if test -z "${verified_ladder}" && test "${LANE:-all}" = lint; then', guard)
        self.assertIn("verified_ladder=none", guard)
        self.assertLess(guard.index("verified_ladder=none"), guard.index('echo "repository CI stage ladder is empty"'))
        execute = next(s for s in workflow["jobs"]["execute"]["steps"] if 'STAGE_LADDER="${STAGE_LADDER:-${OPERATION}=${ENTRYPOINT}}"' in s.get("run", ""))
        script = execute["run"]
        fallback = script.index('STAGE_LADDER="${STAGE_LADDER:-${OPERATION}=${ENTRYPOINT}}"')
        none = script.index('if test "${STAGE_LADDER}" = none; then STAGE_LADDER=""; no_lint_stage=true; fi')
        self.assertLess(fallback, none, "none is cleared after the fallback, so the requested entrypoint never runs in the lint job")
        # the loop over an empty ladder runs nothing and the subshell exits 0
        out = subprocess.run(["bash", "-c", 'OPERATION=test ENTRYPOINT=.ci/test.sh STAGE_LADDER=none\n'
                              'STAGE_LADDER="${STAGE_LADDER:-${OPERATION}=${ENTRYPOINT}}"\n'
                              'if test "${STAGE_LADDER}" = none; then STAGE_LADDER=""; printf "## no lint stage\\n"; fi\n'
                              'for e in ${STAGE_LADDER}; do echo "ran $e"; done; echo done'], text=True, capture_output=True, check=True)
        self.assertEqual(out.stdout, "## no lint stage\ndone\n")


if __name__ == "__main__":
    unittest.main()
