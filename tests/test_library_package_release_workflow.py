from __future__ import annotations

from pathlib import Path
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/library-package-release.yml"
DISPATCH = ROOT / ".github/workflows/central-ci-dispatch.yml"
REPOSITORY = ROOT / ".github/workflows/repository.yml"
SWIFTPM = ROOT / ".github/workflows/apple-swiftpm.yml"
MAVEN = ROOT / ".github/workflows/maven.yml"


class LibraryPackageReleaseWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        cls.dispatch = yaml.safe_load(DISPATCH.read_text(encoding="utf-8"))

    def test_children_fence_to_aggregate_source_before_execution_or_publication(self) -> None:
        for path in (REPOSITORY, SWIFTPM, MAVEN):
            workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
            self.assertIn("expected_source_sha", workflow["on"]["workflow_call"]["inputs"])
            text = path.read_text(encoding="utf-8")
            self.assertIn("EXPECTED_SOURCE_SHA", text)
            self.assertIn('test "${source_sha}" = "${EXPECTED_SOURCE_SHA}"', text)

    def test_aggregate_dispatch_uses_only_fixed_generic_read_credentials(self) -> None:
        call_secrets = self.workflow["on"]["workflow_call"]["secrets"]
        self.assertIn("REGISTRY_USERNAME", call_secrets)
        self.assertIn("REGISTRY_READ_TOKEN", call_secrets)

        aggregate = self.dispatch["jobs"]["library_package_release"]
        self.assertEqual(
            aggregate["secrets"]["REGISTRY_USERNAME"],
            "${{ secrets.FORGEJO_REGISTRY_USERNAME }}",
        )
        self.assertEqual(
            aggregate["secrets"]["REGISTRY_READ_TOKEN"],
            "${{ secrets.CIW_MAVEN_PACKAGE_READ_TOKEN }}",
        )
        self.assertNotIn("capabilities", aggregate["with"])
        self.assertNotIn("secret_name", str(aggregate).lower())

if __name__ == "__main__":
    unittest.main()
