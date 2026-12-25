"""The quality stage (docs/convention-ci.md, "Quality stage"): each kind's script with stub tools on PATH, the SARIF
converter, summary.json, a missing tool being skipped and a crashed tool failing the stage."""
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
sys.path.insert(0, str(ROOT / "scripts/ci"))
import cpd_dart_view  # noqa: E402
import quality_sarif as qs  # noqa: E402

SYSTEM_TOOLS = ("bash", "sh", "git", "head", "mkdir", "rm", "cat", "dirname", "find", "grep", "env", "sed", "tr",
                "ls", "chmod", "printf", "awk", "mktemp", "mv")
# The tracked files of the fixture project: every finding of the stubs below names one of them.
TRACKED = ("lib/a.dart", "lib/b.dart", "pubspec.lock", "Sources/A.swift", "app/A.kt", "app/main.py", "src/a.ts",
           "src/old.ts", "src/ui/a.ts", "src/db/b.ts")
LIZARD = "./lib/a.dart:3: warning: build has 80 NLOC, 16 CCN, 400 token, 3 PARAM, 90 length, 0 ND\n"
CPD = """<?xml version="1.0"?><pmd-cpd xmlns="https://pmd-code.org/schema/cpd-report">
<duplication lines="12" tokens="140"><file line="10" endline="21" path="{root}/lib/a.dart"/>
<file line="40" endline="51" path="{root}/lib/b.dart"/><codefragment>x</codefragment></duplication></pmd-cpd>"""
DART = ("WARNING|STATIC_WARNING|UNUSED_LOCAL_VARIABLE|{root}/lib/a.dart|2|7|1|The value of the local variable 'x' isn't used.\n"
        "ERROR|COMPILE_TIME_ERROR|INVALID_ASSIGNMENT|{root}/lib/a.dart|3|11|3|A value of type 'String' can't be assigned.\n")
CUSTOM_LINT = "  lib/a.dart:4:6 • Avoid print in production code • avoid_print_custom • WARNING\n"
VULTURE = "./app/main.py:12: unused function 'helper' (60% confidence)\n"
IMPORT_LINTER = "Broken contracts\n----------------\n\nLayers\n------\n\napp.domain is not allowed to import app.web:\n"
ESLINT = [{"filePath": "{root}/src/a.ts", "messages": [
    {"ruleId": "no-unused-vars", "severity": 2, "message": "'x' is defined but never used.", "line": 3, "column": 7}]}]
KNIP = [{"check_name": "Unused files", "description": "src/old.ts", "severity": "major",
         "location": {"path": "src/old.ts", "lines": {"begin": 1}}}]
DEPCRUISE = {"summary": {"violations": [{"from": "src/ui/a.ts", "to": "src/db/b.ts",
                                         "rule": {"name": "no-ui-to-db", "severity": "error"}}]}}


def sarif_with(uri: str, rule: str = "R1", text: str = "a finding") -> str:
    return json.dumps({"version": "2.1.0", "runs": [{"tool": {"driver": {"name": rule}}, "results": [
        {"ruleId": rule, "level": "warning", "message": {"text": text},
         "locations": [{"physicalLocation": {"artifactLocation": {"uri": uri}, "region": {"startLine": 2}}}]}]}]})


def stub(path: Path, stdout: str = "", code: int = 0, write_flag: str = "", write: str = "", log: str = "",
         version: str = "") -> None:
    """A Python stub: prints its version, or stdout, and may write a file named by an argument; with log it appends
    its name and arguments (a JSON list) to that file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"""#!{sys.executable}
import json, sys
args = sys.argv[1:]
if args[:1] in (["--version"], ["version"]):
    print({version or path.name + " 9.9.9"!r}); sys.exit(0)
if {log!r}:
    open({log!r}, "a").write(json.dumps([{path.name!r}] + args) + "\\n")
flag, body = {write_flag!r}, {write!r}
if flag:
    for i, a in enumerate(args):
        if a == flag:
            open(args[i + 1], "w").write(body)
        elif flag.endswith(":") and a.startswith(flag):
            open(a[len(flag):], "w").write(body)
sys.stdout.write({stdout!r})
sys.exit({code})
""")
    path.chmod(0o755)


class QualityStageScripts(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.project = self.tmp / "project"
        for name in TRACKED:
            (self.project / name).parent.mkdir(parents=True, exist_ok=True)
            (self.project / name).write_text("x\n")
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        subprocess.run(["git", "add", "."], cwd=self.project, check=True)
        self.root = os.path.realpath(self.project)
        self.system = self.tmp / "system"
        self.system.mkdir()
        for tool in SYSTEM_TOOLS:
            found = shutil.which(tool)
            if found:
                (self.system / tool).symlink_to(found)
        self.bin = self.tmp / "bin"
        # python3: real, except `python3 -m venv <dir>` makes a .venv whose activate keeps the stubs on PATH
        self.bin.mkdir()
        (self.bin / "python3").write_text(
            f'#!/bin/sh\nif [ "$1 $2" = "-m venv" ]; then mkdir -p "$3/bin"; : > "$3/bin/activate"; exit 0; fi\n'
            f'exec {sys.executable} "$@"\n')
        (self.bin / "python3").chmod(0o755)
        stub(self.bin / "pip")

    def common_stubs(self, skip: tuple = ()) -> None:
        tools = {"lizard": dict(stdout=LIZARD, code=1), "pmd": dict(stdout=CPD.format(root=self.root), code=4),
                 "osv-scanner": dict(stdout=sarif_with(f"file://{self.root}/pubspec.lock", "GHSA-1"), code=1)}
        # What the real tools print for --version: PMD draws a banner first, lizard the bare number.
        for name, version in (("lizard", "1.26.2"), ("pmd", "  \u2588\u2588\u2588\u2588    \u2588\u2588\u2588\u2588\nPMD 7.30.0 (c07be4e7, 2026-11-27T07:56:20Z)"),
                              ("osv-scanner", "osv-scanner version: 2.8.1\nosv-scalibr version: 0.5.4")):
            tools[name]["version"] = version
        for name, spec in tools.items():
            if name not in skip:
                stub(self.bin / name, **spec)

    def run_kind(self, kind: str) -> tuple[subprocess.CompletedProcess, dict]:
        env = {"PATH": f"{self.bin}:{self.system}", "HOME": str(self.tmp)}
        result = subprocess.run(["bash", str(ROOT / "scripts/ci" / kind / "quality.sh")], cwd=self.project, env=env,
                                capture_output=True, text=True)
        summary_path = self.project / ".quality/summary.json"
        summary = json.loads(summary_path.read_text()) if summary_path.is_file() else {}
        return result, summary

    def assert_sarif(self, name: str, results: int) -> list:
        sarif = json.loads((self.project / f".quality/{name}.sarif").read_text())
        self.assertEqual(sarif["version"], "2.1.0")
        found = [r for run in sarif["runs"] for r in run["results"]]
        self.assertEqual(len(found), results, name)
        for result in found:
            self.assertRegex(result["partialFingerprints"]["qualityFingerprint/v1"], r"^[0-9a-f]{32}$")
            for location in result.get("locations", []):
                uri = location["physicalLocation"]["artifactLocation"]["uri"]
                self.assertFalse(uri.startswith(("/", "file:", "./")), uri)
        return found

    def assert_ran(self, summary: dict, names: list[str]) -> None:
        by_name = {a["name"]: a for a in summary["analyzers"]}
        for name in names:
            self.assertTrue(by_name[name]["ran"], name)
            self.assertTrue(by_name[name]["complete"], name)
            self.assertEqual(by_name[name]["sarif"], f"{name}.sarif")
            self.assertTrue(by_name[name]["version"], name)
        self.assertEqual(summary["failed"], [])

    def test_flutter(self):
        self.common_stubs()
        (self.project / "pubspec.yaml").write_text("dev_dependencies:\n  custom_lint: ^0.7.0\n")
        stub(self.bin / "flutter")
        (self.bin / "dart").write_text(f"#!/bin/sh\ncase \"$1\" in\n --version) echo 'Dart SDK version: 3.9.0';;\n"
                                       f" analyze) printf %s \"{DART.format(root=self.root)}\"; exit 3;;\n"
                                       f" run) printf %s '{CUSTOM_LINT}'; exit 1;;\nesac\n")
        (self.bin / "dart").chmod(0o755)
        result, summary = self.run_kind("flutter")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_ran(summary, ["lizard", "cpd", "osv", "flutter-analyze", "custom-lint"])
        self.assertEqual({a["name"]: a["version"] for a in summary["analyzers"]},
                         {"lizard": "1.26.2", "cpd": "7.30.0", "osv": "2.8.1", "flutter-analyze": "3.9.0",
                          "custom-lint": "3.9.0"})
        self.assertIn("quality: cpd (dart) running (7.30.0)", result.stdout)
        self.assertEqual(self.assert_sarif("lizard", 1)[0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"],
                         "lib/a.dart")
        cpd = self.assert_sarif("cpd", 1)[0]
        self.assertEqual(len(cpd["locations"]), 2)
        self.assertEqual({r["level"] for r in self.assert_sarif("flutter-analyze", 2)}, {"warning", "error"})
        self.assertEqual(self.assert_sarif("custom-lint", 1)[0]["ruleId"], "avoid_print_custom")
        self.assertEqual(self.assert_sarif("osv", 1)[0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"],
                         "pubspec.lock")
        self.assertIn("quality: ran lizard, cpd, osv, flutter-analyze, custom-lint", result.stdout)

    def test_xcode_and_swiftpm(self):
        for kind in ("xcode", "swiftpm"):
            with self.subTest(kind=kind):
                self.common_stubs()
                (self.project / ".periphery.yml").write_text("targets: [App]\n")
                stub(self.bin / "swiftlint", stdout=sarif_with(f"{self.root}/Sources/A.swift", "force_cast"), code=2)
                stub(self.bin / "periphery", stdout=json.dumps([{"check_name": "unused", "description": "Unused x",
                     "severity": "major", "location": {"path": "Sources/A.swift", "positions": {"begin": {"line": 4}}}}]))
                result, summary = self.run_kind(kind)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assert_ran(summary, ["lizard", "cpd", "osv", "swiftlint", "periphery"])
                self.assertEqual(self.assert_sarif("swiftlint", 1)[0]["ruleId"], "force_cast")
                self.assertEqual(self.assert_sarif("periphery", 1)[0]["level"], "warning")

    def test_gradle(self):
        self.common_stubs()
        (self.project / "detekt.yml").write_text("style: {}\n")
        stub(self.bin / "detekt-cli", code=2, write_flag="sarif:", write=sarif_with("app/A.kt", "MagicNumber"))
        result, summary = self.run_kind("gradle")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_ran(summary, ["lizard", "cpd", "osv", "detekt"])
        self.assertEqual(summary["analyzers"][1]["exitCodes"], [4, 4])  # CPD once per language (kotlin, java)
        self.assertEqual(self.assert_sarif("detekt", 1)[0]["ruleId"], "MagicNumber")

    def test_node(self):
        self.common_stubs()
        (self.project / ".dependency-cruiser.js").write_text("module.exports = {};\n")
        stub(self.bin / "npm")
        bin_dir = self.project / "node_modules/.bin"
        stub(bin_dir / "eslint", stdout=json.dumps(ESLINT).replace("{root}", self.root), code=1)
        stub(bin_dir / "knip", stdout=json.dumps(KNIP))
        stub(bin_dir / "depcruise", stdout=json.dumps(DEPCRUISE), code=1)
        result, summary = self.run_kind("node")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_ran(summary, ["lizard", "cpd", "osv", "eslint", "knip", "dependency-cruiser"])
        self.assertEqual(self.assert_sarif("eslint", 1)[0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"],
                         "src/a.ts")
        self.assertEqual(self.assert_sarif("knip", 1)[0]["ruleId"], "Unused files")
        self.assertEqual(self.assert_sarif("dependency-cruiser", 1)[0]["ruleId"], "no-ui-to-db")

    def test_python(self):
        self.common_stubs()
        (self.project / "pyproject.toml").write_text("[tool.importlinter]\nroot_package = 'app'\n")
        stub(self.bin / "ruff", stdout=sarif_with(f"file://{self.root}/app/main.py", "F401"))
        stub(self.bin / "vulture", stdout=VULTURE, code=3)
        stub(self.bin / "lint-imports", stdout=IMPORT_LINTER, code=1)
        result, summary = self.run_kind("python")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_ran(summary, ["lizard", "cpd", "osv", "ruff", "vulture", "import-linter"])
        self.assertEqual(self.assert_sarif("vulture", 1)[0]["ruleId"], "unused-function")
        self.assertEqual(self.assert_sarif("import-linter", 1)[0]["ruleId"], "broken-contract")
        # report.json: one run per analyzer that ran, the documents Agent State records (tests/test_quality_runs.py)
        report = {d["analyzer"]: d["run"] for d in json.loads((self.project / ".quality/report.json").read_text())}
        self.assertEqual(set(report), {"lizard", "cpd", "osv", "ruff", "vulture", "import-linter"})
        self.assertEqual([(f["rule"], f["file"], f["severity"]) for f in report["ruff"]["findings"]], [("F401", "app/main.py", "medium")])
        self.assertTrue(all(r["scope"] == "repository" and r["observed_at"] <= r["finished_at"] for r in report.values()))

    def test_dotnet(self):
        self.common_stubs()
        log = self.stage_log = self.tmp / "calls.jsonl"
        stub(self.bin / "pmd", stdout=CPD.format(root=self.root), code=4, log=str(log))
        result, summary = self.run_kind("dotnet")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_ran(summary, ["lizard", "cpd", "osv"])
        languages = [json.loads(l)[json.loads(l).index("--language") + 1] for l in log.read_text().splitlines()]
        self.assertEqual(languages, ["cs", "typescript"])

    def test_a_file_cpd_cannot_read_is_named_and_the_run_is_incomplete(self):
        self.common_stubs()
        code = "final s = 'x ${pair.$1}';\n"
        (self.project / "lib/a.dart").write_text(code)
        log = self.tmp / "read.txt"
        # A CPD that reads the listed files, finds a clone in a.dart and cannot lex b.dart.
        (self.bin / "pmd").write_text(f"""#!{sys.executable}
import sys
if "--file-list" not in sys.argv: sys.exit(0)
a, b = [n for n in open(sys.argv[sys.argv.index("--file-list") + 1]).read().split() if n.endswith(".dart")]
open({str(log)!r}, "w").write(open(a).read())
print('<pmd-cpd><error filename="%s" msg="Lexical error"/><duplication lines="1" tokens="100">'
      '<file line="1" path="%s"/><file line="1" path="%s"/></duplication></pmd-cpd>' % (b, a, a))
sys.exit(5)
""")
        result, summary = self.run_kind("flutter")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("${", log.read_text())  # CPD read the view
        self.assertEqual((self.project / "lib/a.dart").read_text(), code)  # the repository did not change
        self.assertIn("quality: cpd: not analyzed: lib/b.dart: Lexical error", result.stdout)
        by_name = {a["name"]: a for a in summary["analyzers"]}
        self.assertFalse(by_name["cpd"]["complete"])
        self.assertIn("lib/b.dart: Lexical error", by_name["cpd"]["note"])
        where = self.assert_sarif("cpd", 1)[0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
        self.assertEqual(where, "lib/a.dart")
        self.assert_sarif("lizard", 1)
        report = {d["analyzer"]: d["run"] for d in json.loads((self.project / ".quality/report.json").read_text())}
        self.assertEqual((report["cpd"]["complete"], len(report["cpd"]["findings"])), (False, 1))
        self.assertTrue(report["lizard"]["complete"])

    def test_architecture_tools_run_only_with_their_config(self):
        self.common_stubs()
        stub(self.bin / "ruff", stdout=sarif_with("app/main.py"))
        stub(self.bin / "vulture")
        stub(self.bin / "lint-imports", code=1, stdout=IMPORT_LINTER)
        result, summary = self.run_kind("python")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("import-linter", [a["name"] for a in summary["analyzers"]])

    def test_a_missing_tool_is_skipped_and_never_fails_the_stage(self):
        self.common_stubs(skip=("lizard", "osv-scanner"))
        stub(self.bin / "detekt-cli", write_flag="sarif:", write=sarif_with("app/A.kt"))
        result, summary = self.run_kind("gradle")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("quality: lizard skipped (lizard is not installed)", result.stdout)
        by_name = {a["name"]: a for a in summary["analyzers"]}
        self.assertFalse(by_name["lizard"]["ran"])
        self.assertEqual(by_name["lizard"]["note"], "lizard is not installed")
        self.assertIsNone(by_name["osv"]["sarif"])
        self.assertEqual(summary["skipped"], ["lizard", "osv"])
        self.assertFalse((self.project / ".quality/lizard.sarif").exists())

    def test_nothing_installed_still_writes_the_summary(self):
        result, summary = self.run_kind("swiftpm")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(summary["ran"], [])
        self.assertEqual(set(summary["skipped"]), {"lizard", "cpd", "osv", "swiftlint"})

    def test_a_crashed_tool_fails_the_stage_but_the_others_are_kept(self):
        self.common_stubs()
        stub(self.bin / "detekt-cli", code=1)  # 1 = unexpected error, not "issues found"
        result, summary = self.run_kind("gradle")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(summary["failed"], ["detekt"])
        self.assert_sarif("lizard", 1)

    def test_unreadable_output_is_a_crash(self):
        self.common_stubs()
        stub(self.bin / "swiftlint", stdout="this is not json")
        result, summary = self.run_kind("xcode")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(summary["failed"], ["swiftlint"])
        self.assertIn("unreadable output", {a["name"]: a for a in summary["analyzers"]}["swiftlint"]["note"])

    def test_a_rerun_replaces_the_previous_results(self):
        self.common_stubs()
        stub(self.bin / "swiftlint", stdout=sarif_with("Sources/A.swift"))
        self.run_kind("xcode")
        first = self.assert_sarif("swiftlint", 1)[0]["partialFingerprints"]
        os.remove(self.bin / "swiftlint")
        result, summary = self.run_kind("xcode")
        self.assertEqual(result.returncode, 0)
        self.assertFalse((self.project / ".quality/swiftlint.sarif").exists())
        self.assertTrue(first)


KINDS = {"flutter": ["lizard", "cpd", "osv", "flutter-analyze", "custom-lint"],
         "xcode": ["swiftlint"], "swiftpm": ["swiftlint"], "gradle": ["detekt"],
         "node": ["eslint", "knip", "dependency-cruiser"], "python": ["ruff", "vulture"], "dotnet": []}


class TrackedFilesOnly(unittest.TestCase):
    """Every analyzer reads only the tracked files: an agent worktree under .worktrees/, a git-ignored folder and an
    untracked file are never passed to a tool, and a finding a tool reports there anyway is dropped (CW#1313)."""
    OUTSIDE = (".worktrees/copy/", "ignored/", "untracked/")

    def setUp(self) -> None:
        stage = QualityStageScripts("run_kind")
        stage.setUp()
        self.addCleanup(stage.doCleanups)
        self.stage, self.project, self.bin, self.root = stage, stage.project, stage.bin, stage.root
        (self.project / ".gitignore").write_text(".worktrees/\nignored/\n")
        (self.project / "pubspec.yaml").write_text("dev_dependencies:\n  custom_lint: ^0.7.0\n")
        subprocess.run(["git", "add", ".gitignore", "pubspec.yaml"], cwd=self.project, check=True)
        for prefix in self.OUTSIDE:  # the same files again, outside the tracked ones
            for name in TRACKED:
                (self.project / prefix / name).parent.mkdir(parents=True, exist_ok=True)
                (self.project / prefix / name).write_text("x\n")
        self.log = self.stage.tmp / "calls.jsonl"

    def both(self, path: str) -> list[str]:
        """A finding's path in the tracked file and in each copy outside the tracked files."""
        return [path] + [prefix + path for prefix in self.OUTSIDE]

    def tools(self) -> None:
        """Stubs of every analyzer, each reporting one finding in a tracked file and the same in every copy."""
        log, root = str(self.log), self.root

        def sarif(path: str, rule: str) -> str:
            return json.dumps({"version": "2.1.0", "runs": [{"tool": {"driver": {"name": rule}}, "results": [
                {"ruleId": rule, "level": "warning", "message": {"text": "a finding"}, "locations": [
                    {"physicalLocation": {"artifactLocation": {"uri": f"{root}/{p}"}, "region": {"startLine": 2}}}]}
                for p in self.both(path)]}]})
        stub(self.bin / "lizard", log=log, code=1, stdout="".join(LIZARD.replace("./lib/a.dart", f"./{p}")
                                                                  for p in self.both("lib/a.dart")))
        stub(self.bin / "pmd", log=log)
        stub(self.bin / "osv-scanner", log=log, code=1, stdout=sarif("pubspec.lock", "GHSA-1"))
        stub(self.bin / "flutter", log=log)
        analyze = "".join(f"WARNING|STATIC_WARNING|UNUSED_LOCAL_VARIABLE|{root}/{p}|2|7|1|unused\n"
                          for p in self.both("lib/a.dart"))
        custom_lint = "".join(f"  {p}:4:6 • Avoid print • avoid_print_custom • WARNING\n" for p in self.both("lib/a.dart"))
        (self.bin / "dart").write_text(f"""#!{sys.executable}
import json, sys
args = sys.argv[1:]
if args[:1] == ["--version"]:
    print("Dart SDK version: 3.9.0"); sys.exit(0)
open({log!r}, "a").write(json.dumps(["dart " + args[0]] + args[1:]) + "\\n")
sys.stdout.write({analyze!r} if args[0] == "analyze" else {custom_lint!r})
sys.exit(3 if args[0] == "analyze" else 1)
""")
        (self.bin / "dart").chmod(0o755)
        stub(self.bin / "swiftlint", log=log, code=2, stdout=sarif("Sources/A.swift", "force_cast"))
        stub(self.bin / "detekt-cli", log=log, code=2, write_flag="sarif:", write=sarif("app/A.kt", "MagicNumber"))
        stub(self.bin / "ruff", log=log, stdout=sarif("app/main.py", "F401"))
        stub(self.bin / "vulture", log=log, code=3, stdout="".join(
            f"./{p}:12: unused function 'helper' (60% confidence)\n" for p in self.both("app/main.py")))
        stub(self.bin / "npm", log=log)
        node = self.project / "node_modules/.bin"
        stub(node / "eslint", log=log, code=1, stdout=json.dumps([
            {"filePath": f"{root}/{p}", "messages": [{"ruleId": "no-unused-vars", "severity": 2, "message": "unused",
                                                      "line": 3, "column": 7}]} for p in self.both("src/a.ts")]))
        stub(node / "knip", log=log, stdout=json.dumps([
            {"check_name": "Unused files", "description": p, "severity": "major",
             "location": {"path": p, "lines": {"begin": 1}}} for p in self.both("src/old.ts")]))
        stub(node / "depcruise", log=log, code=1, stdout=json.dumps({"summary": {"violations": [
            {"from": p, "to": "src/db/b.ts", "rule": {"name": "no-ui-to-db", "severity": "error"}}
            for p in self.both("src/ui/a.ts")]}}))
        (self.project / ".dependency-cruiser.js").write_text("module.exports = {};\n")
        subprocess.run(["git", "add", ".dependency-cruiser.js"], cwd=self.project, check=True)

    def run_all(self) -> dict[str, list[str]]:
        """Runs every kind; the arguments of each tool (the last call of it)."""
        self.tools()
        calls: dict[str, list[str]] = {}
        for kind in KINDS:
            self.log.unlink(missing_ok=True)
            result, summary = self.stage.run_kind(kind)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.stage.assert_ran(summary, KINDS[kind])
            for line in self.log.read_text().splitlines():
                call = json.loads(line)
                calls[call[0]] = call[1:]
        return calls

    def test_no_analyzer_is_given_a_file_outside_the_tracked_files(self):
        calls = self.run_all()
        listed = (self.project / ".quality/raw/files.txt").read_text().splitlines()  # lizard and PMD CPD read it
        self.assertIn("app/main.py", listed)
        self.assertFalse([name for name in listed if name.startswith(self.OUTSIDE)])
        for tool, arguments in calls.items():
            for i, argument in enumerate(arguments):
                if any(prefix.rstrip("/") in argument for prefix in self.OUTSIDE):  # only to skip a folder
                    self.assertEqual((tool, arguments[i - 1]), ("eslint", "--ignore-pattern"), argument)
        self.assertEqual(calls["dart analyze"], ["--format=machine", "lib", "pubspec.yaml"])
        self.assertEqual(calls["swiftlint"][-2:], ["--force-exclude", "Sources/A.swift"])
        self.assertEqual(calls["detekt-cli"][calls["detekt-cli"].index("--input") + 1], "app/A.kt")
        self.assertEqual(calls["vulture"][-1], "app/main.py")
        self.assertEqual(calls["depcruise"][-5:], [".dependency-cruiser.js", "src/a.ts", "src/db/b.ts", "src/old.ts",
                                                   "src/ui/a.ts"])
        eslint = calls["eslint"]
        self.assertEqual(eslint[-1], ".")
        self.assertEqual([eslint[i + 1] for i, a in enumerate(eslint) if a == "--ignore-pattern"][:2],
                         [".worktrees/", "ignored/"])

    def test_findings_outside_the_tracked_files_are_dropped(self):
        self.tools()
        for kind, names in KINDS.items():
            with self.subTest(kind=kind):
                result, _ = self.stage.run_kind(kind)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                for name in names:
                    if name == "cpd":
                        continue
                    found = self.stage.assert_sarif(name, 1)
                    uri = found[0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
                    self.assertFalse(uri.startswith(self.OUTSIDE), (name, uri))
                    self.assertIn(f"quality: {name}: dropped 3 findings outside the tracked files", result.stdout)

    def test_an_analyzer_without_tracked_files_of_its_language_is_skipped(self):
        self.tools()
        subprocess.run(["git", "rm", "-q", "--cached", "app/A.kt"], cwd=self.project, check=True)
        result, summary = self.stage.run_kind("gradle")  # the copies of A.kt under .worktrees/ and ignored/ remain
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("quality: detekt skipped (no tracked *.kt *.kts)", result.stdout)
        self.assertEqual({a["name"]: a for a in summary["analyzers"]}["detekt"]["note"], "no tracked *.kt *.kts")
        self.assertNotIn("detekt-cli", self.log.read_text())


class Converter(unittest.TestCase):
    def test_lizard_cpd_and_dart_convert_to_sarif_results(self):
        self.assertEqual(qs.conv_lizard(LIZARD)[0][0]["locations"][0]["physicalLocation"]["region"], {"startLine": 3})
        results, errors = qs.conv_cpd_xml(CPD.format(root="/r").replace(
            "</pmd-cpd>", '<error filename="/r/c.dart" msg="Lexical error"/></pmd-cpd>'))
        self.assertEqual(len(results[0]["locations"]), 2)
        self.assertEqual(errors, ["/r/c.dart: Lexical error"])
        dart, _ = qs.conv_dart_machine(DART.format(root="/r") + "garbage line\n")
        self.assertEqual([r["ruleId"] for r in dart], ["unused_local_variable", "invalid_assignment"])

    def test_a_partial_scan_is_not_complete(self):
        out = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, out, True)
        (out / "raw").mkdir()
        (out / "raw/cpd.swift.out").write_text(CPD.format(root="/r").replace(
            "</pmd-cpd>", '<error filename="/r/c.swift" msg="Lexical error"/></pmd-cpd>'))
        (out / "raw/runs.tsv").write_text("cpd\tran\tPMD 7.9.0\t4\tcpd-xml\tswift\t\n")
        self.assertEqual(qs.finish(out, Path("/r")), 0)
        entry = json.loads((out / "summary.json").read_text())["analyzers"][0]
        self.assertTrue(entry["ran"])
        self.assertFalse(entry["complete"])

    def test_fingerprints_survive_line_moves_and_metric_changes(self):
        def fp(text: str) -> str:
            sarif = {"runs": [{"results": qs.conv_lizard(text)[0]}]}
            return qs.normalize("lizard", sarif, Path("/r"))["runs"][0]["results"][0]["partialFingerprints"][qs.FINGERPRINT]
        moved = LIZARD.replace(":3:", ":30:").replace("16 CCN", "18 CCN")
        self.assertEqual(fp(LIZARD), fp(moved))
        self.assertNotEqual(fp(LIZARD), fp(LIZARD.replace("build has", "other has")))
        self.assertNotEqual(fp(LIZARD), fp(LIZARD.replace("a.dart", "b.dart")))

    def test_two_equal_findings_in_one_file_stay_two(self):
        sarif = {"runs": [{"results": qs.conv_lizard(LIZARD + LIZARD.replace(":3:", ":9:"))[0]}]}
        keys = [r["partialFingerprints"][qs.FINGERPRINT] for r in qs.normalize("lizard", sarif, Path("/"))["runs"][0]["results"]]
        self.assertEqual(len(set(keys)), 2)

    def test_a_path_in_another_case_counts_as_tracked_only_when_it_is_the_same_file(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        (root / "app").mkdir()
        (root / "app/main.py").write_text("x\n")
        one_file = (root / "App/main.py").exists()  # a case-insensitive disk (macOS)
        if not one_file:
            (root / "App").mkdir()
            (root / "App/main.py").write_text("x\n")
        sarif = json.loads(sarif_with("App/main.py"))
        found = qs.normalize("ruff", sarif, root, {"app/main.py"})["runs"][0]["results"]
        self.assertEqual([r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] for r in found],
                         ["app/main.py"] if one_file else [])

    def test_paths_become_relative_to_the_project(self):
        self.assertEqual(qs.relative("file:///r/a%20b/c.py", Path("/r")), "a b/c.py")
        self.assertEqual(qs.relative("./src/a.ts", Path("/r")), "src/a.ts")
        self.assertEqual(qs.relative("/elsewhere/x", Path("/r")), "/elsewhere/x")


class CpdDartView(unittest.TestCase):
    """The view CPD reads (cpd_dart_view.py): strings that interpolate become plain ones, nothing moves."""

    CODE = ("// it's a comment: ${x.$1}\n"
            "/* ' /* nested */ ' */\n"
            "final a = 'n ${r.$1} and $r.$2';\n"
            "final b = \"${f({'k': r'/+$'}, (v) { return '}'; })}\";\n"
            "final c = '''\n${r.$1}\n''';\n"
            "final d = 'n ${r.$1} and $r.$2';\n"
            "final e = r'$1' + 'plain' + 'two ${\n  r.$1\n}';\n")

    def test_lines_stay_equal_strings_stay_equal_and_no_interpolation_is_left(self):
        lines = cpd_dart_view.view(self.CODE).split("\n")
        self.assertEqual(len(lines), len(self.CODE.split("\n")))
        self.assertEqual(lines[:2], self.CODE.split("\n")[:2])
        value = {line.split(" = ")[0]: line.split(" = ")[1] for line in lines if " = " in line}
        self.assertEqual(value["final a"], value["final d"])
        self.assertNotEqual(value["final a"], value["final b"])
        self.assertRegex(value["final b"], r"^'[0-9a-f]{16}';$")
        self.assertTrue(value["final e"].startswith("r'$1' + 'plain' + '''"))
        self.assertNotIn("${", "\n".join(lines[2:]))

    @unittest.skipUnless(shutil.which("pmd"), "PMD is not installed")
    def test_pmd_finds_a_copied_block_beside_record_interpolation(self):
        tmp = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, tmp, True)
        block = "".join(f"  final v{i} = pair.$1 + pair.$2 * {i};\n" for i in range(12))
        source = "String f((int, int) pair) {\n" + block + "  return 'sum ${pair.$1} $pair.$2';\n}\n"
        (tmp / "one.dart").write_text(source)
        (tmp / "two.dart").write_text("// a copy\n\n" + source)
        (tmp / "files").write_text("one.dart\ntwo.dart\n")
        script = f'. "{ROOT}/scripts/ci/quality-common.sh"; quality_cpd dart; quality_finish'
        subprocess.run(["git", "init", "-q"], cwd=tmp, check=True)
        subprocess.run(["git", "add", "one.dart", "two.dart"], cwd=tmp, check=True)
        result = subprocess.run(["bash", "-c", script], cwd=tmp, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        entry = json.loads((tmp / ".quality/summary.json").read_text())["analyzers"][0]
        self.assertTrue(entry["complete"], entry["note"])
        found = json.loads((tmp / ".quality/cpd.sarif").read_text())["runs"][0]["results"]
        places = [(l["physicalLocation"]["artifactLocation"]["uri"], l["physicalLocation"]["region"]["startLine"])
                  for l in found[0]["locations"]]
        self.assertEqual(sorted(places), [("one.dart", 1), ("two.dart", 3)])


if __name__ == "__main__":
    unittest.main()
