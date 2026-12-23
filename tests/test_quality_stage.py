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
import quality_sarif as qs  # noqa: E402

SYSTEM_TOOLS = ("bash", "sh", "git", "head", "mkdir", "rm", "cat", "dirname", "find", "grep", "env", "sed", "tr",
                "ls", "chmod", "printf")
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


def stub(path: Path, stdout: str = "", code: int = 0, write_flag: str = "", write: str = "") -> None:
    """A Python stub: prints its version, or stdout, and may write a file named by an argument."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"""#!{sys.executable}
import sys
args = sys.argv[1:]
if args[:1] in (["--version"], ["version"]):
    print("{path.name} 9.9.9"); sys.exit(0)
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
        (self.project / "lib").mkdir(parents=True)
        (self.project / "lib/a.dart").write_text("void main() {}\n")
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
                 "osv-scanner": dict(stdout=sarif_with(f"file://{self.root}/pubspec.lock", "GHSA-1"), code=1),
                 "gitleaks": dict(write_flag="--report-path", write=sarif_with("lib/a.dart", "generic-api-key"))}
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
        self.assert_ran(summary, ["lizard", "cpd", "osv", "gitleaks", "flutter-analyze", "custom-lint"])
        self.assertEqual(self.assert_sarif("lizard", 1)[0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"],
                         "lib/a.dart")
        cpd = self.assert_sarif("cpd", 1)[0]
        self.assertEqual(len(cpd["locations"]), 2)
        self.assertEqual({r["level"] for r in self.assert_sarif("flutter-analyze", 2)}, {"warning", "error"})
        self.assertEqual(self.assert_sarif("custom-lint", 1)[0]["ruleId"], "avoid_print_custom")
        self.assertEqual(self.assert_sarif("osv", 1)[0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"],
                         "pubspec.lock")
        self.assert_sarif("gitleaks", 1)
        self.assertIn("quality: ran lizard, cpd, osv, gitleaks, flutter-analyze, custom-lint", result.stdout)

    def test_xcode_and_swiftpm(self):
        for kind in ("xcode", "swiftpm"):
            with self.subTest(kind=kind):
                self.common_stubs()
                (self.project / ".periphery.yml").write_text("targets: [App]\n")
                stub(self.bin / "swiftlint", stdout=sarif_with(f"{self.root}/App/A.swift", "force_cast"), code=2)
                stub(self.bin / "periphery", stdout=json.dumps([{"check_name": "unused", "description": "Unused x",
                     "severity": "major", "location": {"path": "App/A.swift", "positions": {"begin": {"line": 4}}}}]))
                result, summary = self.run_kind(kind)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assert_ran(summary, ["lizard", "cpd", "osv", "gitleaks", "swiftlint", "periphery"])
                self.assertEqual(self.assert_sarif("swiftlint", 1)[0]["ruleId"], "force_cast")
                self.assertEqual(self.assert_sarif("periphery", 1)[0]["level"], "warning")

    def test_gradle(self):
        self.common_stubs()
        (self.project / "detekt.yml").write_text("style: {}\n")
        stub(self.bin / "detekt-cli", code=2, write_flag="sarif:", write=sarif_with("app/A.kt", "MagicNumber"))
        result, summary = self.run_kind("gradle")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_ran(summary, ["lizard", "cpd", "osv", "gitleaks", "detekt"])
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
        self.assert_ran(summary, ["lizard", "cpd", "osv", "gitleaks", "eslint", "knip", "dependency-cruiser"])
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
        self.assert_ran(summary, ["lizard", "cpd", "osv", "gitleaks", "ruff", "vulture", "import-linter"])
        self.assertEqual(self.assert_sarif("vulture", 1)[0]["ruleId"], "unused-function")
        self.assertEqual(self.assert_sarif("import-linter", 1)[0]["ruleId"], "broken-contract")
        # report.json: one run per analyzer that ran, the documents Agent State records (tests/test_quality_runs.py)
        report = {d["analyzer"]: d["run"] for d in json.loads((self.project / ".quality/report.json").read_text())}
        self.assertEqual(set(report), {"lizard", "cpd", "osv", "gitleaks", "ruff", "vulture", "import-linter"})
        self.assertEqual([(f["rule"], f["file"], f["severity"]) for f in report["ruff"]["findings"]], [("F401", "app/main.py", "medium")])
        self.assertTrue(all(r["scope"] == "repository" and r["observed_at"] <= r["finished_at"] for r in report.values()))

    def test_architecture_tools_run_only_with_their_config(self):
        self.common_stubs()
        stub(self.bin / "ruff", stdout=sarif_with("app/main.py"))
        stub(self.bin / "vulture")
        stub(self.bin / "lint-imports", code=1, stdout=IMPORT_LINTER)
        result, summary = self.run_kind("python")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("import-linter", [a["name"] for a in summary["analyzers"]])

    def test_a_missing_tool_is_skipped_and_never_fails_the_stage(self):
        self.common_stubs(skip=("lizard", "gitleaks"))
        stub(self.bin / "detekt-cli", write_flag="sarif:", write=sarif_with("app/A.kt"))
        result, summary = self.run_kind("gradle")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("quality: lizard skipped (lizard is not installed)", result.stdout)
        by_name = {a["name"]: a for a in summary["analyzers"]}
        self.assertFalse(by_name["lizard"]["ran"])
        self.assertEqual(by_name["lizard"]["note"], "lizard is not installed")
        self.assertIsNone(by_name["gitleaks"]["sarif"])
        self.assertEqual(summary["skipped"], ["lizard", "gitleaks"])
        self.assertFalse((self.project / ".quality/lizard.sarif").exists())

    def test_nothing_installed_still_writes_the_summary(self):
        result, summary = self.run_kind("swiftpm")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(summary["ran"], [])
        self.assertEqual(set(summary["skipped"]), {"lizard", "cpd", "osv", "gitleaks", "swiftlint"})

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
        stub(self.bin / "swiftlint", stdout=sarif_with("App/A.swift"))
        self.run_kind("xcode")
        first = self.assert_sarif("swiftlint", 1)[0]["partialFingerprints"]
        os.remove(self.bin / "swiftlint")
        result, summary = self.run_kind("xcode")
        self.assertEqual(result.returncode, 0)
        self.assertFalse((self.project / ".quality/swiftlint.sarif").exists())
        self.assertTrue(first)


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

    def test_paths_become_relative_to_the_project(self):
        self.assertEqual(qs.relative("file:///r/a%20b/c.py", Path("/r")), "a b/c.py")
        self.assertEqual(qs.relative("./src/a.ts", Path("/r")), "src/a.ts")
        self.assertEqual(qs.relative("/elsewhere/x", Path("/r")), "/elsewhere/x")


if __name__ == "__main__":
    unittest.main()
