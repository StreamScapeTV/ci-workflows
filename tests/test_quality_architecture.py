from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci"))
import quality_architecture as qa  # noqa: E402
import quality_report as q  # noqa: E402

TABLE = {"allowed": {"A": [], "B": ["A"], "C": ["A"], "SSTestSupport": []}, "test_support_targets": ["SSTestSupport"], "ui_packages": []}


def package(targets: dict[str, list[str]]) -> str:
    body = ",\n".join(
        f'        .target(\n            name: "{name}",\n            dependencies: [{", ".join(chr(34) + d + chr(34) for d in deps)}]\n        )'
        for name, deps in targets.items())
    return f'// swift-tools-version: 6.0\nimport PackageDescription\nlet package = Package(\n    name: "P",\n    targets: [\n{body}\n    ]\n)\n'


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def swift_repo(root: Path, targets: dict[str, list[str]], imports: dict[str, list[str]] | None = None, baseline: str = "") -> None:
    write(root, "scripts/spm/allowed-dependencies.json", json.dumps(TABLE))
    write(root, "scripts/spm/test-support-import-baseline.txt", baseline)
    write(root, "Packages/P/Package.swift", package(targets))
    for name in targets:
        for index, module in enumerate((imports or {}).get(name, ["Foundation"])):
            write(root, f"Packages/P/Sources/{name}/F{index}.swift", f"import {module}\n")


class SwiftAdapter(unittest.TestCase):
    def section(self, targets, imports=None, baseline="", graph=None):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            swift_repo(root, targets, imports, baseline)
            graph_path = None
            if graph is not None:
                graph_path = str(root / "graph.json")
                Path(graph_path).write_text(json.dumps(graph), encoding="utf-8")
            return qa.architecture_section("swift", root, "abc123", graph_path)

    def test_allowed_edge_has_evidence_and_no_finding(self):
        section = self.section({"A": [], "B": ["A"]}, {"B": ["A"]})
        self.assertEqual(section["findings"], [])
        edge = section["edges"][0]
        self.assertEqual((edge["from"], edge["to"], edge["kind"], edge["status"]), ("swift:B", "swift:A", "declared", "ok"))
        self.assertTrue(edge["verified"])
        self.assertEqual(edge["evidence"], {"path": "Packages/P/Package.swift", "line": edge["evidence"]["line"]})
        self.assertEqual(section["commit"], "abc123")

    def test_forbidden_edge_is_a_finding_with_rule_reference(self):
        section = self.section({"A": [], "B": ["A"], "C": ["B"]})
        finding = section["findings"][0]
        self.assertEqual((finding["rule"], finding["kind"], finding["from"], finding["to"]), ("allowed-dependencies", "forbidden-edge", "swift:C", "swift:B"))
        self.assertEqual(finding["ruleRef"], "scripts/spm/allowed-dependencies.json")
        self.assertGreater(finding["evidence"]["line"], 0)

    def test_declared_and_imported_forbidden_edge_is_one_finding(self):
        section = self.section({"A": [], "B": ["A"], "C": ["B"]}, {"C": ["B"]})
        self.assertEqual([(f["from"], f["to"]) for f in section["findings"]], [("swift:C", "swift:B")])
        pair = [e for e in section["edges"] if (e["from"], e["to"]) == ("swift:C", "swift:B")]
        self.assertEqual(len(pair), 1)
        self.assertEqual(pair[0]["status"], "violation")
        self.assertIn("observedEvidence", pair[0])

    def test_observed_import_without_declaration_is_a_forbidden_edge(self):
        section = self.section({"A": [], "C": ["A"], "B": ["A"]}, {"C": ["B"]})
        self.assertEqual([(f["from"], f["to"]) for f in section["findings"]], [("swift:C", "swift:B")])
        self.assertEqual(section["findings"][0]["evidence"]["path"], "Packages/P/Sources/C/F0.swift")

    def test_exception_keeps_the_edge_without_a_finding(self):
        imports = {"B": ["SSTestSupport"]}
        targets = {"A": [], "B": ["A"], "SSTestSupport": []}
        section = self.section(targets, imports, baseline="Packages/P/Sources/B/F0.swift\n")
        self.assertEqual(section["findings"], [])
        self.assertEqual(section["counts"]["exceptions"], 1)
        self.assertEqual([e["status"] for e in section["edges"] if e["kind"] == "observed"], ["exception"])
        unlisted = self.section(targets, imports)
        self.assertEqual([f["rule"] for f in unlisted["findings"]], ["no-test-support-in-production"])

    def test_cycle_is_a_finding(self):
        table = dict(TABLE, allowed={"A": ["B"], "B": ["A"]})
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            swift_repo(root, {"A": ["B"], "B": ["A"]})
            write(root, "scripts/spm/allowed-dependencies.json", json.dumps(table))
            section = qa.architecture_section("swift", root, "c")
        cycle = [f for f in section["findings"] if f["kind"] == "forbidden-cycle"]
        self.assertEqual(len(cycle), 1)
        self.assertIn("swift:A -> swift:B -> swift:A", cycle[0]["message"])

    def test_missing_unreadable_and_stale_graph_are_labelled_and_findings_do_not_change(self):
        targets = {"A": [], "C": ["B"], "B": ["A"]}
        missing = self.section(targets)
        stale = self.section(targets, graph={"revision": "g1", "commit": "old", "modules": {"swift:A": {"paths": ["x"], "specs": ["01"]}}})
        current = self.section(targets, graph={"revision": "g2", "commit": "abc123", "modules": {}})
        self.assertEqual(missing["graph"]["status"], "missing")
        self.assertEqual((stale["graph"]["status"], stale["graph"]["revision"]), ("stale", "g1"))
        self.assertEqual(current["graph"]["status"], "current")
        self.assertEqual(missing["findings"], stale["findings"])
        self.assertEqual(stale["modules"][0]["graphify"], {"paths": ["x"], "specs": ["01"]})
        with tempfile.TemporaryDirectory() as d:
            bad = Path(d) / "g.json"
            bad.write_text("{not json", encoding="utf-8")
            self.assertEqual(qa.load_graph(str(bad), "c")[0]["status"], "missing")

    def test_inferred_edge_is_never_a_violation(self):
        graph = {"revision": "g", "commit": "abc123", "modules": {}, "inferredEdges": [{"from": "swift:A", "to": "swift:B", "path": "Packages/P/x.swift", "line": 3}]}
        section = self.section({"A": [], "B": ["A"]}, graph=graph)  # A -> B would be forbidden (and a cycle) if declared
        self.assertEqual(section["findings"], [])
        inferred = [e for e in section["edges"] if e["kind"] == "inferred"]
        self.assertEqual([(e["from"], e["to"], e["status"]) for e in inferred], [("swift:A", "swift:B", "candidate")])

    def test_hotspot_is_a_candidate_not_a_finding(self):
        section = self.section({"A": [], "B": ["A"], "C": ["A"]})
        self.assertEqual(section["findings"], [])
        self.assertEqual([(c["module"], c["status"]) for c in section["candidates"]], [("swift:A", "candidate")])


class KotlinAdapter(unittest.TestCase):
    def build(self, deps: dict[str, list[tuple[str, str]]]):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write(root, "settings.gradle.kts", "".join(f'include(":{m}")\n' for m in deps))
            write(root, "scripts/guards/check_no_test_support_in_production.py",
                  'TEST_SUPPORT = ("test-support",)\nLINKABLE_MODULES = ()\nPRODUCTION_CONFIGS = ("implementation", "api")\n')
            for module, items in deps.items():
                write(root, f"{module}/build.gradle.kts", "dependencies {\n" + "".join(f'    {c}(project(":{t}"))\n' for c, t in items) + "}\n")
            return qa.architecture_section("kotlin", root, "k1")

    def test_edges_and_stable_ids(self):
        section = self.build({"a": [], "b": [("implementation", "a")]})
        self.assertEqual([m["id"] for m in section["modules"]], ["gradle:a", "gradle:b"])
        edge = section["edges"][0]
        self.assertEqual((edge["from"], edge["to"], edge["configuration"], edge["evidence"]), ("gradle:b", "gradle:a", "implementation", {"path": "b/build.gradle.kts", "line": 2}))
        self.assertEqual(section["findings"], [])

    def test_production_link_to_test_support_is_forbidden_but_test_configuration_is_fine(self):
        bad = self.build({"test-support": [], "b": [("api", "test-support")]})
        self.assertEqual([f["rule"] for f in bad["findings"]], ["no-test-support-in-production"])
        ok = self.build({"test-support": [], "b": [("testImplementation", "test-support")]})
        self.assertEqual(ok["findings"], [])

    def test_production_cycle_is_a_finding_but_a_test_back_edge_is_not(self):
        cyc = self.build({"a": [("implementation", "b")], "b": [("api", "a")]})
        self.assertEqual([f["kind"] for f in cyc["findings"]], ["forbidden-cycle"])
        back = self.build({"a": [("testImplementation", "b")], "b": [("implementation", "a")]})
        self.assertEqual(back["findings"], [])


class ReportCarriesTheSection(unittest.TestCase):
    def test_commit_modules_edges_and_rules_travel_in_the_report(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "src"
            swift_repo(root, {"A": [], "B": ["A"]})
            out = Path(d) / "out"
            code = q.main(["run", "--family", "swift", "--source", str(root), "--out", str(out), "--commit", "deadbeef"], analyzer=lambda f, s, o: [])
            report = json.loads((out / "report.json").read_text())
        self.assertEqual(code, 0)
        arch = report["architecture"]
        self.assertEqual((arch["schemaVersion"], arch["commit"]), (1, "deadbeef"))
        self.assertEqual([m["id"] for m in arch["modules"]], ["swift:A", "swift:B"])
        self.assertTrue(arch["rules"])
        self.assertIn("architecture", [t["name"] for t in report["tools"]])
        self.assertEqual(report["findings"], [])


if __name__ == "__main__":
    unittest.main()
