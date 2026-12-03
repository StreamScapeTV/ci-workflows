from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
import urllib.error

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
    def go(self, outcomes, env=None, uploader=None):
        directory = tempfile.mkdtemp()
        calls = []
        up = uploader or (lambda report, url, token, project: calls.append((url, token, project, report)))
        code = q.main(["run", "--family", "swift", "--source", directory, "--out", directory + "/o", "--project", "iptv-apple",
                       "--request-id", "r1", "--commit", "b" * 40, "--branch", "develop"],
                      environ=env or {}, analyzer=lambda f, s, o: outcomes, uploader=up)
        return code, calls, Path(directory) / "o/report.json"

    def test_findings_do_not_fail_and_local_run_does_not_upload(self):
        code, calls, report = self.go([q.parse_swiftlint_json(SWIFTLINT, "1")])
        self.assertEqual((code, calls), (0, []))
        self.assertEqual(json.loads(report.read_text())["counts"]["total"], 3)

    def test_upload_sends_report_with_project(self):
        code, calls, _ = self.go([q.parse_swiftlint_json("[]", "1")], {"QUALITY_UPLOAD_URL": "https://x/u", "QUALITY_UPLOAD_TOKEN": "t"})
        self.assertEqual(code, 0)
        self.assertEqual(calls[0][:3], ("https://x/u", "t", "iptv-apple"))

    def test_tool_error_fails_but_report_is_still_uploaded(self):
        code, calls, _ = self.go([q.parse_cpd_xml("bad", "1")], {"QUALITY_UPLOAD_URL": "https://x/u"})
        self.assertEqual(code, 1)
        self.assertEqual(len(calls), 1)

    def test_upload_failure_fails(self):
        def boom(*a):
            raise q.QualityError("quality report upload failed (HTTP 500)")
        code, _, _ = self.go([], {"QUALITY_UPLOAD_URL": "https://x/u"}, boom)
        self.assertEqual(code, 1)

    def test_upload_rejection_is_not_retried(self):
        n = []
        def opener(request, timeout):
            n.append(1)
            raise urllib.error.HTTPError("u", 400, "bad", {}, None)
        with self.assertRaises(q.QualityError):
            q.upload_report({}, "https://x/u", "t", "p", opener=opener)
        self.assertEqual(len(n), 1)


if __name__ == "__main__":
    unittest.main()
