from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci"))
import changelog_notes as cl

SAMPLE = """# Changelog

Intro text for readers.

## Unreleased

<!-- entries are added with the change that users notice -->

### Added

- Shows pods live

### Fixed

- Fixed: the list did not update
  without a refresh

## 1.0.0 (80)

### Added

- Opens clusters from a kubeconfig file
- Edits YAML in the app

## 0.9.0

### Changed

- Faster start
"""


class ChangelogTests(unittest.TestCase):
    def file(self, text=SAMPLE) -> Path:
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(directory, ignore_errors=True))
        path = directory / "CHANGELOG.md"
        path.write_text(text)
        return path

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cl.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_notes_of_a_release_with_build(self):
        text, cut = cl.notes(self.file(), "1.0.0", "80")
        self.assertEqual(text, "Added\n• Opens clusters from a kubeconfig file\n• Edits YAML in the app")
        self.assertFalse(cut)

    def test_section_without_build_matches_any_build_of_the_version(self):
        text, _ = cl.notes(self.file(), "0.9.0", "7")
        self.assertEqual(text, "Changed\n• Faster start")

    def test_unreleased_notes_group_in_fixed_order_and_join_continuations(self):
        text, _ = cl.notes(self.file(), None, None)
        self.assertEqual(text, "Added\n• Shows pods live\n\nFixed\n• Fixed: the list did not update without a refresh")

    def test_missing_section_fails(self):
        code, out, err = self.run_cli("notes", "--changelog", str(self.file()), "--version", "2.0.0", "--build", "1")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("no section '## 2.0.0 (1)'", err)

    def test_missing_file_fails_with_a_clear_message(self):
        code, _, err = self.run_cli("notes", "--changelog", "/nonexistent/CHANGELOG.md", "--version", "1.0.0")
        self.assertEqual(code, 1)
        self.assertIn("add a CHANGELOG.md", err)

    def test_empty_section_fails(self):
        path = self.file("## 1.0.0 (1)\n\n### Added\n\n## Unreleased\n")
        with self.assertRaisesRegex(cl.ChangelogError, "no entries"):
            cl.notes(path, "1.0.0", "1")

    def test_limit_cuts_at_a_whole_line(self):
        lines = "\n".join(f"- Item number {i} that users notice" for i in range(400))
        path = self.file(f"## 1.0.0 (1)\n\n### Added\n\n{lines}\n")
        text, cut = cl.notes(path, "1.0.0", "1")
        self.assertTrue(cut)
        self.assertLessEqual(len(text), 4000)
        self.assertTrue(text.splitlines()[-1].startswith("• Item number "))
        self.assertTrue(text.splitlines()[-1].endswith("users notice"))

    def test_content_rules_fail(self):
        for bad in ("Fixed crash from #123", "docs: explain the settings", "Costs $5 a month", "Updated the website",
                    "Added unit tests for pods", "CI now runs faster", "New screenshots", "Refactored the cache",
                    "Changed the pricing"):
            path = self.file(f"## 1.0.0 (1)\n\n### Fixed\n\n- {bad}\n")
            with self.assertRaises(cl.ChangelogError, msg=bad):
                cl.notes(path, "1.0.0", "1")

    def test_a_product_bug_fix_passes(self):
        path = self.file("## 1.0.0 (1)\n\n### Fixed\n\n- Fixed: the list did not update without refresh\n")
        self.assertIn("Fixed", cl.notes(path, "1.0.0", "1")[0])

    def test_error_messages_do_not_quote_entries(self):
        path = self.file("## 1.0.0 (1)\n\n### Fixed\n\n- Secret-name #12\n")
        with self.assertRaises(cl.ChangelogError) as caught:
            cl.notes(path, "1.0.0", "1")
        self.assertNotIn("Secret-name", str(caught.exception))

    def test_structure_errors(self):
        for text in ("## 1.0.0 (1)\n\n- loose bullet\n", "## 1.0.0 (1)\n\n### Removed\n\n- x\n",
                     "## Latest\n", "## 1.0.0 (1)\n\nprose\n", "## 1.0.0 (1)\n\n## 1.0.0 (1)\n"):
            with self.assertRaises(cl.ChangelogError, msg=text):
                cl.parse(text)

    def test_promote_moves_unreleased_and_leaves_an_empty_one(self):
        path = self.file()
        self.assertTrue(cl.promote(path, "1.1.0", "81"))
        result = path.read_text()
        self.assertTrue(result.startswith("# Changelog\n\nIntro text for readers.\n\n## Unreleased\n\n## 1.1.0 (81)\n"))
        self.assertIn("## 1.0.0 (80)", result)
        self.assertNotIn("<!--", result.split("## 1.1.0 (81)")[1].split("## 1.0.0")[0])
        self.assertEqual(cl.notes(path, "1.1.0", "81")[0],
                         "Added\n• Shows pods live\n\nFixed\n• Fixed: the list did not update without a refresh")
        with self.assertRaisesRegex(cl.ChangelogError, "no entries"):
            cl.notes(path, None, None)
        self.assertTrue(result.endswith("• Faster start\n") is False and result.endswith("- Faster start\n"))

    def test_promote_twice_is_a_no_op_and_nothing_else_changes(self):
        path = self.file()
        cl.promote(path, "1.1.0", "81")
        first = path.read_text()
        self.assertFalse(cl.promote(path, "1.1.0", "81"))
        self.assertEqual(path.read_text(), first)

    def test_promote_without_entries_fails_and_leaves_the_file(self):
        path = self.file("## Unreleased\n\n## 1.0.0 (80)\n\n### Added\n\n- A\n")
        before = path.read_text()
        with self.assertRaisesRegex(cl.ChangelogError, "no entries"):
            cl.promote(path, "1.1.0", "81")
        self.assertEqual(path.read_text(), before)

    def test_promote_refuses_rule_breaking_entries_and_a_taken_section(self):
        path = self.file("## Unreleased\n\n### Fixed\n\n- Fixed #5\n")
        with self.assertRaises(cl.ChangelogError):
            cl.promote(path, "1.1.0", "81")
        path = self.file()
        with self.assertRaisesRegex(cl.ChangelogError, "already exists"):
            cl.promote(path, "1.0.0", "80")

    def test_promote_without_build_uses_the_version_heading(self):
        path = self.file()
        cl.promote(path, "1.1.0", "")
        self.assertIn("\n## 1.1.0\n", path.read_text())

    def test_whats_new_merges_every_section_of_a_version(self):
        path = self.file("## Unreleased\n\n## 1.0.0 (81)\n\n### Fixed\n\n- Fixed A\n\n## 1.0.0 (80)\n\n### Added\n\n- Adds B\n")
        self.assertEqual(cl.whats_new(path, "1.0.0")[0], "Added\n• Adds B\n\nFixed\n• Fixed A")

    def test_check_cli(self):
        self.assertEqual(self.run_cli("check", "--changelog", str(self.file()))[0], 0)
        self.assertEqual(self.run_cli("check", "--changelog", str(self.file("## 1.0.0\n\n### Fixed\n\n- #1\n")))[0], 1)

    def test_sections_before_any_heading_and_html_comments_are_ignored(self):
        self.assertEqual(len(cl.parse(SAMPLE)), 3)

    def test_the_documented_convention_exists(self):
        doc = (ROOT / "docs/ci-conventions/changelog.md").read_text()
        for needle in ("## Unreleased", "options.testflight_notes", "no changelog entry:", "4000"):
            self.assertIn(needle, doc)
        inventory = yaml.safe_load((ROOT / "INVENTORY.yaml").read_text())
        for key in ("changelog_notes", "testflight_whats_to_test"):
            self.assertTrue((ROOT / inventory["scripts"][key]).is_file())


if __name__ == "__main__":
    unittest.main()
