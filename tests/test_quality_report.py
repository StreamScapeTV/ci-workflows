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


class Upload(unittest.TestCase):
    RUN = "12345678-1234-4234-8234-123456789abc"

    def report(self):
        directory = tempfile.mkdtemp()
        outcomes = [q.parse_swiftlint_json(SWIFTLINT, "1"), q.parse_cpd_xml(CPD, "7.9.0", Path("/src")),
                    q.parse_detekt_sarif(SARIF, "1")]
        q.main(["run", "--family", "swift", "--source", directory, "--out", directory + "/o", "--project", "iptv-apple",
                "--request-id", self.RUN, "--commit", "b" * 40, "--branch", "develop"],
               environ={}, analyzer=lambda f, s, o: outcomes)
        return Path(directory) / "o/report.json"

    def opener(self, answers, seen):
        class Response:
            def __init__(self, value): self.value = value
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return json.dumps(self.value).encode()
        def call(request, timeout=0):
            seen.append(request)
            value = answers.pop(0)
            if isinstance(value, Exception):
                raise value
            return Response(value)
        return call

    ENV = {"AGENT_STATE_SUPABASE_URL": "https://as.invalid", "AGENT_STATE_SUPABASE_SECRET_KEY": "k"}

    def test_payload_matches_the_agent_state_contract(self):
        import hashlib
        path = self.report()
        payload = q.to_agent_state(json.loads(path.read_text()), "a" * 64)
        self.assertEqual(sorted(payload), ["artifact", "branch", "head_sha", "project_key", "run_id", "schema_version", "tools"])
        finding = payload["tools"][0]["findings"][0]
        self.assertEqual(hashlib.sha256(finding["identity"].encode()).hexdigest(), finding["fingerprint"])
        self.assertEqual(sorted(finding), sorted(["rule", "origin", "fingerprint", "identity", "category", "severity", "title",
                         "summary", "module", "affected_modules", "locations", "evidence", "measured_values"]))
        self.assertTrue(all(t["outcome"] == "passed" and t["complete"] for t in payload["tools"]))

    def test_upload_posts_to_the_rpc_with_existing_access(self):
        seen = []
        code = q.upload_report(self.report(), self.ENV, opener=self.opener([{"ok": True, "code": "imported"}], seen))
        self.assertEqual(code, "imported")
        self.assertTrue(seen[0].full_url.endswith("/rest/v1/rpc/upload_quality_report"))
        body = json.loads(seen[0].data)
        self.assertEqual(body["p_ci_request_id"], self.RUN)
        self.assertEqual(body["p_report"]["run_id"], self.RUN)

    def test_waits_for_a_terminal_request_then_succeeds(self):
        seen, sleeps = [], []
        answers = [{"ok": False, "code": "ci_mismatch"}, {"ok": True, "code": "imported"}]
        q.upload_report(self.report(), self.ENV, opener=self.opener(answers, seen), sleep=sleeps.append)
        self.assertEqual((len(seen), len(sleeps)), (2, 1))

    def test_a_refused_upload_fails(self):
        for answer in ({"ok": False, "code": "invalid_report"}, urllib_error()):
            with self.assertRaises(q.UploadError):
                q.upload_report(self.report(), self.ENV, opener=self.opener([answer], []))
        path = self.report()
        self.assertEqual(q.main(["upload", "--report", str(path)], environ={}), 1)

    def test_run_returns_0_with_findings_and_upload_returns_1_without_access_or_when_refused(self):
        directory = tempfile.mkdtemp()
        outcomes = [q.parse_swiftlint_json(SWIFTLINT, "1")]
        code = q.main(["run", "--family", "swift", "--source", directory, "--out", directory + "/o", "--project", "iptv-apple",
                       "--request-id", self.RUN, "--commit", "b" * 40, "--branch", "develop"],
                      environ={}, analyzer=lambda f, s, o: outcomes)
        path = Path(directory) / "o/report.json"
        self.assertEqual((code, json.loads(path.read_text())["counts"]["total"] > 0), (0, True))
        self.assertEqual(q.main(["upload", "--report", str(path)], environ={}), 1)
        refused = self.opener([{"ok": False, "code": "invalid_report"}], [])
        with mock.patch.object(q.urllib.request, "urlopen", refused):
            self.assertEqual(q.main(["upload", "--report", str(path)], environ=self.ENV), 1)


def urllib_error():
    import urllib.error
    return urllib.error.HTTPError("u", 401, "no", {}, None)


if __name__ == "__main__":
    unittest.main()
