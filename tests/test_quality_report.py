from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci"))
import quality_report as q  # noqa: E402

CPD = """<?xml version="1.0"?><pmd-cpd>
<duplication lines="12" tokens="140">
<file line="10" endline="21" path="/src/A.swift"/><file line="40" endline="51" path="/src/B.swift"/>
<file line="7" endline="18" path="/src/C.swift"/><codefragment>func  x() {}</codefragment></duplication>
</pmd-cpd>"""
CPD_PARTIAL = CPD.replace("</pmd-cpd>", '<error filename="/src/D.swift" msg="Lexical error"/></pmd-cpd>')
SWIFTLINT = json.dumps([
    {"file": "/src/A.swift", "line": 3, "rule_id": "line_length", "severity": "Warning", "reason": "Line too long (130)"},
    {"file": "/src/A.swift", "line": 9, "rule_id": "line_length", "severity": "Warning", "reason": "Line too long (131)"},
    {"file": "/src/B.swift", "line": 1, "rule_id": "force_cast", "severity": "Error", "reason": "Force casts"}])
SARIF = json.dumps({"runs": [{"results": [
    {"ruleId": "MagicNumber", "level": "warning", "message": {"text": "magic 5"}, "locations": [
        {"physicalLocation": {"artifactLocation": {"uri": "src/A.kt"}, "region": {"startLine": 4}}}]}]}]})
PERIPHERY = json.dumps([{"location": "/src/A.swift:5:3", "name": "unusedThing", "kind": "var", "hints": ["unused"]}])


class Normalize(unittest.TestCase):
    def test_the_pmd_version_is_its_own_line_not_the_banner(self):
        banner = "  ___  __  __  ___\n |_ _||  \\/  ||   \\\nPMD 7.9.0 (abc123, 2024-12-27T09:12:01Z)\nJava version: 21.0.5, vendor: Eclipse\n"
        with mock.patch.object(q, "_run", return_value=(True, banner, "")):
            self.assertEqual(q._version(["pmd", "--version"], Path("."), marker="PMD"), "PMD 7.9.0 (abc123, 2024-12-27T09:12:01Z)")
            self.assertEqual(q._version(["tool", "--version"], Path(".")), "Java version: 21.0.5, vendor: Eclipse")
        with mock.patch.object(q, "_run", return_value=(True, "no such line\n", "")):
            self.assertEqual(q._version(["pmd", "--version"], Path("."), marker="PMD"), "unknown")
        with mock.patch.object(q, "_run", return_value=(False, "", "boom")):
            self.assertEqual(q._version(["pmd", "--version"], Path(".")), "unknown")

    def test_clone_group_with_several_locations(self):
        out = q.parse_cpd_xml(CPD, "7.9.0", Path("/src"))
        self.assertEqual(out["tool"]["status"], "complete")
        (finding,) = out["findings"]
        self.assertEqual([x["path"] for x in finding["locations"]], ["A.swift", "B.swift", "C.swift"])
        self.assertEqual(finding["locations"][0]["endLine"], 21)
        again = q.parse_cpd_xml(CPD, "7.9.0", Path("/src"))
        self.assertEqual(finding["fingerprint"], again["findings"][0]["fingerprint"])

    def test_partial_scan(self):
        out = q.parse_cpd_xml(CPD_PARTIAL, "7.9.0")
        self.assertEqual(out["tool"]["status"], "partial")
        self.assertEqual(len(out["findings"]), 1)

    def test_empty_scan(self):
        out = q.parse_cpd_xml("<pmd-cpd/>", "7.9.0")
        self.assertEqual((out["tool"]["status"], out["tool"]["findingCount"]), ("complete", 0))
        self.assertEqual(q.parse_swiftlint_json("[]", "1")["findings"], [])

    def test_tool_error(self):
        self.assertEqual(q.parse_cpd_xml("not xml", "1")["tool"]["status"], "error")
        self.assertEqual(q.parse_swiftlint_json("oops", "1")["tool"]["status"], "error")
        self.assertEqual(q.parse_detekt_sarif("{}", "1")["tool"]["status"], "error")
        self.assertEqual(q.parse_periphery_json("{}", "1")["tool"]["status"], "error")

    def test_rule_findings_and_distinct_fingerprints(self):
        out = q.parse_swiftlint_json(SWIFTLINT, "0.58.2", Path("/src"))
        fps = {f["fingerprint"] for f in out["findings"]}
        self.assertEqual(len(fps), 3)  # the two line_length findings of one file stay two
        self.assertEqual([f["severity"] for f in out["findings"]], ["warning", "warning", "error"])
        self.assertEqual(out["findings"][0]["path"], "A.swift")

    def test_detekt_and_periphery(self):
        d = q.parse_detekt_sarif(SARIF, "1.23.8")
        self.assertEqual((d["findings"][0]["rule"], d["findings"][0]["line"]), ("MagicNumber", 4))
        unsuccessful = json.dumps({"runs": [{"invocations": [{"executionSuccessful": False}], "results": []}]})
        self.assertEqual(q.parse_detekt_sarif(unsuccessful, "1")["tool"]["status"], "partial")
        p = q.parse_periphery_json(PERIPHERY, "3", Path("/src"))
        self.assertEqual((p["findings"][0]["path"], p["findings"][0]["line"]), ("A.swift", 5))

    def test_report_shape(self):
        outcomes = [q.parse_swiftlint_json(SWIFTLINT, "1"), q.parse_cpd_xml(CPD_PARTIAL, "7")]
        report = q.build_report(family="swift", project="iptv-apple", repository="r", branch="develop",
                                commit="a" * 40, request_id="req1", scope={"paths": ["."]}, config_hash="h", outcomes=outcomes)
        self.assertEqual(report["schemaVersion"], 1)
        self.assertFalse(report["complete"])
        self.assertEqual(report["counts"]["total"], 4)
        self.assertEqual(report["counts"]["byTool"], {"swiftlint": 3, "cpd": 1})
        for key in ("tools", "configHash", "scope", "branch", "commit", "requestId", "findings"):
            self.assertIn(key, report)


class Run(unittest.TestCase):
    def go(self, outcomes):
        directory = tempfile.mkdtemp()
        code = q.main(["run", "--family", "swift", "--source", directory, "--out", directory + "/o", "--project", "iptv-apple",
                       "--request-id", "r1", "--commit", "b" * 40, "--branch", "develop"],
                      environ={}, analyzer=lambda f, s, o: outcomes)
        return code, Path(directory) / "o/report.json"

    def test_findings_do_not_fail_and_the_report_is_a_file(self):
        code, report = self.go([q.parse_swiftlint_json(SWIFTLINT, "1")])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(report.read_text())["counts"]["total"], 3)

    def test_tool_error_fails_and_the_report_is_still_written(self):
        code, report = self.go([q.parse_cpd_xml("bad", "1")])
        self.assertEqual(code, 1)
        self.assertTrue(report.exists())

    def test_no_quality_secret(self):
        root = Path(q.__file__).resolve().parents[2]
        for path in (Path(q.__file__), root / ".github/workflows/repository.yml", root / "docs/repository-ci.md",
                     root / "docs/ci-conventions/quality.md"):
            self.assertNotIn("QUALITY_UPLOAD", path.read_text(), str(path))


class ReportOnly(unittest.TestCase):
    """ASS#829: the older entry writes the report and sends nothing; Agent State records quality runs from the convention
    quality stage (quality_runs.py send, ci-workflows #1334), and the old agent_api schema is dropped."""
    RUN = "12345678-1234-4234-8234-123456789abc"

    def test_run_returns_0_with_findings(self):
        directory = tempfile.mkdtemp()
        outcomes = [q.parse_swiftlint_json(SWIFTLINT, "1")]
        code = q.main(["run", "--family", "swift", "--source", directory, "--out", directory + "/o", "--project", "iptv-apple",
                       "--request-id", self.RUN, "--commit", "b" * 40, "--branch", "develop"],
                      environ={}, analyzer=lambda f, s, o: outcomes)
        path = Path(directory) / "o/report.json"
        self.assertEqual((code, json.loads(path.read_text())["counts"]["total"] > 0), (0, True))

    def test_there_is_no_upload(self):
        with mock.patch("sys.stderr"), self.assertRaises(SystemExit):
            q.main(["upload", "--report", "report.json"], environ={})
        text = Path(q.__file__).read_text()
        for old in ("agent_api", "upload_quality_report", "AGENT_STATE_SUPABASE_", "agent_state_rpc"):
            self.assertNotIn(old, text)


if __name__ == "__main__":
    unittest.main()
