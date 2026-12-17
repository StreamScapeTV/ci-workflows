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
import ci_cache  # noqa: E402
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
    def test_the_ladder_is_lint_build_test(self):
        expected = {"lint": ["lint"], "build": ["lint", "build"], "test": ["lint", "build", "test"]}
        for operation, stages in expected.items():
            self.assertEqual(request(operation)["stages"], stages)

    def test_foreign_operations_are_not_operations(self):
        for operation in ("full", "quality", "device-test", "rm -rf /"):
            with self.assertRaises(SystemExit):
                request(operation)

    def test_ui_test_is_its_own_single_stage_outside_the_ladder(self):
        self.assertEqual(request("ui-test")["stages"], ["ui-test"])
        for operation in ("lint", "build", "test"):
            self.assertNotIn("ui-test", request(operation)["stages"])
        self.assertEqual(request("ui-test", {"ui_mode": "smoke", "test_selectors": ["INT-UI-001"]})["options"],
                         {"ui_mode": "smoke", "test_selectors": ["INT-UI-001"]})
        for options in ({"build_configuration": "release"}, {"command": "ls"}):  # not allowed for ui-test
            with self.assertRaises(SystemExit):
                request("ui-test", options)

    def test_release_never_includes_ui_test_and_ui_test_is_never_a_release_path(self):
        tag = dict(contract=CONTRACT, ecosystem="dotnet", request_id="req-0123456789", repository="StreamScapeTV/example-app",
                   ref="1.2.3", is_tag="true", operation="release", options_raw="{}")
        self.assertNotIn("ui-test", validate.validate(**tag)["stages"])
        ui = validate.validate(**{**tag, "operation": "ui-test"})
        self.assertEqual(ui["stages"], ["ui-test"])
        self.assertNotIn("release", ui["stages"])
        # other ecosystems keep rejecting it
        with self.assertRaises(SystemExit):
            validate.validate(**{**tag, "ecosystem": "node", "operation": "ui-test"})

    def test_release_runs_the_whole_ladder_then_release_from_a_tag_only(self):
        tag = dict(contract=CONTRACT, ecosystem="dotnet", request_id="req-0123456789", repository="StreamScapeTV/example-app",
                   ref="1.2.3", is_tag="true", operation="release", options_raw="{}")
        self.assertEqual(validate.validate(**tag)["stages"], ["lint", "build", "test", "release"])
        self.assertNotIn("release_options", validate.validate(**tag))
        for refused in ({"is_tag": "false", "ref": "main"}, {"is_tag": "false", "ref": "1.2.3"}):
            with self.assertRaises(SystemExit):
                validate.validate(**{**tag, **refused})
        # other ecosystems keep their own rules (a Node release from main is still accepted by plan)
        node = {**tag, "ecosystem": "node", "is_tag": "false", "ref": "main"}
        self.assertEqual(validate.validate(**node)["stages"], ["lint", "build", "test", "release"])

    def test_only_reviewed_semantic_options_are_accepted(self):
        self.assertEqual(request("test", {"build_configuration": "release", "test_selectors": ["INT-API-001"]})["options"],
                         {"build_configuration": "release", "test_selectors": ["INT-API-001"]})
        for options in ({"command": "ls"}, {"image": "evil"}, {"env": {"A": "b"}}, {"secret_name": "X"}, {"scheme": "App"}):
            with self.assertRaises(SystemExit):
                request("test", options)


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
        results, ran = self.run_ladder(["lint", "build", "test"], "test", {"build", "test"}, failing={"build"})
        self.assertEqual(results, {"lint": "skipped", "build": "failed", "test": "skipped"})
        self.assertEqual(ran, ["build"])
        self.assertFalse(job.request_ok(["lint", "build", "test"], results, "test"))


class UiTestStageTests(unittest.TestCase):
    def test_ui_test_runs_alone_with_its_own_script_and_decides_the_request(self):
        self.assertEqual(job.SCRIPT["ui-test"], ".ci/test-ui.sh")
        self.assertEqual(job.STAGES, ("lint", "build", "test", "ui-test"))
        self.assertNotIn("ui-test", job.LADDER)
        ran = []
        results = job.run_ladder(["ui-test"], "ui-test", {"ui-test": ".ci/test-ui.sh"}, lambda s: ran.append(s) or 1)
        self.assertEqual((results, ran), ({"ui-test": "failed"}, ["ui-test"]))
        self.assertFalse(job.request_ok(["ui-test"], results, "ui-test"))
        self.assertEqual(job.run_ladder(["ui-test"], "ui-test", {"ui-test": None}, lambda s: 0), {"ui-test": "failed"})

    def test_ui_test_cannot_be_mixed_with_ladder_stages(self):
        for stages in ('["build","ui-test"]', '["lint","ui-test"]'):
            with self.assertRaises(SystemExit):
                job.main(["--stages", stages, "--top", "ui-test", "--contract", str(ROOT / "contracts/repository-ci-v1.json"),
                          "--work-dir", "/nonexistent", "--log-dir", "/nonexistent", "--home", "/nonexistent"])

    def test_the_script_is_resolved_like_the_ladder_scripts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            (root / ".ci").mkdir()
            (root / ".ci/test-ui.sh").write_text("#!/usr/bin/env bash\n")
            (root / ".ci/test-ui.sh").chmod(0o755)
            subprocess.run(["git", "-C", str(root), "add", "--chmod=+x", ".ci/test-ui.sh"], check=True)
            self.assertEqual(job.resolve_script(root, "ui-test"), ".ci/test-ui.sh")
            self.assertIsNone(job.resolve_script(root, "test"))

    def test_the_container_command_is_the_same_fixed_one(self):
        argv = job.docker_run_argv(source=Path("/w/source"), work_dir=Path("/w/ci-work"), home="/w/home", relative=".ci/test-ui.sh",
                                   stage="ui-test", uid=1001, gid=118, socket_gid=999, extra_env={})
        self.assertEqual(argv[-2:], [job.IMAGE, "./.ci/test-ui.sh"])
        self.assertIn("no-new-privileges", argv)
        self.assertNotIn("--privileged", argv)
        self.assertNotIn("--user", argv[argv.index("--user") + 1:] and ["root"])
        self.assertEqual(argv[argv.index("--user") + 1], "1001:118")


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
        self.assertEqual(set(entry["jobs"]), {"plan", "dotnet", "rehearsal", "release", "report"})
        self.assertEqual(entry["jobs"]["dotnet"]["uses"], "./.github/workflows/ci-dotnet-stage.yml")
        self.assertIn("--ecosystem dotnet", (WORKFLOWS / "ci-dotnet.yml").read_text())
        self.assertEqual(entry["jobs"]["dotnet"]["secrets"], {k: v for k, v in node["jobs"]["node"]["secrets"].items()})

    def test_release_is_the_central_oci_stage_exactly_as_python_and_node_call_it(self):
        entry, python = workflow("ci-dotnet.yml"), workflow("ci-python.yml")
        release = entry["jobs"]["release"]
        self.assertEqual(release["uses"], "./.github/workflows/ci-oci-release-stage.yml")
        self.assertEqual(release["uses"], python["jobs"]["release"]["uses"])
        python_with = {k: v.replace("needs.python.", "needs.dotnet.") for k, v in python["jobs"]["release"]["with"].items()}
        self.assertEqual(release["with"], python_with)
        self.assertEqual(release["secrets"], python["jobs"]["release"]["secrets"])
        self.assertEqual(release["needs"], ["plan", "dotnet", "rehearsal"])
        self.assertIn("needs.dotnet.result == 'success'", release["if"])
        self.assertIn("needs.rehearsal.result == 'success'", release["if"])
        self.assertIn("'release'", release["if"])
        self.assertIn("!cancelled()", release["if"])
        # the stages job never receives the release stage, and a release decides on the test ladder
        text = (WORKFLOWS / "ci-dotnet.yml").read_text()
        self.assertIn('map(select(. != "release"))', text)
        self.assertIn("inputs.operation == 'release' && 'test' || inputs.operation", text)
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
        for stage in ("lint", "build", "test", "ui-test"):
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
        self.assertRegex(text, r"(?m)^ARG PLAYWRIGHT_VERSION=1\.63\.0$")
        self.assertIn('install-deps chromium', text)
        run_lines = [l for l in text.splitlines() if not l.lstrip().startswith("#")]
        self.assertFalse([l for l in run_lines if re.search(r"playwright\S*\s+install\s", l)])  # no browser binary baked into the image
        self.assertEqual(len(re.findall(r"ARG (?:NODE|HELM|DOCKER_CLI)_SHA256=[0-9a-f]{64}", text)), 3)
        self.assertEqual(text.count("sha256sum --check --strict"), 3)
        # Docker CLI only (client for the mounted socket; ui-test and the rehearsal start test containers), never a daemon.
        self.assertIn("docker/docker;", text)
        self.assertNotIn("dockerd", text)

    def test_the_new_files_are_inventoried(self):
        inventory = yaml.safe_load((ROOT / "INVENTORY.yaml").read_text())
        self.assertEqual(inventory["workflows"]["ci_dotnet"], ".github/workflows/ci-dotnet.yml")
        self.assertEqual(inventory["workflows"]["ci_dotnet_stage"], ".github/workflows/ci-dotnet-stage.yml")
        self.assertEqual(inventory["scripts"]["ci_run_container_job"], "scripts/ci/ci_run_container_job.py")
        self.assertIn("ci-dotnet.yml", (WORKFLOWS / "self-check.yml").read_text())
        self.assertEqual(inventory["workflows"]["ci_dotnet_rehearsal_stage"], ".github/workflows/ci-dotnet-rehearsal-stage.yml")
        self.assertEqual(inventory["scripts"]["ci_run_dotnet_rehearsal"], "scripts/ci/ci_run_dotnet_rehearsal.py")
        self.assertIn("ci-dotnet-rehearsal-stage.yml", (WORKFLOWS / "self-check.yml").read_text())
        for name in ("ci-dotnet.yml", "ci-dotnet-stage.yml", "ci-dotnet-rehearsal-stage.yml"):
            # ci-workflows #1301: only the entry workflow's report job gets the Agent State access
            text = (WORKFLOWS / name).read_text().partition("\n  # ci-workflows #1301:")[0]
            for forbidden in ("MIRROR", "CF_ACCESS", "AGENT_STATE", "/rest/v1/"):
                self.assertNotIn(forbidden, text)


if __name__ == "__main__":
    unittest.main()


class CacheIdentityTests(unittest.TestCase):
    """ci-workflows #1302: content-hash keys, integration-branch-only saves, a hard size cap, a bounded budget."""

    def repo(self, directory, files):
        root = Path(directory)
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
        return root

    def identity(self, kind, root, ref="main", is_tag="false", integration="main"):
        return ci_cache.identity(kind, root, "StreamScapeTV/example-app", ref, is_tag, "Linux", "X64", Path("/w/cache"),
                                 __import__("datetime").date(2026, 12, 10), integration)

    def test_keys_are_pure_content_hashes_without_day_slot_or_commit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.repo(directory, {"src/backend/Directory.Packages.props": "<a/>", "src/backend/x/packages.lock.json": "{}",
                                         "src/web/pnpm-lock.yaml": "lock: 1\n", "src/backend/x/x.cs": "class A {}"})
            keys = {kind: self.identity(kind, root) for kind in ci_cache.DOTNET_KINDS}
            for kind, value in keys.items():
                self.assertEqual(value["enabled"], "true")
                self.assertRegex(value["key"], rf"^ci-{kind}-v1-Linux-X64-" if kind == "dotnet-image" else rf"^ci-{kind}-v1-Linux-X64-[0-9a-f]{{16}}-[0-9a-f]{{32}}$")
                self.assertNotRegex(value["key"], r"2026|1210")
            self.assertEqual(keys["dotnet-nuget"]["paths"], "/w/cache/nuget")
            self.assertEqual(keys["dotnet-pnpm"]["paths"], "/w/cache/pnpm-store")
            self.assertEqual(keys["dotnet-image"]["paths"], "/w/cache/image")
            # a source file change keeps the keys; a lockfile change changes only that cache
            (root / "src/backend/x/x.cs").write_text("class B {}")
            self.assertEqual(self.identity("dotnet-nuget", root)["key"], keys["dotnet-nuget"]["key"])
            (root / "src/web/pnpm-lock.yaml").write_text("lock: 2\n")
            self.assertNotEqual(self.identity("dotnet-pnpm", root)["key"], keys["dotnet-pnpm"]["key"])
            self.assertEqual(self.identity("dotnet-nuget", root)["key"], keys["dotnet-nuget"]["key"])

    def test_the_image_key_is_the_dockerfile_hash_and_never_falls_back_to_a_prefix(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.repo(directory, {"a": "b"})
            first = self.identity("dotnet-image", root, ref="feature/x")
            self.assertEqual(first["restore_keys"], "")
            self.assertEqual(first["save_allowed"], "false")
            other = Path(directory) / "Dockerfile"
            other.write_text("FROM scratch\n")
            changed = ci_cache.identity("dotnet-image", root, "StreamScapeTV/example-app", "main", "false", "Linux", "X64",
                                        Path("/w/cache"), __import__("datetime").date(2026, 12, 10), "main", profile_dockerfile=other)
            self.assertNotEqual(first["key"], changed["key"])

    def test_only_the_integration_branch_saves_and_branch_runs_restore_by_prefix(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.repo(directory, {"Directory.Packages.props": "<a/>", "web/pnpm-lock.yaml": "x"})
            main = self.identity("dotnet-nuget", root)
            self.assertEqual((main["save_allowed"], main["restore_keys"]), ("true", ""))  # exact restore only: no accumulation
            for ref, tag, integration in (("issue-1-x", "false", "main"), ("main", "true", "main"), ("main", "false", "none")):
                value = self.identity("dotnet-nuget", root, ref, tag, integration)
                self.assertEqual(value["save_allowed"], "false", (ref, tag, integration))
                self.assertTrue(value["key"].startswith(value["restore_keys"]))  # exact key, then the repository prefix
                self.assertNotEqual(value["restore_keys"], "")

    def test_a_repository_without_lock_inputs_has_no_cache_and_nuget_falls_back_to_the_project_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.repo(directory, {"README.md": "x"})
            for kind in ("dotnet-nuget", "dotnet-pnpm"):
                self.assertEqual(self.identity(kind, root), {"enabled": "false"})
        with tempfile.TemporaryDirectory() as directory:
            root = self.repo(directory, {"app/app.csproj": "<Project/>"})
            self.assertEqual(self.identity("dotnet-nuget", root)["enabled"], "true")
            self.assertEqual(self.identity("dotnet-pnpm", root), {"enabled": "false"})

    def test_the_size_caps_fit_the_budget_and_the_guard_enforces_them(self):
        total = sum(ci_cache.DOTNET_MAX_BYTES.values())
        self.assertLessEqual(total, 1800 * 1024 * 1024)  # uncompressed ceiling; the packages compress 2-3x to ~1.2 GB at most
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "f").write_bytes(b"x" * 2048)
            self.assertTrue(ci_cache.guard([Path(directory)], [], 4096)[0])
            self.assertFalse(ci_cache.guard([Path(directory)], [], 1024)[0])

    def test_the_action_never_saves_a_partial_entry_for_the_dotnet_caches(self):
        steps = workflow("ci-dotnet-stage.yml")["jobs"]["stages"]["steps"]
        saves = [s for s in steps if s.get("uses", "").endswith("actions/ci-cache") and s["with"]["phase"] == "save"]
        # The toolchain-image cache was dropped (no measurable gain, ~440 MB of shared cache; owner 10 Dec 2026).
        self.assertEqual([s["with"]["kind"] for s in saves], ["dotnet-nuget", "dotnet-pnpm"])
        restores = [s for s in steps if s.get("uses", "").endswith("actions/ci-cache") and s["with"]["phase"] == "restore"]
        self.assertEqual([s["with"]["kind"] for s in restores], ["dotnet-nuget", "dotnet-pnpm"])
        for save in saves:
            self.assertEqual(save["with"]["save_partial"], "false")
            self.assertIn("request_ok == 'true'", save["with"]["complete"])
        action = (ROOT / "actions/ci-cache/action.yml").read_text()
        self.assertIn("inputs.save_partial != 'false'", action)


class ImageAndCacheMountTests(unittest.TestCase):
    def test_the_caches_are_mounted_at_their_host_path_and_selected_by_environment(self):
        argv = job.docker_run_argv(source=Path("/w/source"), work_dir=Path("/w/ci-work"), home="/w/home", relative=".ci/test.sh",
                                   stage="test", uid=1, gid=2, socket_gid=3, extra_env={}, cache_dir="/w/ci-work/cache")
        text = " ".join(argv)
        self.assertIn("-v /w/ci-work/cache/nuget:/w/ci-work/cache/nuget", text)
        self.assertIn("-v /w/ci-work/cache/pnpm-store:/w/ci-work/cache/pnpm-store", text)
        self.assertIn("NUGET_PACKAGES=/w/ci-work/cache/nuget", text)
        self.assertIn("npm_config_store_dir=/w/ci-work/cache/pnpm-store", text)
        self.assertIn("pnpm_config_store_dir=/w/ci-work/cache/pnpm-store", text)  # pnpm 11+/12 ignore npm_config_store_dir
        self.assertNotIn("/w/ci-work/cache/image", text)  # the image archive is never visible to a stage
        plain = " ".join(job.docker_run_argv(source=Path("/w/source"), work_dir=Path("/w/ci-work"), home="/w/home", relative=".ci/test.sh",
                                             stage="test", uid=1, gid=2, socket_gid=3, extra_env={}))
        self.assertIn("NUGET_PACKAGES=/w/home/.nuget/packages", plain)
        self.assertNotIn("npm_config_store_dir", plain)

    def test_the_image_is_built_only_on_a_miss_and_archived_only_when_asked(self):
        calls = []

        class Log:
            def add(self, line):
                calls.append(("log", line))

        def fake(argv, source, env, logs):
            calls.append(tuple(argv[:3]))
            if argv[3:4] == ["save"]:
                Path(argv[5]).write_bytes(b"archive")
            return 0

        original, which = job.ci_run_job.run_logged, job.shutil.which
        job.ci_run_job.run_logged, job.shutil.which = fake, lambda name: "/usr/bin/zstd"
        try:
            with tempfile.TemporaryDirectory() as directory:
                kwargs = dict(context="ctx", cache_dir=directory, source=Path(directory), env={}, logs=[Log()])
                self.assertTrue(job.prepare_image(write=False, **kwargs))
                self.assertEqual([c[:2] for c in calls if c[0] != "log"], [("docker", "build")])
                calls.clear()
                self.assertTrue(job.prepare_image(write=True, **kwargs))
                self.assertEqual([c[:2] for c in calls if c[0] != "log"], [("docker", "build"), ("bash", "-c")])
                calls.clear()
                archive = Path(directory) / "image" / job.IMAGE_ARCHIVE
                archive.parent.mkdir(parents=True, exist_ok=True)
                archive.write_bytes(b"x")
                self.assertTrue(job.prepare_image(write=True, **kwargs))
                self.assertNotIn(("docker", "build", "--quiet"), calls)  # a hit loads the archive and builds nothing
                self.assertEqual([c[:2] for c in calls if c[0] != "log"], [("bash", "-c"), ("docker", "image")])
        finally:
            job.ci_run_job.run_logged, job.shutil.which = original, which


class UiTestWorkflowTests(unittest.TestCase):
    def test_release_job_never_receives_ui_test_and_the_stage_job_keeps_its_credentials_rules(self):
        text = (WORKFLOWS / "ci-dotnet.yml").read_text()
        self.assertIn('map(select(. != "release"))', text)
        stage = workflow("ci-dotnet-stage.yml")["jobs"]["stages"]["steps"]
        run = next(step for step in stage if step.get("id") == "run")
        self.assertNotIn("FORGEJO_REGISTRY_TOKEN", yaml.safe_dump(run))
        # no new cache entry or upload step for ui-test: the cache kinds and steps are the existing two
        cache_kinds = sorted({s["with"]["kind"] for s in stage if str(s.get("uses", "")).endswith("actions/ci-cache")})
        self.assertEqual(cache_kinds, ["dotnet-nuget", "dotnet-pnpm"])
        self.assertFalse([s for s in stage if "upload-artifact" in str(s.get("uses", ""))])
        self.assertEqual(run["env"]["STAGES"], "${{ inputs.stages }}")
