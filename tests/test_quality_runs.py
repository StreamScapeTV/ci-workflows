"""report.json (scripts/ci/quality_runs.py): the p_run documents of Agent State's report_quality_run, and their sending."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
import urllib.error

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci"))
import quality_runs as q  # noqa: E402

JOB = "11111111-2222-4333-8444-555555555555"
HEAD = "a" * 40


def sarif(root: Path) -> dict:
    return {"version": "2.1.0", "runs": [{
        "tool": {"driver": {"name": "lizard", "version": "1.17.10", "rules": [
            {"id": "ccn", "defaultConfiguration": {"level": "error"}},
            {"id": "dup", "messageStrings": {"m": {"text": "duplicated {0} lines"}}}]}},
        "originalUriBaseIds": {"SRC": {"uri": root.as_uri() + "/"}},
        "results": [
            {"ruleIndex": 1, "level": "note", "message": {"id": "m", "arguments": ["40"]},
             "locations": [{"physicalLocation": {"artifactLocation": {"uri": "lib/c.dart", "uriBaseId": "SRC"},
                                                 "region": {"startLine": 9}}}]},
            {"ruleId": "ccn", "message": {"text": "parse  has\nCCN 31"},
             "locations": [{"physicalLocation": {"artifactLocation": {"uri": (root / "lib/b.dart").as_uri()},
                                                 "region": {"startLine": 3}}}]},
            {"ruleId": "osv", "properties": {"security-severity": "9.8"}, "message": {"text": "vulnerable package"},
             "locations": [{"physicalLocation": {"artifactLocation": {"uri": "/elsewhere/x.lock"}}}]},
            {"ruleId": "up", "message": {"text": "outside"},
             "locations": [{"physicalLocation": {"artifactLocation": {"uri": "../other/y.py"}, "region": {"startLine": 0}}}]},
            {"ruleId": "ccn", "kind": "pass", "message": {"text": "fine"}}]}]}


class Findings(unittest.TestCase):
    def test_rule_path_line_severity_message_worst_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            read = q.read_sarif("lizard", sarif(root), root)
        self.assertEqual((read["tool"], read["version"]), ("lizard", "1.17.10"))
        self.assertEqual(read["findings"], [
            {"rule": "osv", "severity": "critical", "message": "vulnerable package"},
            {"rule": "ccn", "file": "lib/b.dart", "line": 3, "severity": "high", "message": "parse has CCN 31"},
            {"rule": "up", "severity": "medium", "message": "outside"},
            {"rule": "dup", "file": "lib/c.dart", "line": 9, "severity": "low", "message": "duplicated 40 lines"}])
        with self.assertRaisesRegex(ValueError, "no runs"):
            q.read_sarif("x", {"version": "2.1.0"}, Path("."))

    def test_severity_scores_levels_and_ruff_style_rules(self):
        self.assertEqual([q.severity_of("x", {"properties": {"security-severity": s}}, None) for s in ("9", "7", "4", "0.1")],
                         ["critical", "high", "medium", "low"])
        self.assertEqual([q.severity_of("x", {"level": lv}, None) for lv in ("error", "warning", "note", "none", None)],
                         ["high", "medium", "low", "info", "medium"])
        self.assertEqual(q.severity_of("x", {}, {"properties": {"security-severity": "7.5"}}), "high")
        ruff = [q.severity_of("ruff", {"ruleId": r, "level": "error"}, None) for r in ("E501", "UP037", "F401", "F821", "E999", "PLE0101")]
        self.assertEqual(ruff, ["medium", "medium", "medium", "high", "high", "high"])
        self.assertEqual(q.severity_of("eslint", {"ruleId": "E501", "level": "error"}, None), "high")

    def test_message_sizes(self):
        long = q.message_of({"message": {"text": "é" * 2000}}, None)
        self.assertLessEqual(len(long.encode()), q.MESSAGE_BYTES)
        self.assertEqual(q.message_of({"message": {"text": "  "}}, None), "finding")
        self.assertEqual(q.message_of({"ruleId": "r"}, {"shortDescription": {"text": "described"}}), "described")
        rule = q.finding_of("x", {"ruleId": "r" * 400, "message": {"text": "m"}}, {}, Path("."))["rule"]
        self.assertEqual(len(rule), q.RULE_BYTES)

    def test_messages_are_redacted_as_the_client_redacts_them(self):
        cases = {
            "parse has CCN 31 token=abc123": "parse has CCN 31 token=[redacted]",
            "Authorization: Bearer abcdefghij": "Authorization: [redacted]",
            "clone https://user:pw@host/x": "clone https://[redacted]@host/x",
            "uses ghp_ABCDEFGHIJKLMNOP here": "uses [redacted] here",
            "see Bearer\nabcdefgh123 rest": "see Bearer [redacted] rest",
            "--password hunter2 ok": "--password [redacted] ok",
            "https://x.io/p?token=zz&b=1": "https://x.io/p?token=[redacted]",
            "a" * 59 + "1": "[redacted]",
            "\x1b[31mred\x1b[0m": "red",
            "a duplicated block of 40 lines": "a duplicated block of 40 lines",
        }
        for raw, want in cases.items():
            self.assertEqual(q.message_of({"message": {"text": raw}}, None), want, raw)
        key = "key\n-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----\nafter"
        self.assertEqual(q.message_of({"message": {"text": key}}, None), "key [redacted private key] after")
        named = {"messageStrings": {"m": {"text": "secret: {0}"}}}
        self.assertEqual(q.message_of({"message": {"id": "m", "arguments": ["hunter2"]}}, named), "secret=[redacted]")
        self.assertTrue(q.redact_text("x " * 5000).endswith(" [cut]"))


class Documents(unittest.TestCase):
    facts = {"job": JOB, "branch": "main", "head": HEAD, "observed_at": "2026-12-22T01:00:00.000Z",
             "finished_at": "2026-12-22T01:05:00.000Z", "ok": True}
    entry = {"name": "lizard", "ran": True, "version": "1.17", "complete": True}
    read = {"tool": "lizard", "version": "1", "findings": [{"rule": "r", "line": 2, "severity": "low", "message": "m"}]}

    def test_the_document_of_one_analyzer(self):
        doc = q.run_document(self.entry, self.read, self.facts)
        self.assertEqual(doc, {"id": q.run_id(JOB, "lizard"), "analyzer": "lizard", "scope": "repository", "branch": "main",
                               "head": HEAD, "job": JOB, "outcome": "passed", "complete": True,
                               "observed_at": self.facts["observed_at"], "finished_at": self.facts["finished_at"],
                               "metrics": {"tool": "lizard", "version": "1.17", "findings": 1,
                                           "severity": {"critical": 0, "high": 0, "medium": 0, "low": 1, "info": 0}},
                               "findings": self.read["findings"]})
        # The same id as agent-client's runId (lib/jobs/quality.mjs) for the same job and analyzer.
        self.assertEqual(q.run_id("j1", "ruff"), "81140de0-57b2-83e9-8afa-24420ec80b00")

    def test_incomplete_runs(self):
        self.assertEqual(q.run_document({**self.entry, "complete": False}, self.read, self.facts)["outcome"], "failed")
        self.assertFalse(q.run_document(self.entry, self.read, {**self.facts, "ok": False})["complete"])
        unread = q.run_document(self.entry, None, self.facts)
        self.assertEqual((unread["complete"], unread["metrics"]["unread"], unread["findings"]), (False, True, []))
        many = {**self.read, "findings": [{"rule": "r", "severity": "low", "message": f"m{i}"} for i in range(5001)]}
        cut = q.run_document(self.entry, many, self.facts)
        self.assertEqual((len(cut["findings"]), cut["complete"], cut["metrics"]["findings"]), (5000, False, 5001))
        self.assertIsNone(q.run_document(self.entry, self.read, {**self.facts, "job": "manual-1"})["job"])

    def test_write_report_from_the_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / "lizard.sarif").write_text(json.dumps(sarif(out)))
            env = {"CI_QUALITY_JOB": JOB, "CI_QUALITY_BRANCH": "main", "CI_QUALITY_HEAD": HEAD,
                   "CI_QUALITY_STARTED_AT": "2026-12-22T01:00:00.000Z"}
            with mock.patch.dict(os.environ, env):
                q.write_report(out, out, [{"name": "lizard", "ran": True, "complete": True, "sarif": "lizard.sarif"},
                                          {"name": "cpd", "ran": True, "complete": False, "sarif": None},
                                          {"name": "osv", "ran": False}], ok=True)
            report = json.loads((out / "report.json").read_text())
        self.assertEqual([(d["analyzer"], d["run"]["complete"], d["run"]["metrics"]["findings"]) for d in report],
                         [("lizard", True, 4), ("cpd", False, 0)])
        self.assertEqual({d["run"]["branch"] for d in report} | {d["run"]["head"] for d in report}, {"main", HEAD})
        self.assertEqual([d["run"]["stage"] for d in report], [["lizard", "cpd", "osv"]] * 2)


class Opener:
    def __init__(self, replies):
        self.replies, self.requests = list(replies), []

    def __call__(self, request, timeout):
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, int):
            raise urllib.error.HTTPError(request.full_url, reply, "no", {}, io.BytesIO(b'{"message":"invalid_value"}'))
        return mock.MagicMock(__enter__=lambda s: mock.Mock(read=lambda: json.dumps(reply).encode()), __exit__=lambda *a: None)


class Send(unittest.TestCase):
    def report(self, tmp: str) -> Path:
        path = Path(tmp) / "report.json"
        run = q.run_document(Documents.entry, Documents.read, {**Documents.facts, "branch": None})
        path.write_text(json.dumps([{"analyzer": "lizard", "run": run}]))
        return path

    def test_each_run_with_the_job_facts_and_the_key_headers(self):
        job = {"project": "p", "branch": "feature", "head_sha": "b" * 40}
        opener = Opener([job, {"run": "x", "repeat": False}])
        with tempfile.TemporaryDirectory() as tmp, mock.patch("sys.stdout", io.StringIO()) as out:
            self.assertEqual(q.send(self.report(tmp), JOB, False, "https://state.example/rest/v1", "k3y", opener), 0)
        first, second = opener.requests
        self.assertEqual(first.full_url, "https://state.example/rest/v1/rpc/get_job")
        self.assertEqual(json.loads(first.data), {"p_job_id": JOB, "p_actor": "owner"})
        self.assertEqual(second.full_url, "https://state.example/rest/v1/rpc/report_quality_run")
        self.assertEqual({k.lower(): v for k, v in second.header_items()},
                         {"content-type": "application/json", "content-profile": "agent_state_api", "apikey": "k3y",
                          "authorization": "Bearer k3y"})
        body = json.loads(second.data)
        self.assertEqual(body["p_project"], "p")
        self.assertEqual({k: body["p_run"][k] for k in ("id", "job", "branch", "head", "complete", "outcome")},
                         {"id": q.run_id(JOB, "lizard"), "job": JOB, "branch": "feature", "head": "b" * 40,
                          "complete": False, "outcome": "failed"})
        self.assertNotIn("k3y", out.getvalue())
        self.assertNotIn("state.example", out.getvalue())

    def test_an_http_error_fails_and_a_request_that_is_no_job_sends_nothing(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch("sys.stdout", io.StringIO()), \
                mock.patch("sys.stderr", io.StringIO()) as err:
            report = self.report(tmp)
            self.assertEqual(q.send(report, JOB, True, "https://s/rest/v1", "k", Opener([{"project": "p", "branch": "m"}, 400])), 1)
            self.assertIn("report_quality_run: HTTP 400", err.getvalue())
            opener = Opener([])
            self.assertEqual(q.send(report, "manual", True, "https://s/rest/v1", "k", opener), 0)
            self.assertEqual(opener.requests, [])
            self.assertEqual(q.send(report, JOB, True, "", "", opener), 1)


if __name__ == "__main__":
    unittest.main()
