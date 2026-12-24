"""Lint of the kinds xcode and swiftpm (scripts/ci/swift-lint.sh, Agent State NS-51.12). The stub tests need no network.
The real tests run the pinned SwiftLint on a Linux runner of GitHub (download, SourceKit of the runner's toolchain)."""
from __future__ import annotations

import hashlib
import os
import platform
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KINDS = ("xcode", "swiftpm")
CLEAN = """func pick(_ flag: Bool) -> Int {
    if flag {
        return 1
    } else {
        return 2
    }
}
"""
# statement_position, a default rule that needs SourceKit: swiftlint-static leaves it out.
VIOLATION = CLEAN.replace("    } else {", "    }\n    else {")


class SwiftLintCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.project = self.tmp / "project"
        self.project.mkdir()

    def lint(self, kind: str, swift: str, **env: str) -> subprocess.CompletedProcess[str]:
        (self.project / "A.swift").write_text(swift)
        base = {**os.environ, "CI_QUALITY_TOOLS_DIR": str(self.tmp / "cache"), **env}
        return subprocess.run(["bash", str(ROOT / f"scripts/ci/{kind}/lint.sh")], cwd=self.project, env=base,
                              capture_output=True, text=True)


class SwiftLintStubbed(SwiftLintCase):
    def table(self, program: str | None, sha: str | None = None) -> str:
        """A table whose swiftlint is a zip holding the given script (or nothing is served), for this platform."""
        archive = self.tmp / "swiftlint.zip"
        if program is not None:
            with zipfile.ZipFile(archive, "w") as out:
                out.writestr("swiftlint", "#!/bin/sh\n" + program)
        real = hashlib.sha256(archive.read_bytes()).hexdigest() if archive.exists() else "0" * 64
        table = self.tmp / "tools.tsv"
        table.write_text("\t".join(["swiftlint", "9.0.0", "any", "unzip", archive.as_uri(), sha or real]) + "\n")
        return str(table)

    def stubbed(self, kind: str, table: str) -> subprocess.CompletedProcess[str]:
        # On Linux the script asks swiftc for the toolchain: a stub toolchain stands in.
        lib = self.tmp / "toolchain/usr/lib"
        (lib / "swift").mkdir(parents=True, exist_ok=True)
        (lib / "libsourcekitdInProc.so").touch()
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir(exist_ok=True)
        (bin_dir / "swiftc").write_text(f'#!/bin/sh\necho \'{{"paths":{{"runtimeResourcePath":"{lib}/swift"}}}}\'\n')
        # A swiftlint already on the machine is never used.
        (bin_dir / "swiftlint").write_text("#!/bin/sh\necho system swiftlint\nexit 0\n")
        for stub in bin_dir.iterdir():
            stub.chmod(0o755)
        return self.lint(kind, CLEAN, CI_QUALITY_TOOLS_TABLE=table, PATH=f"{bin_dir}:{os.environ['PATH']}")

    def test_both_kinds_install_the_pinned_swiftlint_and_run_it_strict(self) -> None:
        table = self.table('echo "pinned $*"\n')
        for kind in KINDS:
            result = self.stubbed(kind, table)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("pinned lint --strict", result.stdout)
            self.assertNotIn("system swiftlint", result.stdout)

    def test_a_missing_swiftlint_fails(self) -> None:
        cases = {
            "cannot be installed": self.table(None),
            "cannot be started": None,
        }
        for message, table in cases.items():
            for kind in KINDS:
                result = self.stubbed(kind, table or self.table("exit 3\n"))
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(f"SwiftLint {message}", result.stderr)
                self.assertNotIn("system swiftlint", result.stdout)

    def test_a_checksum_mismatch_fails(self) -> None:
        result = self.stubbed("xcode", self.table("exit 0\n", sha="1" * 64))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("checksum mismatch", result.stderr)


@unittest.skipUnless(os.environ.get("GITHUB_ACTIONS") == "true" and platform.system() == "Linux",
                     "runs the real SwiftLint on a Linux runner of GitHub")
class SwiftLintReal(SwiftLintCase):
    def test_a_rule_that_needs_sourcekit_fails_and_a_clean_file_passes(self) -> None:
        for kind in KINDS:
            bad = self.lint(kind, VIOLATION)
            print(kind, "violation: exit", bad.returncode, "\n" + bad.stdout + bad.stderr)
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn("statement_position", bad.stdout)
            good = self.lint(kind, CLEAN)
            print(kind, "clean: exit", good.returncode, "\n" + good.stdout + good.stderr)
            self.assertEqual(good.returncode, 0, good.stdout + good.stderr)


if __name__ == "__main__":
    unittest.main()
