"""What lizard and PMD CPD measure (CW#1340): source files, never tests, fixtures, test support or pictures."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
MEASURED = ("lib/a.dart", "lib/contest/latest.dart", "android/app/src/main/A.kt", "Sources/Speed/SpeedTest.swift",
            "app/testing.py", "src/a.ts")
TESTS = ("test/a_test.dart", "integration_test/run.dart", "test_driver/driver.dart", "packages/test_kit/lib/kit.dart",
         "test/fixtures/made.py", "app/src/androidTest/A.kt", "AppTests/A.swift", "App.Tests/A.cs", "app/test_main.py",
         "src/a.spec.ts", "lib/widget_test.dart")
NOT_SOURCE = ("store/phone/8-backups.png", "docs/notes.md", "assets/data.json")
# Each stub names every file of the list it is given: lizard as a finding, PMD in the file it is told to write to.
LIZARD = """import sys
for name in open(sys.argv[sys.argv.index("--input_file") + 1]).read().splitlines():
    print(f"./{name}:1: warning: build has 80 NLOC, 16 CCN, 400 token, 3 PARAM, 90 length, 0 ND")
"""
PMD = """import os, shutil, sys
shutil.copy(sys.argv[sys.argv.index("--file-list") + 1], os.environ["HOME"] + "/cpd-files")
print('<?xml version="1.0"?><pmd-cpd xmlns="https://pmd-code.org/schema/cpd-report"></pmd-cpd>')
"""


class Measured(unittest.TestCase):
    def test_lizard_and_cpd_leave_out_tests_and_pictures_and_keep_the_app(self):
        with tempfile.TemporaryDirectory() as folder:
            project, tools = Path(folder, "project"), Path(folder, "bin")
            for name in (*MEASURED, *TESTS, *NOT_SOURCE):
                (project / name).parent.mkdir(parents=True, exist_ok=True)
                (project / name).write_text("x\n")
            tools.mkdir()
            for name, body in (("lizard", LIZARD), ("pmd", PMD)):
                (tools / name).write_text(f"#!{sys.executable}\n{body}")
                (tools / name).chmod(0o755)
            subprocess.run(["git", "init", "-q", str(project)], check=True)
            subprocess.run(["git", "add", "."], cwd=project, check=True)
            script = f'. "{ROOT}/scripts/ci/quality-common.sh"; quality_common python; quality_finish'
            env = {**os.environ, "PATH": f"{tools}:{os.environ['PATH']}", "HOME": folder}
            done = subprocess.run(["bash", "-c", script], cwd=project, env=env, capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            sarif = json.loads((project / ".quality/lizard.sarif").read_text())
            found = [r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
                     for run in sarif["runs"] for r in run["results"]]
            self.assertEqual(sorted(found), sorted(MEASURED))
            copied = Path(folder, "cpd-files").read_text().splitlines()
            self.assertEqual(sorted(copied), sorted((*MEASURED, *NOT_SOURCE)))


if __name__ == "__main__":
    unittest.main()
