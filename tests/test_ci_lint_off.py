"""Lint is switched off unless CIW_LINT_ENABLED=1 (owner, 10 Dec 2026)."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import ci_stage  # noqa: E402


class LintOff(unittest.TestCase):
    def test_lint_is_dropped_and_reported_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            with mock.patch.dict(os.environ, {"CIW_LINT_ENABLED": "", "GITHUB_OUTPUT": str(output)}):
                self.assertEqual(ci_stage.split_lint(["build", "test", "lint"]), (["build", "test"], ["lint"]))
                ci_stage.report_lint_off(["lint"], ok=True)
            self.assertEqual(output.read_text(), "lint=skipped\nrequest_ok=true\n")

    def test_switched_on(self):
        with mock.patch.dict(os.environ, {"CIW_LINT_ENABLED": "1"}):
            self.assertEqual(ci_stage.split_lint(["lint"]), (["lint"], []))


if __name__ == "__main__":
    unittest.main()
