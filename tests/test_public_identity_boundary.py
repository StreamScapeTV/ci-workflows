from __future__ import annotations

from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
LEGACY_MARKER = "LEGACY_MIGRATION_RESIDUE"

# These paths are the audited compatibility residue for the current source tree.
# The list is path-based on purpose: it does not encode or legitimize any private
# consumer identity. New reusable behavior must not be added here merely to make
# an identity check pass this test.
LEGACY_RESIDUE_PATHS = {
    ".github/workflows/android.yml",
    ".github/workflows/apple.yml",
    "tests/test_central_ci_handoff.py",
    "tests/test_ci_helpers.py",
}

# Public/shared infrastructure repositories are not private consumers. Generic
# test fixtures are recognized by shape rather than by a consumer-name blacklist.
SHARED_INFRA_REPOSITORIES = {
    "agent-state-supabase",
    "ci-workflows",
    "organization-rules",
}
GENERIC_FIXTURE_REPOSITORY = re.compile(
    r"^(?:example(?:-[a-z0-9.-]+)?|repo|other|library-(?:one|two))$"
)
REPOSITORY_REFERENCE = re.compile(r"StreamScapeTV/([A-Za-z0-9_.-]+)")

TEXT_SUFFIXES = {".dart", ".json", ".md", ".py", ".sh", ".txt", ".yaml", ".yml"}


def repository_text_files() -> list[Path]:
    files: list[Path] = []
    for path in ROOT.rglob("*"):
        if not path.is_file() or ".git" in path.parts:
            continue
        if path.suffix in TEXT_SUFFIXES or path.name in {"Dockerfile"}:
            files.append(path)
    return files


def concrete_consumer_repositories(text: str) -> set[str]:
    found = set()
    for repository in REPOSITORY_REFERENCE.findall(text):
        repository = repository.removesuffix(".git.extraheader").removesuffix(".git")
        if repository in SHARED_INFRA_REPOSITORIES:
            continue
        if GENERIC_FIXTURE_REPOSITORY.fullmatch(repository):
            continue
        found.add(repository)
    return found


class PublicIdentityBoundaryTests(unittest.TestCase):

    def test_concrete_consumer_repository_refs_exist_only_in_marked_legacy_residue(self) -> None:
        for path in repository_text_files():
            relative = path.relative_to(ROOT).as_posix()
            text = path.read_text(encoding="utf-8")
            concrete = concrete_consumer_repositories(text)
            if not concrete:
                continue
            self.assertIn(relative, LEGACY_RESIDUE_PATHS, relative)
            self.assertIn(LEGACY_MARKER, text, relative)


    def test_unmarked_tests_use_only_shared_or_non_identifying_repository_fixtures(self) -> None:
        for path in sorted((ROOT / "tests").glob("test_*.py")):
            text = path.read_text(encoding="utf-8")
            if LEGACY_MARKER in text:
                continue
            self.assertFalse(concrete_consumer_repositories(text), path.name)


if __name__ == "__main__":
    unittest.main()
