"""The list of the code behind each screen (Agent State NS-59.1): scripts/ci/screen_code.py and, for Flutter, how
routes and declarations are joined (flutter/screen_code/routes.py). What is read of an app: test_flutter_screen_code.py."""
from __future__ import annotations

import importlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts/ci"), str(ROOT / "scripts/ci/flutter/screen_code")]
import routes  # noqa: E402
import screen_code  # noqa: E402


def document(commit: str, used: dict, lines: dict) -> dict:
    return {"version": 1, "commit": commit, "routes": used, "lines": lines}


class RouteTests(unittest.TestCase):
    def test_a_path_without_a_slash_is_the_end_of_a_route_and_the_closest_wins(self):
        declared = [{"path": "shed/:name", "uses": ["a"]}, {"path": "shed/new", "uses": ["b"]},
                    {"path": ":x/:name", "uses": ["c"]}, {"path": "/shed/:name", "uses": ["d"]}]
        self.assertEqual(routes.builders_of(declared, "/g/[bed]/shed/[name]"), {"a"})
        self.assertEqual(routes.builders_of(declared, "/g/[bed]/shed/new"), {"b"})
        self.assertEqual(routes.builders_of(declared, "/shed/[name]"), {"a", "d"})
        self.assertEqual(routes.builders_of(declared, "/other"), set())

    def test_a_route_that_meets_data_needs_an_entry_which_may_name_nothing(self):
        code = {"routes": [{"path": "/a", "uses": ["f#Page"]}],
                "nodes": {"f#Page": {"uses": ["f#all"]}, "f#all": {"uses": ["f#one"]}, "f#one": {"uses": []}}}
        used, problems = routes.uses_of(code, ["/a"], {"data": ["f#all"]})
        self.assertEqual((used["/a"], len(problems)), ({"f#Page", "f#all"}, 1))
        used, problems = routes.uses_of(code, ["/a"], {"data": ["f#all"], "routes": {"/a": []}})
        self.assertEqual((used["/a"], problems), ({"f#Page", "f#all"}, []))
        used, problems = routes.uses_of(code, ["/a"], {"data": ["f#all"], "routes": {"/a": ["f#all"]}})
        self.assertEqual((used["/a"], problems), ({"f#Page", "f#all", "f#one"}, []))
        _, problems = routes.uses_of(code, ["/a"], {"routes": {"/gone": ["f#Gone"]}})
        self.assertIn("f#Gone: the screen list names a source the code does not have", problems)
        self.assertIn("/gone: no source: the code declares no page for it and the screen list names none", problems)
        self.assertEqual(routes.uses_of({"nodes": {}, "routes": []}, [], {})[1],
                         ["no route: the project has no screen list and its code declares no path"])


class FunctionTests(unittest.TestCase):
    def test_a_scanned_control_the_code_does_not_show_is_unknown_and_one_that_only_changes_the_screen_is_not(self):
        acts = [{"control": "row-*", "functions": ["f#Store.open"]}, {"control": "fold"},
                {"control": "", "open": True, "functions": ["f#load"]}]
        code = {"nodes": {"f#Page": {"acts": acts}}}
        got = routes.functions_of(code, {"/a": {"f#Page"}}, {"/a": {"row-7", "fold", "gone"}})
        self.assertEqual(got["/a"], [
            {"control": "", "open": True, "class": "", "function": "load", "file": "f"},
            {"control": "gone", "unknown": ""},
            {"control": "row-*", "class": "Store", "function": "open", "file": "f"}])


    def test_the_controls_of_a_scan_are_those_of_every_device(self):
        screen_list = importlib.import_module("list")
        scan_file = {"devices": {device: {"complete": True, "routes": [
            {"route": "/a", "controls": [{"control": name, "state": "", "kind": "ui"}], "unreached": [], "unnamed": 0}]}
            for device, name in (("iphone", "save"), ("ipad", "more"))}}
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder, "discovery.json")
            file.write_text(json.dumps(scan_file))
            self.assertEqual(screen_list.scanned_controls(str(file)), {"/a": {"save", "more"}})


class CompareTests(unittest.TestCase):
    def test_the_innermost_declaration_of_a_changed_line_selects_its_screens(self):
        old = document("1", {"/a": ["f#Page", "f#Page.title"], "/b": ["f#Page", "f#Gone"]},
                       {"f#Page": [1, 20], "f#Page.title": [3, 4], "f#Gone": [22, 30], "f#spare": [40, 41]})
        new = document("2", {"/a": ["f#Page", "f#Page.title"], "/b": ["f#Page"], "/c": ["g#New"]},
                       {"f#Page": [1, 20], "f#Page.title": [3, 4], "f#spare": [31, 32], "g#New": [1, 2]})
        changes = {"f": ([23], []), "g": ([], [1])}
        got = screen_code.compare(old, new, ["f", "g", "README.md"],
                                  lambda *a: changes.get(a[2], ([], [])))
        self.assertEqual(got["routes"], {"/b": ["f#Gone"], "/c": ["g#New", "new route"]})
        self.assertEqual(got["unused"], ["README.md"])
        changes = {"f": ([3, 40], [])}
        got = screen_code.compare(old, old, ["f"], lambda *a: changes[a[2]])
        self.assertEqual(got, {"routes": {"/a": ["f#Page.title"]}, "removed_routes": [], "unused": ["f#spare"]})


if __name__ == "__main__":
    unittest.main()
