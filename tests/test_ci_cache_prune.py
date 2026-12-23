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
        # Apple binary artifacts: one per repository and machine, whatever the target branch
        match = prune.classify(f"{BINARY}{'c' * 64}", APPLE, "main")
        self.assertEqual((match.kind.name, match.prefix, match.platform), ("apple-binary-artifacts", BINARY, "arm64"))
        self.assertIsNone(prune.classify(f"{BINARY}{'c' * 64}", ANDROID, "develop"))  # another repository's hash
        self.assertIsNone(prune.classify(f"{BINARY}{'c' * 40}", APPLE, "develop"))  # not a SwiftPM fingerprint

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

    def test_a_new_swiftpm_fingerprint_replaces_the_repository_s_older_binary_artifacts(self):
        other = f"apple-binary-artifacts-v1-{hashlib.sha256(ANDROID.encode()).hexdigest()[:16]}-arm64-"
        api = FakeApi([
            (f"{BINARY}{'c' * 64}", "01", 1),  # e.g. saved by the release workflow
            (f"{BINARY}{'d' * 64}", "02", 1),
            (f"{BINARY}{'e' * 64}", "03", 1),
            (f"{other}{'c' * 64}", "01", 1),  # another repository's entry
            (f"apple-binary-artifacts-v1-{BINARY.split('-')[3]}-x86_64-{'c' * 64}", "01", 1),  # another machine
        ])
        run(api, APPLE, [f"{BINARY}{'e' * 64}"])
        self.assertEqual(sorted(api.deleted), [1, 2])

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


def entries(rows: list[tuple[str, str, int]], ref: str = REF) -> list[dict]:
    return [{"id": index + 1, "key": key, "ref": ref, "created_at": f"2026-12-{day}T10:00:00Z", "size_in_bytes": size}
            for index, (key, day, size) in enumerate(rows)]


class SweepTests(unittest.TestCase):
    """Owner 22 Dec 2026: the whole pool keeps one entry per family member, newest wins, and stays under budget."""

    def deleted(self, rows: list[tuple[str, str, int]]) -> list[str]:
        return [entry["key"] for entry in prune.sweep_plan(entries(rows))]

    def test_seven_per_fingerprint_binary_entries_shrink_to_one_per_repository_and_machine(self):
        busy = "apple-binary-artifacts-v1-f12408d4030536e0-arm64-"
        steady = "apple-binary-artifacts-v1-d821b04ec8c5545e-arm64-"
        rows = [(f"{busy}{digit * 64}", day, 993_000_000) for digit, day in
                (("1", "13"), ("2", "16"), ("3", "16"), ("4", "18"), ("5", "20"))]
        rows.append((f"{steady}{'a' * 64}", "19", 993_000_000))
        self.assertEqual(sorted(self.deleted(rows)), sorted(f"{busy}{digit * 64}" for digit in "1234"))

    def test_each_family_keeps_its_newest_entry_per_repository_target_and_ref(self):
        rows = [
            (f"{GRADLE}deps-{FP1}", "01", 1), (f"{GRADLE}deps-{FP2}", "02", 1),
            (f"{GRADLE}outputs-{FP1}-{SHA1}", "01", 1), (f"{GRADLE}outputs-{FP1}-{SHA2}", "02", 1),
            (f"{SDK}{FP1}", "01", 1), (f"{SDK}{FP2}", "02", 1),
            (f"{SWIFT}{SHA1}", "01", 1), (f"{SWIFT}{SHA2}", "02", 1),
            (f"{SWIFT.replace('develop', 'main')}{SHA1}", "01", 1),  # another target branch
            (f"{GRADLE.replace('example-android', 'other')}deps-{FP1}", "01", 1),  # another repository
        ]
        self.assertEqual(sorted(self.deleted(rows)), sorted([
            f"{GRADLE}deps-{FP1}", f"{GRADLE}outputs-{FP1}-{SHA1}", f"{SDK}{FP1}", f"{SWIFT}{SHA1}"]))
        other_ref = entries([(f"{SWIFT}{SHA1}", "01", 1)], ref="refs/heads/feature") + entries([(f"{SWIFT}{SHA2}", "02", 1)])
        self.assertEqual(prune.sweep_plan(other_ref), [])

    def test_ci_cache_day_keys_keep_one_complete_entry_per_slot(self):
        prefix = f"ci-gradle-v3-Linux-X64-{'f' * 16}-g8.10-"
        rows = [
            (f"{prefix}{FP1}-20261201-build", "01", 1), (f"{prefix}{FP1}-20261202-build", "02", 1),
            (f"{prefix}{FP2}-20261203-build-partial", "03", 1),  # newer partial stays as a fallback
            (f"{prefix}{FP1}-20261201-lint", "01", 1),  # another slot
            (f"{prefix}{FP1}-20261201-partial", "01", 1), (f"{prefix}{FP1}-20261202", "02", 1),  # no slot
            (f"ci-dotnet-nuget-v1-Linux-X64-{'f' * 16}-{FP1}", "01", 1),
            (f"ci-dotnet-nuget-v1-Linux-X64-{'f' * 16}-{FP2}", "02", 1),
        ]
        self.assertEqual(sorted(self.deleted(rows)), sorted([
            f"{prefix}{FP1}-20261201-build", f"{prefix}{FP1}-20261201-partial",
            f"ci-dotnet-nuget-v1-Linux-X64-{'f' * 16}-{FP1}"]))

    def test_tool_flutter_and_unattributed_entries_are_never_deleted(self):
        rows = [
            ("loki-alloy-v1.22.0-macOS-ARM64", "01", 1), ("loki-alloy-v1.22.0-macOS-ARM64", "02", 1),
            ("action-setup-tailscale/1.104.4/Linux-amd64", "01", 1),
            ("setup-python-Linux-x64-26.04-Ubuntu-python-3.12.16-pip-" + "a" * 64, "01", 1),
            ("flutter-sdk-v1-Linux-X64-3.24.0", "01", 1), ("flutter-sdk-v1-Linux-X64-3.27.0", "02", 1),
            ("something-else-1", "01", 1), ("something-else-2", "02", 1),
            (f"{GRADLE}{FP1}-{SHA1}", "01", 1), (f"{GRADLE}{FP2}-{SHA2}", "02", 1),  # pre-#1219: save-time prune only
        ]
        self.assertEqual(self.deleted(rows), [])

    def test_a_group_with_an_entry_without_creation_time_is_left_alone(self):
        rows = entries([(f"{SDK}{FP1}", "01", 1), (f"{SDK}{FP2}", "02", 1)])
        rows[0]["created_at"] = None
        self.assertEqual(prune.sweep_plan(rows), [])

    def test_budgets_cover_every_prunable_family_and_stay_well_under_ten_gb(self):
        names = {family.name for family in prune.FAMILIES}
        self.assertEqual(set(prune.BUDGETS), names)
        self.assertEqual(sum(prune.BUDGETS.values()), prune.POOL_BUDGET)
        self.assertLessEqual(prune.POOL_BUDGET, 8 * 1000 ** 3)
        doc = (ROOT / "docs/convention-ci.md").read_text(encoding="utf-8")
        for name, budget in prune.BUDGETS.items():
            self.assertIn(f"| `{name}` |", doc, name)
            self.assertIn(f"{budget / 1000 ** 3:g} GB", doc, name)

    def test_budget_report_warns_per_family_and_for_the_pool(self):
        lines, warnings = prune.budget_report(entries([
            ("apple-binary-artifacts-v1-f12408d4030536e0-arm64-" + "1" * 64, "01", 3 * 1000 ** 3),
            ("unknown", "01", 6 * 1000 ** 3)]))
        self.assertTrue(any("apple-binary-artifacts" in warning for warning in warnings))
        self.assertTrue(any("pool" in warning for warning in warnings))
        self.assertIn("cache budget: unattributed 6000000000 bytes", lines)

    def test_sweep_deletes_only_the_plan_and_a_dry_run_deletes_nothing(self):
        rows = [(f"{SDK}{FP1}", "01", 1), (f"{SDK}{FP2}", "02", 1), ("loki-alloy-v1-Linux-X64", "01", 1)]
        for dry_run, expected in ((True, []), (False, [1])):
            api = FakeApi(rows)
            api.__class__ = SweepApi
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(prune.sweep(api, CACHE_REPOSITORY, dry_run), 1)
            self.assertEqual(api.deleted, expected)
            self.assertIn("would delete" if dry_run else "deleted", out.getvalue())


class SweepApi(FakeApi):
    def __call__(self, method: str, path: str) -> object:
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
        if method == "GET" and "key" not in query and "/actions/caches?" in path:
            per_page, page = int(query["per_page"][0]), int(query["page"][0])
            return {"total_count": len(self.entries), "actions_caches": self.entries[(page - 1) * per_page:page * per_page]}
        return super().__call__(method, path)


class SweepWorkflowTests(unittest.TestCase):
    def test_sweep_runs_on_a_schedule_and_dispatch_with_only_the_helpers_checked_out(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/ci-cache-budget.yml").read_text(encoding="utf-8"))
        self.assertIn("schedule", workflow["on"])
        self.assertEqual(set(workflow["on"]["workflow_dispatch"]["inputs"]), {"dry_run"})
        self.assertEqual(workflow["permissions"], {"contents": "read", "actions": "write"})
        steps = workflow["jobs"]["sweep"]["steps"]
        self.assertEqual(steps[0]["with"]["sparse-checkout"].split(), ["scripts/ci"])
        self.assertFalse(steps[0]["with"]["persist-credentials"])
        self.assertEqual(steps[1]["run"], "python3 central-ci/scripts/ci/ci_cache_prune.py sweep")
        self.assertEqual(steps[1]["env"]["GITHUB_TOKEN"], "${{ github.token }}")
        self.assertNotIn("secrets.", yaml.safe_dump(workflow))
        inventory = yaml.safe_load((ROOT / "INVENTORY.yaml").read_text(encoding="utf-8"))
        self.assertEqual(inventory["workflows"]["ci_cache_budget"], ".github/workflows/ci-cache-budget.yml")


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
            "Save native Apple binary artifacts": ("apple_binary_cache_save", "steps.apple_default_cache.outputs.key"),
        }
        env_values = set(collect["env"].values())
        for name, (step_id, key) in saves.items():
            step = self.steps[name]
            self.assertEqual(step["id"], step_id)
            self.assertEqual(step["uses"], "actions/cache/save@v4")
            self.assertIn(f"${{{{ steps.{step_id}.outcome == 'success' && {key} || '' }}}}", env_values)
        self.assertEqual(collect["env"]["APPLE_BINARY_KEY"], "${{ steps.apple_binary_cache_save.outcome == 'success' && "
                                                       "steps.apple_default_cache.outputs.key || '' }}")
        self.assertIn('"${APPLE_BINARY_KEY}"', collect["run"])
        names = list(self.steps)
        self.assertGreater(names.index("Collect saved CI cache keys"), max(names.index(name) for name in saves))

    def test_every_caller_of_repository_yml_grants_actions_write_to_the_call_only(self):
        callers = {
            "ci-gradle.yml": ["dispatch"],
            "ci-xcode.yml": ["dispatch"],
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
