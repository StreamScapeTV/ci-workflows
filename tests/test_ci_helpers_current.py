from __future__ import annotations

import os
import subprocess
import tempfile

import yaml

from tests import test_ci_helpers as _prior


class CiHelperTests(_prior.CiHelperTests):
    """Current shared-helper contract while retaining the complete helper suite."""

    def test_android_release_is_bounded_to_play_internal_draft(self) -> None:
        dispatch_path = _prior.ROOT / ".github/workflows/central-ci-dispatch.yml"
        dispatch = yaml.safe_load(dispatch_path.read_text())
        request_steps = dispatch["jobs"]["request"]["steps"]
        request_by_name = {step.get("name"): step for step in request_steps if step.get("name")}
        admission = request_by_name["Validate Android release request"]
        self.assertEqual(admission["if"], "${{ steps.claim.outputs.workflow_key == 'release.android' }}")
        script = admission["run"]
        self.assertIn("release.android supports only the play profile", script)
        self.assertIn('set(inputs) != {"build_number"}', script)
        self.assertIn(r'[1-9][0-9]{0,9}', script)
        self.assertIn("2100000000", script)
        for forbidden in ("track", "status", "userFraction", "production"):
            self.assertNotIn(f'inputs["{forbidden}"]', script)

        job = dispatch["jobs"]["android_release"]
        self.assertEqual(
            job["if"],
            "${{ (needs.request.outputs.workflow_key == 'release.android' && needs.request.outputs.test_profile == 'play') || (needs.request.outputs.workflow_key == 'release.mobile' && needs.request.outputs.test_profile == 'internal') }}",
        )
        self.assertEqual(job["uses"], "./.github/workflows/android.yml")
        self.assertEqual(job["with"]["source_is_tag"], "${{ needs.request.outputs.is_tag == 'true' }}")
        self.assertEqual(job["with"]["test_profile"], "play")
        self.assertEqual(job["with"]["release_version"], "${{ needs.request.outputs.release_version }}")
        self.assertEqual(
            job["with"]["build_number"],
            "${{ fromJSON(needs.request.outputs.inputs_json).build_number }}",
        )
        self.assertNotIn("track", job["with"])
        self.assertNotIn("status", job["with"])
        self.assertFalse(job["concurrency"]["cancel-in-progress"])
        self.assertEqual(
            job["concurrency"]["group"],
            "central-release-${{ needs.request.outputs.repository }}-${{ needs.request.outputs.workflow_key }}-${{ needs.request.outputs.test_profile }}-android",
        )

    def test_source_bundle_publish_is_retired(self) -> None:
        inventory = yaml.safe_load((_prior.ROOT / "INVENTORY.yaml").read_text())
        self.assertNotIn("source_bundle_publish", inventory["workflows"])
        self.assertNotIn("source_bundle_publish", inventory["scripts"])
        self.assertFalse((_prior.ROOT / ".github/workflows/source-bundle-publish.yml").exists())
        self.assertFalse((_prior.ROOT / "scripts/ci/source_bundle_publish.py").exists())
        self.assertFalse((_prior.ROOT / "tests/test_source_bundle_publish.py").exists())

        dispatch_text = (_prior.ROOT / ".github/workflows/central-ci-dispatch.yml").read_text()
        dispatch = yaml.safe_load(dispatch_text)
        request_steps = dispatch["jobs"]["request"]["steps"]
        request_names = {step.get("name") for step in request_steps if step.get("name")}
        self.assertNotIn("Validate source bundle publication request", request_names)
        self.assertNotIn("source_bundle_publish", dispatch["jobs"])
        for retired in (
            "source.bundle-publish",
            "drive_bundle_file_id",
            "bundle_sha256",
            "source-bundle-publish.yml",
            "source_bundle_publish.py",
        ):
            self.assertNotIn(retired, dispatch_text)

    def test_persistent_dependency_cache_is_limited_to_remaining_legacy_native_lanes(self) -> None:
        cache_capable = ("apple", "android")
        for name in cache_capable:
            text = (_prior.ROOT / ".github/workflows" / f"{name}.yml").read_text()
            self.assertIn("actions/cache/restore@v4", text, name)
            self.assertIn("actions/cache/save@v4", text, name)

        apple = (_prior.ROOT / ".github/workflows/apple.yml").read_text()
        self.assertNotIn("dependency-cache", apple)
        self.assertNotIn("apple-develop-cache", apple)


    def test_android_dependency_cache_uses_github_default_branch_writer_policy(self) -> None:
        workflow = yaml.safe_load((_prior.ROOT / ".github/workflows/android.yml").read_text())
        steps = workflow["jobs"]["ci"]["steps"]
        by_name = {step.get("name"): step for step in steps if step.get("name")}
        scope = by_name["Resolve IPTV Android default-branch cache scope"]
        restore = by_name["Restore IPTV Android default-branch dependency cache"]
        self.assertIn("SOURCE_REPOSITORY", scope["env"])
        self.assertIn('test "${SOURCE_REPOSITORY}" = ', scope["run"])
        self.assertEqual(restore["uses"], "actions/cache/restore@v4")
        self.assertNotIn("Save IPTV Android default-branch dependency cache", by_name)
        self.assertNotIn("actions/cache/save@v4", (_prior.ROOT / ".github/workflows/android.yml").read_text())

    def test_android_owner_profiles_and_gitops_retirement_are_explicit(self) -> None:
        android = (_prior.ROOT / ".github/workflows/android.yml").read_text()
        for kept in ("physical-performance", "run-android-play-release.sh"):
            self.assertIn(kept, android)
        for retired in (
            "screenshot-review", "targeted-tests", "targeted-unit", "search-performance", "test_filter",
            "test_platform", "room_schema",
        ):
            self.assertNotIn(retired, android)
        self.assertFalse((_prior.ROOT / ".github/workflows/gitops.yml").exists())

    def test_persistent_dependency_cache_is_limited_to_remaining_legacy_native_lanes(self) -> None:
        apple = (_prior.ROOT / ".github/workflows/apple.yml").read_text()
        android = (_prior.ROOT / ".github/workflows/android.yml").read_text()
        self.assertIn("actions/cache/restore@v4", apple)
        self.assertIn("actions/cache/save@v4", apple)
        self.assertIn("actions/cache/restore@v4", android)
        self.assertNotIn("actions/cache/save@v4", android)
