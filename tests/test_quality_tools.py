"""The quality stage installs the analyzers a machine lacks (scripts/ci/quality-tools.sh): no network, curl is a stub."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from tests import test_quality_stage as stage

ROOT, sarif_with, stub = stage.ROOT, stage.sarif_with, stage.stub
fixture_setup = stage.QualityStageScripts.setUp  # the project, stub PATH and system tools; none of that class's tests

INSTALLER_TOOLS = ("uname", "mktemp", "cut", "head", "tail", "mv", "ln", "tar", "sha256sum", "unzip", "cp", "wc", "sort")


class QualityToolsInstall(unittest.TestCase):
    def setUp(self) -> None:
        fixture_setup(self)
        for tool in INSTALLER_TOOLS:
            found = shutil.which(tool)
            if found and not (self.system / tool).exists():
                (self.system / tool).symlink_to(found)
        self.cache = self.tmp / "cache"
        self.served = self.tmp / "served"
        self.served.mkdir()
        self.curl_log = self.tmp / "curl.log"
        # curl serves a file of that name from self.served, or fails like an unreachable host
        (self.bin / "curl").write_text(f"""#!{sys.executable}
import shutil, sys
args = sys.argv[1:]
url, out = args[-1], args[args.index("-o") + 1]
open({str(self.curl_log)!r}, "a").write(url + "\\n")
try:
    shutil.copy({str(self.served)!r} + "/" + url.rsplit("/", 1)[1], out)
except FileNotFoundError:
    sys.exit(22)
""")
        (self.bin / "curl").chmod(0o755)

    def serve_osv(self, sha: str | None = None) -> None:
        """osv-scanner 2.0.0 is served as a binary (kind file); the table pins its checksum (sha, or the real one)."""
        stub(self.served / "osv-scanner_any", stdout=sarif_with(f"file://{self.root}/pubspec.lock", "GHSA-1"), code=1)
        real = hashlib.sha256((self.served / "osv-scanner_any").read_bytes()).hexdigest()
        row = "\t".join(["osv-scanner", "2.0.0", "any", "file", "https://example.test/osv-scanner_any", sha or real])
        (self.tmp / "tools.tsv").write_text("# test table\n" + row + "\n")

    def run_swiftpm(self):
        env = {"PATH": f"{self.bin}:{self.system}", "HOME": str(self.tmp), "CI_QUALITY_TOOLS_DIR": str(self.cache),
               "CI_QUALITY_TOOLS_TABLE": str(self.tmp / "tools.tsv")}
        result = subprocess.run(["bash", str(ROOT / "scripts/ci/swiftpm/quality.sh")], cwd=self.project, env=env,
                                capture_output=True, text=True)
        summary = json.loads((self.project / ".quality/summary.json").read_text())
        return result, {a["name"]: a for a in summary["analyzers"]}

    def downloads(self) -> int:
        return len(self.curl_log.read_text().splitlines()) if self.curl_log.exists() else 0

    def test_a_missing_tool_is_installed_to_the_cache_then_used_and_reused(self):
        self.serve_osv()
        result, analyzers = self.run_swiftpm()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        installed = self.cache / "osv-scanner-2.0.0/bin/osv-scanner"
        self.assertTrue(installed.is_file())
        self.assertTrue(analyzers["osv"]["ran"])
        self.assertEqual(self.downloads(), 1)
        self.assertEqual(analyzers["lizard"]["note"], "lizard is not installed")  # not in the table: just skipped
        result, analyzers = self.run_swiftpm()  # the next run uses the cache
        self.assertTrue(analyzers["osv"]["ran"])
        self.assertEqual(self.downloads(), 1)

    def test_a_tool_that_is_present_is_used_as_it_is(self):
        self.serve_osv()
        stub(self.bin / "osv-scanner", stdout=sarif_with(f"file://{self.root}/pubspec.lock", "GHSA-1"), code=1)
        result, analyzers = self.run_swiftpm()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(analyzers["osv"]["ran"])
        self.assertEqual(self.downloads(), 0)
        self.assertFalse(self.cache.exists())

    def test_a_checksum_mismatch_skips_the_analyzer_and_installs_nothing(self):
        self.serve_osv(sha="0" * 64)
        result, analyzers = self.run_swiftpm()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("checksum mismatch for osv-scanner_any", result.stdout)
        self.assertFalse(analyzers["osv"]["ran"])
        self.assertEqual(analyzers["osv"]["note"], "osv-scanner is not installed")
        self.assertFalse((self.cache / "osv-scanner-2.0.0").exists())

    def test_a_failed_download_skips_the_analyzer(self):
        self.serve_osv()
        (self.served / "osv-scanner_any").unlink()
        result, analyzers = self.run_swiftpm()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("quality: osv-scanner not installed: download of osv-scanner_any failed", result.stdout)
        self.assertFalse(analyzers["osv"]["ran"])

    def test_the_real_table_pins_every_tool_for_all_four_platforms(self):
        rows = [line.split("\t") for line in (ROOT / "scripts/ci/quality-tools.tsv").read_text().splitlines()
                if line and not line.startswith("#")]
        for row in rows:
            self.assertEqual(len(row), 6, row)
            self.assertRegex(row[5], r"^[0-9a-f]{64}$")
            self.assertTrue(row[4].startswith("https://"), row)
        for tool in ("osv-scanner", "gitleaks", "swiftlint"):
            self.assertEqual({r[2] for r in rows if r[0] == tool},
                             {"linux_amd64", "linux_arm64", "darwin_amd64", "darwin_arm64"})
        self.assertEqual({r[1] for r in rows if r[0] == "swiftlint"}, {"0.65.1"})  # one version on Linux and macOS
        self.assertEqual({r[2] for r in rows if r[0] == "lizard"}, {"any"})


if __name__ == "__main__":
    unittest.main()
