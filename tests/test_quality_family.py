"""Language family detection of the generic quality entry (ci-workflows #1286)."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci"))

import quality_family  # noqa: E402


class DetectTests(unittest.TestCase):
    def test_swift_markers(self) -> None:
        for path in ("Package.swift", "App/App.xcodeproj/project.pbxproj", "project.yml", "pkg/Package.swift"):
            with self.subTest(path=path):
                self.assertEqual(quality_family.detect(["README.md", path]), "swift")

    def test_kotlin_markers(self) -> None:
        for path in ("build.gradle", "build.gradle.kts", "settings.gradle.kts", "app/build.gradle.kts"):
            with self.subTest(path=path):
                self.assertEqual(quality_family.detect([path]), "kotlin")

    def test_both_or_neither_is_an_error(self) -> None:
        with self.assertRaisesRegex(ValueError, "both"):
            quality_family.detect(["Package.swift", "build.gradle"])
        with self.assertRaisesRegex(ValueError, "no swift"):
            quality_family.detect(["README.md", "notproject.yml.bak"])


class MainTests(unittest.TestCase):
    def repo(self, root: Path, files: list[str]) -> None:
        for name in files:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x\n", encoding="utf-8")
        git = ["git", "-C", str(root), "-c", "user.email=t@example.invalid", "-c", "user.name=t"]
        subprocess.run(git + ["init", "-q"], check=True)
        subprocess.run(git + ["add", "."], check=True)
        subprocess.run(git + ["commit", "-q", "-m", "x"], check=True)

    def run_main(self, root: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, str(ROOT / "scripts/ci/quality_family.py"), "--source", str(root)],
                              capture_output=True, text=True, check=False)

    def test_prints_the_family(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            self.repo(Path(td), ["app/build.gradle.kts", "README.md"])
            result = self.run_main(Path(td))
            self.assertEqual((result.returncode, result.stdout.strip()), (0, "kotlin"))

    def test_ambiguous_source_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            self.repo(Path(td), ["README.md"])
            result = self.run_main(Path(td))
            self.assertEqual(result.returncode, 2)
            self.assertIn("quality: cannot choose one language family", result.stderr)

    def test_not_a_git_checkout_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(self.run_main(Path(td)).returncode, 2)


if __name__ == "__main__":
    unittest.main()
