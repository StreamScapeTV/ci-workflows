"""ci-workflows #1235: prune superseded CI cache entries after a target-branch save."""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import sys
from pathlib import Path
import unittest
import urllib.parse

import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ci_cache_prune", ROOT / "scripts/ci/ci_cache_prune.py")
prune = importlib.util.module_from_spec(spec)
sys.modules["ci_cache_prune"] = prune
spec.loader.exec_module(prune)

CACHE_REPOSITORY = "StreamScapeTV/ci-workflows"
REF = "refs/heads/main"
ANDROID = "StreamScapeTV/example-android"
APPLE = "StreamScapeTV/example-apple"
FP1, FP2 = "a" * 32, "b" * 32
SHA1, SHA2, SHA3 = "1" * 40, "2" * 40, "3" * 40
GRADLE = "repository-gradle-v3-Linux-X64-StreamScapeTV-example-android-develop-"
SDK = "repository-android-sdk-v1-Linux-X64-StreamScapeTV-example-android-develop-"
SWIFT = "apple-compilation-v1-macOS-ARM64-StreamScapeTV-example-apple-develop-"
BINARY = f"apple-binary-artifacts-v1-{hashlib.sha256(APPLE.encode()).hexdigest()[:16]}-arm64-"


class FakeApi:
    def __init__(self, entries: list[tuple[str, str, int]]):
        # (key, created_at day, size); ids follow list order
        self.entries = [{"id": index + 1, "key": key, "ref": REF, "created_at": f"2026-12-{day}T10:00:00Z",
                         "size_in_bytes": size} for index, (key, day, size) in enumerate(entries)]
        self.deleted: list[int] = []
        self.pages: list[int] = []

    def __call__(self, method: str, path: str) -> object:
        if method == "DELETE":
            cache_id = int(path.rsplit("/", 1)[1])
            self.deleted.append(cache_id)
            self.entries = [entry for entry in self.entries if entry["id"] != cache_id]
            return {}
        if path.endswith("/actions/cache/usage"):
            return {"active_caches_count": len(self.entries),
                    "active_caches_size_in_bytes": sum(entry["size_in_bytes"] for entry in self.entries)}
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
        matching = [entry for entry in self.entries
                    if entry["key"].startswith(query["key"][0]) and entry["ref"] == query["ref"][0]]
        per_page = int(query["per_page"][0])
        page = int(query["page"][0])
        self.pages.append(page)
        return {"total_count": len(matching), "actions_caches": matching[(page - 1) * per_page:page * per_page]}

    def keys(self) -> set[str]:
        return {entry["key"] for entry in self.entries}


def run(api: FakeApi, repository: str, saved: list[str], target: str = "develop") -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        prune.prune(api, CACHE_REPOSITORY, REF, repository, target, saved)
    return out.getvalue()


class PrefixRuleTests(unittest.TestCase):
    def test_each_saved_kind_is_classified_by_repository_and_target(self):
        cases = {
            f"{GRADLE}deps-{FP1}": ("gradle-deps", f"{GRADLE}deps-"),
            f"{GRADLE}outputs-{FP1}-{SHA1}": ("gradle-outputs", f"{GRADLE}outputs-"),
            f"{SDK}{FP1}": ("android-sdk", SDK),
        }
        for key, (kind, prefix) in cases.items():
            match = prune.classify(key, ANDROID, "develop")
            self.assertEqual((match.kind.name, match.prefix), (kind, prefix), key)
        self.assertEqual(prune.classify(f"{SWIFT}{SHA1}", APPLE, "develop").kind.name, "apple-compilation")

    def test_another_repository_target_or_shape_is_not_a_known_kind(self):
        for key in (f"{GRADLE}deps-{FP1}", f"{SDK}{FP1}"):
            self.assertIsNone(prune.classify(key, "StreamScapeTV/example", "develop"), key)
            self.assertIsNone(prune.classify(key, ANDROID, "main"), key)
        self.assertIsNone(prune.classify(f"{GRADLE}{FP1}-{SHA1}", ANDROID, "develop"))  # old format is never "saved"
        self.assertIsNone(prune.classify(f"{GRADLE}deps-{FP1}x", ANDROID, "develop"))
        # Apple binary artifacts name no target branch and apple.yml's release saves them too: never pruned
        self.assertIsNone(prune.classify(f"{BINARY}{'c' * 64}", APPLE, "develop"))

    def test_target_branch_with_a_slash_uses_the_key_slug(self):
        key = f"repository-gradle-v3-Linux-X64-StreamScapeTV-example-android-release-1-deps-{FP1}"
        self.assertEqual(prune.classify(key, ANDROID, "release/1").kind.name, "gradle-deps")


class PruneTests(unittest.TestCase):
    def test_two_develop_builds_keep_only_the_newest_outputs_and_delete_old_format(self):
        other_repository = "repository-gradle-v3-Linux-X64-StreamScapeTV-other-develop-"
        api = FakeApi([
            (f"{GRADLE}{FP1}-{SHA1}", "01", 2551),             # pre-#1219 full cache
            (f"{GRADLE}{FP2}-{SHA2}", "01", 2474),             # pre-#1219 full cache
            (f"{GRADLE}deps-{FP1}", "01", 1288),
            (f"{SDK}{FP1}", "01", 2497),
            (f"{GRADLE}outputs-{FP1}-{SHA1}", "01", 257),
            (f"{GRADLE}outputs-{FP1}-{SHA2}", "02", 257),      # just saved
            (f"{other_repository}outputs-{FP1}-{SHA1}", "01", 9),
            (f"{other_repository}{FP1}-{SHA1}", "01", 9),
            (f"repository-gradle-v3-Linux-X64-StreamScapeTV-example-android-main-outputs-{FP1}-{SHA1}", "01", 9),
            (f"{SWIFT}{SHA1}", "01", 424),
            ("tailscale-Linux-X64", "01", 68),
        ])
        output = run(api, ANDROID, [f"{GRADLE}outputs-{FP1}-{SHA2}"])
        self.assertEqual(sorted(api.deleted), [1, 2, 5])
        self.assertIn(f"{GRADLE}outputs-{FP1}-{SHA2}", api.keys())
        self.assertIn(f"{GRADLE}deps-{FP1}", api.keys())
        self.assertIn(f"{SDK}{FP1}", api.keys())
        self.assertIn(f"deleted {GRADLE}{FP1}-{SHA1} (2551 bytes", output)
        self.assertIn("usage before: 11 entries", output)
        self.assertIn("usage after: 8 entries", output)
        self.assertIn("deleted 3 entries, 5282 bytes", output)

    def test_the_saved_key_is_never_deleted_and_a_newer_concurrent_entry_is_kept(self):
        api = FakeApi([
            (f"{SWIFT}{SHA1}", "01", 1),
            (f"{SWIFT}{SHA2}", "02", 1),  # saved by this run
            (f"{SWIFT}{SHA3}", "03", 1),  # saved later by a concurrent run
        ])
        output = run(api, APPLE, [f"{SWIFT}{SHA2}"])
        self.assertEqual(api.deleted, [1])
        self.assertEqual(api.keys(), {f"{SWIFT}{SHA2}", f"{SWIFT}{SHA3}"})
        self.assertIn(f"kept {SWIFT}{SHA3}", output)

    def test_a_saved_key_that_is_not_listed_prunes_nothing_of_its_kind(self):
        api = FakeApi([(f"{SWIFT}{SHA1}", "01", 1)])
        output = run(api, APPLE, [f"{SWIFT}{SHA2}"])
        self.assertEqual(api.deleted, [])
        self.assertIn("is not listed", output)

    def test_an_entry_of_another_cache_ref_is_never_deleted(self):
        api = FakeApi([(f"{SDK}{FP1}", "01", 1), (f"{SDK}{FP2}", "02", 1)])
        api.entries.append({"id": 9, "key": f"{SDK}{'c' * 32}", "ref": "refs/heads/feature",
                            "created_at": "2026-11-01T10:00:00Z", "size_in_bytes": 1})
        run(api, ANDROID, [f"{SDK}{FP2}"])
        self.assertEqual(api.deleted, [1])

    def test_deps_and_sdk_fingerprint_change_replaces_the_old_entry_and_other_kinds_stay(self):
        api = FakeApi([
            (f"{GRADLE}deps-{FP1}", "01", 1),
            (f"{GRADLE}deps-{FP2}", "02", 1),
            (f"{SDK}{FP1}", "01", 1),
            (f"{SDK}{FP2}", "02", 1),
            (f"{GRADLE}outputs-{FP1}-{SHA1}", "01", 1),
        ])
        run(api, ANDROID, [f"{GRADLE}deps-{FP2}", f"{SDK}{FP2}"])
        self.assertEqual(sorted(api.deleted), [1, 3])
        self.assertIn(f"{GRADLE}outputs-{FP1}-{SHA1}", api.keys())

    def test_apple_binary_artifacts_are_never_pruned(self):
        api = FakeApi([
            (f"{BINARY}{'c' * 64}", "01", 1),  # e.g. saved by the release workflow
            (f"{BINARY}{'d' * 64}", "02", 1),
        ])
        output = run(api, APPLE, [f"{BINARY}{'d' * 64}"])
        self.assertEqual(api.deleted, [])
        self.assertIn("not a known cache kind", output)

    def test_listing_follows_every_page(self):
        entries = [(f"{SWIFT}{index:040x}", "01", 1) for index in range(1, 6)] + [(f"{SWIFT}{SHA3}", "02", 1)]
        api = FakeApi(entries)
        saved_per_page, prune.PER_PAGE = prune.PER_PAGE, 2
        try:
            listed = prune.list_caches(api, CACHE_REPOSITORY, SWIFT, REF)
            self.assertEqual(len(listed), 6)
            self.assertEqual(api.pages, [1, 2, 3])
            run(api, APPLE, [f"{SWIFT}{SHA3}"])
        finally:
            prune.PER_PAGE = saved_per_page
        self.assertEqual(sorted(api.deleted), [1, 2, 3, 4, 5])

    def test_an_unknown_saved_key_prunes_nothing(self):
        api = FakeApi([("tailscale-Linux-X64", "01", 1)])
        output = run(api, ANDROID, ["tailscale-Linux-X64"])
        self.assertEqual(api.deleted, [])
        self.assertIn("not a known cache kind", output)


class PruneWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.workflows = ROOT / ".github/workflows"
        cls.repository = yaml.safe_load((cls.workflows / "repository.yml").read_text(encoding="utf-8"))
        cls.execute = cls.repository["jobs"]["execute"]
        cls.steps = {step.get("name"): step for step in cls.execute["steps"] if step.get("name")}
        cls.job = cls.repository["jobs"]["prune_cache"]

    def test_prune_job_runs_only_after_a_successful_save_with_actions_write_only_there(self):
        self.assertEqual(self.repository["permissions"], {"contents": "read"})
        self.assertEqual(self.job["needs"], "execute")
        self.assertEqual(self.job["if"], "${{ needs.execute.result == 'success' && "
                                         "needs.execute.outputs.saved_cache_keys != '' }}")
        self.assertEqual(self.job["permissions"], {"contents": "read", "actions": "write"})
        for name, job in self.repository["jobs"].items():
            if name != "prune_cache":
                self.assertNotIn("permissions", job, name)
        self.assertEqual(self.job["runs-on"], "ubuntu-latest")
        # a checkout failure or runner outage of this job never fails the CI run
        self.assertIs(self.job["continue-on-error"], True)

    def test_prune_job_never_checks_out_or_runs_the_source_repository(self):
        steps = self.job["steps"]
        self.assertEqual(len(steps), 2)
        checkout = steps[0]
        self.assertEqual(checkout["uses"], "actions/checkout@v4")
        self.assertEqual(checkout["with"]["repository"], "StreamScapeTV/ci-workflows")
        self.assertEqual(checkout["with"]["ref"], "${{ github.sha }}")
        self.assertFalse(checkout["with"]["persist-credentials"])
        self.assertEqual(checkout["with"]["sparse-checkout"].split(), ["scripts/ci"])
        run_step = steps[1]
        self.assertEqual(run_step["run"], "python3 central-ci/scripts/ci/ci_cache_prune.py")
        self.assertTrue(run_step["continue-on-error"])
        env = run_step["env"]
        self.assertEqual(env["GITHUB_TOKEN"], "${{ github.token }}")
        self.assertEqual(env["CACHE_REPOSITORY"], "${{ github.repository }}")
        self.assertEqual(env["CACHE_REF"], "${{ github.ref }}")
        self.assertEqual(env["SOURCE_REPOSITORY"], "${{ inputs.repository }}")
        self.assertEqual(env["TARGET_BRANCH"], "${{ needs.execute.outputs.cache_target_branch }}")
        self.assertEqual(env["SAVED_KEYS"], "${{ needs.execute.outputs.saved_cache_keys }}")
        text = yaml.safe_dump(self.job)
        for forbidden in ("inputs.ref", "source/", "SOURCE_APP", "secrets."):
            self.assertNotIn(forbidden, text)

    def test_execute_passes_only_the_keys_its_save_steps_saved_on_the_target_branch(self):
        self.assertEqual(self.execute["outputs"], {
            "saved_cache_keys": "${{ steps.saved_cache_keys.outputs.keys }}",
            "cache_target_branch": "${{ steps.cache_target.outputs.target_branch }}",
        })
        collect = self.steps["Collect saved CI cache keys"]
        self.assertEqual(collect["id"], "saved_cache_keys")
        self.assertEqual(collect["if"], "${{ always() && steps.cache_target.outputs.save_ref == 'true' }}")
        saves = {
            "Save Swift compilation cache": ("apple_compilation_cache_save", "steps.apple_compilation_cache.outputs.cache_key"),
            "Save Gradle dependency cache": ("gradle_deps_cache_save", "steps.gradle_cache_identity.outputs.deps_key"),
            "Save Gradle build-output cache": ("gradle_outputs_cache_save", "steps.gradle_cache_identity.outputs.outputs_key"),
            "Save Android SDK packages": ("android_sdk_cache_save", "steps.android_sdk_cache_identity.outputs.cache_key"),
        }
        env_values = set(collect["env"].values())
        for name, (step_id, key) in saves.items():
            step = self.steps[name]
            self.assertEqual(step["id"], step_id)
            self.assertEqual(step["uses"], "actions/cache/save@v4")
            self.assertIn(f"${{{{ steps.{step_id}.outcome == 'success' && {key} || '' }}}}", env_values)
        self.assertNotIn("APPLE_BINARY_KEY", collect["env"])
        self.assertNotIn("apple_default_cache", collect["run"] + str(collect["env"]))
        names = list(self.steps)
        self.assertGreater(names.index("Collect saved CI cache keys"), max(names.index(name) for name in saves))

    def test_every_caller_of_repository_yml_grants_actions_write_to_the_call_only(self):
        callers = {
            "ci-gradle.yml": ["dispatch", "dispatch_prepared"],
            "ci-xcode.yml": ["dispatch", "dispatch_prepared"],
            "central-ci-dispatch.yml": ["repository", "repository_release", "library_package_release"],
            "repository-plan.yml": ["execute"],
            "library-package-release.yml": ["readiness", "release_prepare"],
        }
        for name, jobs in callers.items():
            workflow = yaml.safe_load((self.workflows / name).read_text(encoding="utf-8"))
            self.assertEqual(workflow["permissions"], {"contents": "read"}, name)
            for job in jobs:
                self.assertEqual(workflow["jobs"][job]["permissions"], {"contents": "read", "actions": "write"},
                                 f"{name}:{job}")
            for job_name, job in workflow["jobs"].items():
                if job_name not in jobs:
                    # the report job (#1301) reads its run's jobs; only the listed calls write
                    self.assertNotEqual((job.get("permissions") or {}).get("actions"), "write", f"{name}:{job_name}")
        # every path that reaches repository.yml is listed above
        reaching = {"repository.yml"}
        changed = True
        while changed:
            changed = False
            for path in self.workflows.glob("*.yml"):
                workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
                for job_name, job in (workflow.get("jobs") or {}).items():
                    uses = str(job.get("uses", ""))
                    if uses.startswith("./.github/workflows/") and uses.rsplit("/", 1)[1] in reaching:
                        self.assertIn(job_name, callers.get(path.name, []), f"{path.name}:{job_name}")
                        if path.name not in reaching:
                            reaching.add(path.name)
                            changed = True


if __name__ == "__main__":
    unittest.main()
