"""The test stage runs only the tests in CI_TEST_SELECTORS (space separated); without it, the whole suite."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
BASH = "/bin/bash" if Path("/bin/bash").exists() else shutil.which("bash")  # macOS: Bash 3.2
HOSTILE = "a*;$(touch${IFS}pwned)`id`|&x"

# One fake for every tool: it records its arguments; `dotnet` also writes a results file unless the filter says "Missing".
FAKE = f"""#!{sys.executable}
import json, os, sys
name, args = os.path.basename(sys.argv[0]), sys.argv[1:]
if name == "nproc":
    print(4)
    sys.exit()
with open(os.environ["CALLS"], "a") as calls:
    calls.write(json.dumps([name, *args]) + "\\n")
if name == "npm" and args[:1] == ["ci"]:
    os.makedirs("node_modules", exist_ok=True)
if name == "dotnet" and "--results-directory" in args and not any("Missing" in a for a in args):
    with open(os.path.join(args[args.index("--results-directory") + 1], "run.trx"), "w") as trx:
        trx.write('<UnitTestResult testName="x" />')
"""


def without_report(call: list) -> list:
    """The call without the arguments that make the tool write its report (test_report_lines.py)."""
    kept, skip = [], False
    for index, arg in enumerate(call):
        # after a tool's own `--` every word is a test (npm's `--` hands the options on to the script)
        if arg == "--" and call[0] != "npm":
            return kept + call[index:]
        if skip:
            skip = False
        elif arg in ("--file-reporter", "--results-directory", "--logger", "-o"):
            skip = True
        elif not arg.startswith("--junitxml="):
            kept.append(arg)
    return kept


class StageSelectorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.bin, self.project, self.calls = root / "bin", root / "project", root / "calls"
        self.bin.mkdir()
        self.project.mkdir()
        for tool in ("flutter", "npm", "python", "pip", "dotnet", "nproc"):
            (self.bin / tool).write_text(FAKE)
            (self.bin / tool).chmod(0o755)
        (self.project / "package.json").write_text("{}")
        (self.project / "package-lock.json").write_text("{}")  # npm ci needs it
        (self.project / "test_a.py").write_text("")
        (self.project / ".venv/bin").mkdir(parents=True)
        (self.project / ".venv/bin/activate").write_text("")
        subprocess.run(["git", "init", "-q"], cwd=self.project, check=True)
        subprocess.run(["git", "add", "test_a.py"], cwd=self.project, check=True)

    def run_stage(self, kind: str, selectors: str | None = None, **extra: str) -> tuple[int, list]:
        env = {k: v for k, v in os.environ.items() if k not in ("CI_TEST_SELECTORS", "RUNNER_ENVIRONMENT")}
        env.update(PATH=f"{self.bin}{os.pathsep}{env['PATH']}", CALLS=str(self.calls), TMPDIR=self.temp.name, **extra)
        if selectors is not None:
            env["CI_TEST_SELECTORS"] = selectors
        self.calls.write_text("")
        result = subprocess.run([BASH, str(ROOT / "scripts/ci" / kind / "test.sh")], cwd=self.project, env=env,
                                capture_output=True, text=True, check=False)
        calls = [without_report(json.loads(line)) for line in self.calls.read_text().splitlines()]
        runs = {"flutter": "test", "npm": "test", "python": "-m", "dotnet": "test"}
        return result.returncode, [c[1:] for c in calls if c[1:2] == [runs.get(c[0])]]

    def test_no_selectors_runs_the_whole_suite_as_before(self) -> None:
        expected = {"flutter": ["test"], "node": ["test"], "python": ["-m", "pytest", "-q"],
                    "dotnet": ["test", "-c", "Release"]}
        for kind, command in expected.items():
            for selectors in (None, "", "  "):
                with self.subTest(kind=kind, selectors=selectors):
                    self.assertEqual(self.run_stage(kind, selectors), (0, [command]))

    def test_selectors_are_passed_as_literal_arguments(self) -> None:
        prefix = {"flutter": ["test", "--"], "node": ["test", "--"], "python": ["-m", "pytest", "-q", "--"]}
        for kind, command in prefix.items():
            with self.subTest(kind=kind):
                self.assertEqual(self.run_stage(kind, f"test/one {HOSTILE}"), (0, [[*command, "test/one", HOSTILE]]))
                self.assertFalse((self.project / "pwned").exists())

    def test_dotnet_filters_one_run_per_selector_with_operators_escaped(self) -> None:
        code, runs = self.run_stage("dotnet", "A.One B(x|y)&!=~*")
        self.assertEqual(code, 0)
        self.assertEqual([run[run.index("--filter") + 1] for run in runs],
                         ["FullyQualifiedName~A.One", "FullyQualifiedName~B\\(x\\|y\\)\\&\\!\\=\\~*"])

    def test_dotnet_fails_on_a_selector_that_matches_no_test(self) -> None:
        self.assertNotEqual(self.run_stage("dotnet", "A.One Missing")[0], 0)

    def test_flutter_uses_every_core_only_on_a_github_hosted_runner(self) -> None:
        hosted = self.run_stage("flutter", RUNNER_ENVIRONMENT="github-hosted")
        self.assertEqual(hosted, (0, [["test", "--concurrency=4"]]))
        self.assertEqual(self.run_stage("flutter", RUNNER_ENVIRONMENT="self-hosted"), (0, [["test"]]))
        (self.project / "dart_test.yaml").write_text("concurrency: 1\n")
        self.assertEqual(self.run_stage("flutter", RUNNER_ENVIRONMENT="github-hosted"), (0, [["test"]]))


if __name__ == "__main__":
    unittest.main()
