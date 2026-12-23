"""scripts/ci/changelog.py: promotion of `## [Unreleased]` and the release notes (docs/ci-conventions/changelog.md)."""
from __future__ import annotations

import contextlib
import io
from pathlib import Path
import tempfile
import unittest

from scripts.ci import changelog

SAMPLE = """# Changelog

All notable changes are listed here.

## [Unreleased]

### Added

- Opens clusters from a kubeconfig file

### Fixed

- The list updates without a refresh

## [1.0.0] - 2026-12-01

### Added

- First release

[Unreleased]: https://example.invalid/compare/1.0.0...HEAD
[1.0.0]: https://example.invalid/releases/1.0.0
"""


class ChangelogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.file = self.dir / "CHANGELOG.md"
        self.notes = self.dir / "notes.md"

    def run_cli(self, *args, text=None):
        if text is not None:
            self.file.write_text(text, encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = changelog.main([*args, "--file", str(self.file)])
        return code, out.getvalue()

    def promote(self, text=None, version="1.1.0"):
        return self.run_cli("promote", "--version", version, "--date", "2026-12-23", "--notes-out", str(self.notes), text=text)

    def assert_no_op(self, text=None, version="1.1.0", reason=""):
        code, out = self.promote(text, version)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("changelog: "), out)
        self.assertIn("nothing to do", out)
        self.assertIn(reason, out)
        self.assertFalse(self.notes.exists())
        if self.file.exists() and text is not None:
            self.assertEqual(self.file.read_text(encoding="utf-8"), text)

    def test_happy_path_promotes_and_writes_the_notes(self):
        code, out = self.promote(SAMPLE)
        self.assertEqual(code, 0)
        self.assertIn("promoted Unreleased to 1.1.0 (2026-12-23)", out)
        text = self.file.read_text(encoding="utf-8")
        self.assertIn("## [Unreleased]\n\n## [1.1.0] - 2026-12-23\n\n### Added\n\n- Opens clusters", text)
        self.assertLess(text.index("## [1.1.0]"), text.index("## [1.0.0]"))
        self.assertEqual(text.count("## [Unreleased]"), 1)
        self.assertTrue(text.endswith("[1.0.0]: https://example.invalid/releases/1.0.0\n"))
        self.assertEqual(self.notes.read_text(encoding="utf-8"),
                         "### Added\n\n- Opens clusters from a kubeconfig file\n\n### Fixed\n\n- The list updates without a refresh\n")

    def test_notes_of_a_prepared_release(self):
        self.promote(SAMPLE)
        code, out = self.run_cli("notes", "--version", "1.1.0")
        self.assertEqual(code, 0)
        self.assertEqual(out, self.notes.read_text(encoding="utf-8"))
        code, out = self.run_cli("notes", "--version", "1.0.0")
        self.assertEqual(out, "### Added\n\n- First release\n")

    def test_plain_unreleased_heading_and_comments(self):
        self.promote("# Changelog\n\n## Unreleased\n\n<!-- hidden -->\n- Faster start\n\n## 1.0.0\n\n- Old\n")
        self.assertEqual(self.notes.read_text(encoding="utf-8"), "- Faster start\n")
        self.assertIn("## [Unreleased]\n\n## [1.1.0] - 2026-12-23", self.file.read_text(encoding="utf-8"))

    def test_promoting_twice_is_a_no_op(self):
        self.promote(SAMPLE)
        self.notes.unlink()
        done = self.file.read_text(encoding="utf-8")
        self.assert_no_op(done, reason="is empty")

    def test_existing_version_section_is_not_duplicated(self):
        self.assert_no_op(SAMPLE, version="1.0.0", reason="already exists")

    def test_missing_file(self):
        code, out = self.promote()
        self.assertEqual((code, out), (0, f"changelog: {self.file} not found; nothing to do\n"))
        self.assertFalse(self.file.exists())
        self.assertFalse(self.notes.exists())

    def test_no_unreleased_section(self):
        self.assert_no_op("# Changelog\n\n## [1.0.0] - 2026-12-01\n\n- Old\n", reason="no '## [Unreleased]'")

    def test_empty_unreleased_section(self):
        self.assert_no_op("# Changelog\n\n## [Unreleased]\n\n### Added\n\n<!-- nothing yet -->\n\n## [1.0.0]\n\n- Old\n",
                          reason="is empty")
        self.assert_no_op("# Changelog\n\n## [Unreleased]\n", reason="is empty")

    def test_unparseable_files(self):
        self.assert_no_op("# Changelog\n\njust some prose\n", reason="no '## [Unreleased]'")
        self.assert_no_op("## [Unreleased]\n- a\n## [Unreleased]\n- b\n", reason="more than one")
        self.assert_no_op("```\n## [Unreleased]\n- inside a code block\n```\n", reason="no '## [Unreleased]'")
        self.file.write_bytes(b"\xff\xfe\x00binary")
        code, out = self.promote()
        self.assertEqual(code, 0)
        self.assertIn("not readable text", out)
        self.assertFalse(self.notes.exists())

    def test_oversized_file_is_left_alone(self):
        self.assert_no_op("## [Unreleased]\n- a\n" + "x" * (changelog.MAX_BYTES + 1), reason="too large")

    def test_symlink_and_directory_are_not_changelogs(self):
        target = self.dir / "other.md"
        target.write_text(SAMPLE)
        self.file.symlink_to(target)
        code, out = self.promote()
        self.assertEqual(code, 0)
        self.assertIn("not found", out)
        self.assertEqual(target.read_text(), SAMPLE)

    def test_bad_version_or_date_is_a_no_op(self):
        for args in (("--version", "latest"), ("--version", "1.2.3", "--date", "yesterday")):
            self.file.write_text(SAMPLE)
            code, out = self.run_cli("promote", *args)
            self.assertEqual(code, 0)
            self.assertIn("nothing to do", out)
            self.assertEqual(self.file.read_text(), SAMPLE)

    def test_notes_no_op_cases(self):
        for text, version in ((None, "1.0.0"), (SAMPLE, "9.9.9"), ("## [1.0.0]\n\n", "1.0.0")):
            self.file.unlink(missing_ok=True)
            code, out = self.run_cli("notes", "--version", version, text=text)
            self.assertEqual(code, 0)
            self.assertRegex(out, r"^changelog: .*nothing to do\n$")

    def test_the_notice_never_quotes_the_file(self):
        secret = "SECRET-TEXT-IN-FILE"
        code, out = self.promote(f"## [Unreleased]\n\n{secret}\n## [Unreleased]\n")
        self.assertNotIn(secret, out)


if __name__ == "__main__":
    unittest.main()
