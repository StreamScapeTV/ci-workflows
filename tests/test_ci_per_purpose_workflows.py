from __future__ import annotations

import base64
import datetime
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci"))


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts/ci" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cache = load("ci_cache")
scrub = load("ci_scrub_log")
auth = load("ci_registry_auth")
STAGE_WORKFLOWS = ("ci-oci-release-stage.yml",)
SHA_PIN = re.compile(r"^[^@\s]+@[0-9a-f]{40}( #.*)?$")


def git_repo(files: dict, executable=()) -> Path:
    directory = Path(tempfile.mkdtemp())
    subprocess.run(["git", "init", "-q", str(directory)], check=True)
    for name, content in files.items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        if name in executable:
            path.chmod(0o755)
    subprocess.run(["git", "add", "."], cwd=directory, check=True)
    return directory


class CacheIdentityTests(unittest.TestCase):
    today = datetime.date(2026, 11, 20)

    def gradle_repo(self, version="9.7.1", extra=""):
        return git_repo({
            "gradle/wrapper/gradle-wrapper.properties": f"distributionUrl=https\\://services.gradle.org/distributions/gradle-{version}-bin.zip\n",
            "gradle/libs.versions.toml": "[versions]\nkotlin='2.0'\n" + extra,
            "app/build.gradle.kts": "plugins {}\n",
            "app/src/Main.kt": "fun main() {}\n",
        })

    def identity(self, root, ref="develop", is_tag="false", integration="develop"):
        return cache.identity("gradle", root, "o/r", ref, is_tag, "Linux", "X64", Path("/home/gradle"), self.today, integration)

    def test_key_is_narrow_has_prefix_fallbacks_and_ignores_application_source(self):
        root = self.gradle_repo()
        before = self.identity(root)
        (root / "app/src/Main.kt").write_text("fun main() { println() }\n")
        self.assertEqual(before["key"], self.identity(root)["key"])
        self.assertIn("g9.7.1", before["key"])
        self.assertTrue(before["key"].endswith("20261120"))
        keys = before["restore_keys"].split("\n")
        self.assertEqual(keys[0], before["exact_prefix"])
        self.assertTrue(before["key"].startswith(keys[0]) and keys[0].startswith(keys[1]))
        (root / "gradle/libs.versions.toml").write_text("[versions]\nkotlin='2.1'\n")
        changed = self.identity(root)
        self.assertNotEqual(before["key"], changed["key"])
        self.assertEqual(keys[1], changed["restore_keys"].split("\n")[1])
        self.assertEqual(self.identity(root)["paths"].split("\n"), [
            "/home/gradle/caches/modules-2", "/home/gradle/caches/build-cache-1", "/home/gradle/wrapper/dists"])

    def test_only_the_integration_branch_saves(self):
        root = self.gradle_repo()
        self.assertEqual(self.identity(root, "develop")["save_allowed"], "true")
        self.assertEqual(self.identity(root, "main", integration="main")["save_allowed"], "true")
        self.assertEqual(self.identity(root, "main", integration="develop")["save_allowed"], "false")
        self.assertEqual(self.identity(root, "issue-1-x")["save_allowed"], "false")
        self.assertEqual(self.identity(root, "develop", "true")["save_allowed"], "false")  # a tag named develop
        self.assertEqual(self.identity(root, "1.0_1", "true")["save_allowed"], "false")
        self.assertEqual(self.identity(root, "develop", integration="none")["save_allowed"], "false")  # undetermined: restore only
        with self.assertRaises(SystemExit):
            self.identity(root, integration="release")

    def test_swiftpm_identity(self):
        none = cache.identity("swiftpm", git_repo({"a.swift": "x"}), "o/r", "develop", "false", "macOS", "ARM64", Path("/Users/r"), self.today)
        self.assertEqual(none, {"enabled": "false"})
        root = git_repo({"App.xcworkspace/xcshareddata/swiftpm/Package.resolved": '{"pins":[1]}'})
        first = cache.identity("swiftpm", root, "o/r", "develop", "false", "macOS", "ARM64", Path("/Users/r"), self.today)
        (root / "App.xcworkspace/xcshareddata/swiftpm/Package.resolved").write_text('{"pins":[2]}')
        second = cache.identity("swiftpm", root, "o/r", "develop", "false", "macOS", "ARM64", Path("/Users/r"), self.today)
        self.assertNotEqual(first["key"], second["key"])
        self.assertEqual(first["paths"].split("\n"), [
            "/Users/r/Library/Caches/org.swift.swiftpm/artifacts", "/Users/r/Library/Caches/org.swift.swiftpm/repositories",
            "/Users/r/Library/Caches/streamscape-ci-compilation-cache"])

    def test_guard_rejects_symlinks_credentials_and_empty_caches(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertFalse(cache.guard([root / "missing"], [])[0])
            (root / "ok").mkdir()
            (root / "ok/file").write_bytes(b"dependency bytes")
            self.assertTrue(cache.guard([root / "ok"], [b"supersecret"])[0])
            (root / "ok/leak").write_bytes(b"token=supersecret")
            self.assertEqual(cache.guard([root / "ok"], [b"supersecret"]), (False, "cache contains a configured credential value"))
            (root / "ok/leak").unlink()
            (root / "ok/link").symlink_to(root / "ok/file")
            self.assertEqual(cache.guard([root / "ok"], []), (False, "cache path contains a symlink"))


class SecretAndLogTests(unittest.TestCase):
    def test_scrub_redacts_forms_but_not_short_values(self):
        secret = 'p@ss"word/1234'
        data = "\n".join([secret, json.dumps(secret)[1:-1], base64.b64encode(secret.encode()).decode(), "abc"]).encode()
        forms = list(scrub.variants(secret) | scrub.variants("abc"))
        cleaned, count = scrub.scrub(data, forms)
        self.assertNotIn(b"word/1234", cleaned)
        self.assertNotIn(base64.b64encode(secret.encode()), cleaned)
        self.assertIn(b"abc", cleaned)
        self.assertGreaterEqual(count, 3)

    def test_registry_auth_writes_private_files_and_only_requested_kinds(self):
        with tempfile.TemporaryDirectory() as directory:
            environ = {"GITHUB_SOURCE_TOKEN": "gh-token-value", "REGISTRY_USERNAME": "bot", "REGISTRY_READ_TOKEN": "reg-token-value"}
            result = auth.build(Path(directory) / "a", github_git=False, registry_netrc=True, gradle_maven=True, environ=environ)
            home = Path(result["auth_home"])
            self.assertIn("git.faruqi.dev", (home / ".netrc").read_text())
            self.assertNotIn("github.com", (home / ".netrc").read_text())
            self.assertEqual(stat.S_IMODE((home / ".netrc").stat().st_mode), 0o600)
            self.assertIn("centralRegistryReadToken", (home / ".gradle/gradle.properties").read_text())
            apple = auth.build(Path(directory) / "b", github_git=True, registry_netrc=True, gradle_maven=False, environ=environ)
            self.assertFalse((Path(apple["auth_home"]) / ".gradle").exists())
            with self.assertRaises(SystemExit):
                auth.build(Path(directory) / "c", github_git=False, registry_netrc=True, gradle_maven=False, environ={})
            # One registry account (owner, 22 Dec 2026): the write token alone also reads.
            one = auth.build(Path(directory) / "d", github_git=False, registry_netrc=True, gradle_maven=False,
                             environ={"REGISTRY_USERNAME": "bot", "REGISTRY_WRITE_TOKEN": "write-token-value"})
            self.assertIn("write-token-value", (Path(one["auth_home"]) / ".netrc").read_text())

class WorkflowShapeTests(unittest.TestCase):
    def all_paths(self):
        return [*[ROOT / ".github/workflows" / n for n in ("ci-pipeline.yml", *STAGE_WORKFLOWS)],
                *(ROOT / "actions").glob("ci-*/action.yml"), ROOT / "actions/setup-tailscale/action.yml"]

    def test_workflows_never_call_agent_state_or_drive_or_a_global_cap(self):
        for path in self.all_paths():
            text = path.read_text()
            for forbidden in ("agent-state", "AGENT_STATE", "MIRROR", "CF_ACCESS", "ci_run_id", "claim_ci_",
                              "google-drive", "GOOGLE_DRIVE", "CI_PROGRESS", "CI_LOG_UPLOADER", "secrets: inherit", "max-parallel"):
                self.assertNotIn(forbidden, text, f"{path.name}: {forbidden}")

    def test_third_party_actions_are_pinned_by_full_sha_and_local_actions_exist(self):
        for path in self.all_paths():
            document = yaml.safe_load(path.read_text())
            steps = document["runs"]["steps"] if "runs" in document else [s for j in document["jobs"].values() for s in j.get("steps", [])]
            for step in steps:
                value = step.get("uses")
                if value is None:
                    continue
                if value.startswith("./central-ci/"):
                    self.assertTrue((ROOT / value[len("./central-ci/"):] / "action.yml").is_file(), value)
                else:
                    self.assertRegex(value, SHA_PIN, f"{path.name}: {value}")

    def test_s3_endpoint_and_bucket_are_explicit_secrets_everywhere(self):
        for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
            text = path.read_text()
            document = yaml.safe_load(text)
            on = document.get("on") or document[True]
            if path.name in STAGE_WORKFLOWS:
                self.assertNotIn("secrets: inherit", text, path.name)
            self.assertEqual(text.count("s3_secret_key:"), text.count("s3_endpoint: ${{ secrets.S3_ENDPOINT }}"), path.name)
            self.assertEqual(text.count("s3_secret_key:"), text.count("s3_bucket: ${{ secrets.S3_BUCKET }}"), path.name)
            if "secrets.S3_ENDPOINT" in text and isinstance(on, dict) and "secrets" in (on.get("workflow_call") or {}):
                declared = on["workflow_call"]["secrets"]
                for name in ("S3_ENDPOINT", "S3_BUCKET"):
                    self.assertIn(name, declared, path.name)
                    self.assertFalse(declared[name].get("required"), path.name)

    def test_composite_actions_use_no_context_the_runner_rejects_in_a_manifest(self):
        # The runner fails to load an action manifest that names `vars` or `secrets` (run 44815453792, OP 7160).
        for path in sorted((ROOT / "actions").glob("*/action.yml")):
            text = path.read_text()
            for context in ("vars.", "secrets."):
                self.assertNotRegex(text, r"\$\{\{[^}]*\b" + re.escape(context), f"{path.parent.name}: {context}")

    def test_s3_actions_probe_with_the_endpoint_and_never_connect_tailscale_twice(self):
        # Run 44821576370: the probe had no S3_ENDPOINT, said unreachable, and a second Tailscale install failed (OP 7160).
        for name, env_name, source in (("loki-log-stream", "LOKI_URL", "${{ inputs.loki_url }}"),
                                       ("s3-upload", "S3_ENDPOINT", "${{ inputs.s3_endpoint }}")):
            steps = yaml.safe_load((ROOT / "actions" / name / "action.yml").read_text())["runs"]["steps"]
            probe = next(step for step in steps if step.get("id") == "probe")
            self.assertEqual(probe["env"][env_name], source, name)
            self.assertIn("tailscale status", probe["run"], name)
            connect = next(step for step in steps if "private-git" in step.get("uses", ""))
            self.assertIn("steps.probe.outputs.joined != 'true'", connect["if"], name)
            self.assertIn("steps.probe.outputs.reachable != 'true'", connect["if"], name)

    def test_stage_cleanup_keeps_the_local_actions_the_post_steps_reload(self):
        # Deleting central-ci before the post-job phase made the runner lose ci-setup's action.yml (run 44815453792).
        for name in STAGE_WORKFLOWS:
            path = ROOT / ".github/workflows" / name
            self.assertNotIn("/central-ci\"", path.read_text(), path.name)

    def test_ci_setup_mints_an_organization_token_only_for_github_git(self):
        action = yaml.safe_load((ROOT / "actions/ci-setup/action.yml").read_text())["runs"]["steps"]
        repo = next(s for s in action if s.get("id") == "token_repo")
        org = next(s for s in action if s.get("id") == "token_org")
        self.assertIn("!= 'true'", repo["if"])
        self.assertEqual(repo["with"]["repositories"], "${{ steps.name.outputs.name }}")
        self.assertIn("== 'true'", org["if"])
        self.assertNotIn("repositories", org["with"])

    def test_cache_action_fails_closed_and_logs_into_the_stage_log(self):
        action = (ROOT / "actions/ci-cache/action.yml").read_text()
        self.assertIn('grep -q "HTTP 404"', action)
        self.assertIn("integration=none", action)
        self.assertIn('>> "${LOG_PATH}"', action)

    def test_the_cache_action_logs_its_restore_and_save_seconds(self):
        action = (ROOT / "actions/ci-cache/action.yml").read_text()
        self.assertIn("-cache-restore: seconds=", action)
        self.assertIn("-cache-save: seconds=", action)

    def test_the_slot_extends_the_exact_key_only(self):
        root = git_repo({"gradle/wrapper/gradle-wrapper.properties": "distributionUrl=https://x/gradle-9.7.1-bin.zip\n", "build.gradle.kts": "x"})
        args = ("gradle", root, "o/r", "develop", "false", "Linux", "X64", Path("/home/g"), datetime.date(2026, 11, 21), "develop")
        plain = cache.identity(*args)
        lint = cache.identity(*args, slot="lint")
        build = cache.identity(*args, slot="build")
        self.assertEqual(lint["key"], plain["key"] + "-lint")
        self.assertNotEqual(lint["key"], build["key"])
        self.assertEqual(lint["restore_keys"], plain["restore_keys"], "fallbacks stay slot-free so an older or other-stage cache still helps")
        self.assertEqual(build["fingerprint"], plain["fingerprint"])
        for bad in ("Build", "a/b", "x" * 17, "-x", "a b"):
            with self.assertRaises(SystemExit):
                cache.identity(*args, slot=bad)

    def test_stage_runs_without_central_secrets_in_the_product_environment_and_only_trusted_cache_saves(self):
        action = (ROOT / "actions/ci-cache/action.yml").read_text()
        self.assertIn("lookup-only: true", action)
        self.assertIn("save_allowed == 'true'", action)
        # always() so a failed, cancelled or timed-out job still saves; a partial result never takes the exact key
        for step in yaml.safe_load(action)["runs"]["steps"]:
            if step.get("name", "").startswith(("Check whether this exact key", "Check cache is safe", "Save cache")):
                self.assertTrue(step["if"].startswith("${{ always() &&"), step["name"])
        self.assertEqual(action.count("format('{0}-partial', steps.identity.outputs.key)"), 2)


if __name__ == "__main__":
    unittest.main()
