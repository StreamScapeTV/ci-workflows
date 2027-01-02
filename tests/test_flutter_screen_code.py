"""Which code each screen of a Flutter project uses (Agent State NS-59.2), with the real SDK:
flutter/screen_code/list.py on the invented app of tests/fixtures/flutter_screen_code. Skipped without ``flutter``;
REQUIRE_FLUTTER=1 fails instead."""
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
LIST = ROOT / "scripts/ci/flutter/screen_code/list.py"
COMPARE = ROOT / "scripts/ci/screen_code.py"
APP = ROOT / "tests/fixtures/flutter_screen_code"
MISSING = not shutil.which("flutter") and not os.environ.get("REQUIRE_FLUTTER")
SCREENS = ["/plants", "/tools", "/tools/[tool]", "/lists/pots", "/lists/hoses", "/garden", "/water", "/beds",
           "/menu", "/jobs", "/orders", "/order", "/recent", "/lost", "/shed", "/viewed"]


@unittest.skipIf(MISSING, "no flutter on PATH")
class ScreenCodeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.work = Path(temporary.name)
        cls.app = cls.work / "app"
        shutil.copytree(APP, cls.app, ignore=shutil.ignore_patterns(".dart_tool", "build", "pubspec.lock"))
        (cls.app / ".gitignore").write_text(".dart_tool/\npubspec.lock\n")
        (cls.work / "screens.json").write_text(json.dumps([{"route": route} for route in SCREENS]))
        cls.git("init", "-q")
        cls.commit("first")
        cls.done, cls.first = cls.listed("first.json")

    @classmethod
    def git(cls, *arguments):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *arguments], cwd=cls.app,
                       check=True, capture_output=True)

    @classmethod
    def commit(cls, message):
        cls.git("add", "-A")
        cls.git("commit", "-qm", message)

    @classmethod
    def listed(cls, name):
        out = cls.work / name
        done = subprocess.run([sys.executable, str(LIST), str(out), "--routes", str(cls.work / "screens.json")],
                              cwd=cls.app, capture_output=True, text=True, timeout=900)
        if not out.is_file():
            raise AssertionError(done.stdout + done.stderr)
        return done, json.loads(out.read_text(encoding="utf-8"))

    def names(self, route):
        return {name.split("#")[1] for name in self.first["routes"][route]}

    def test_each_screen_has_the_classes_and_functions_it_uses_of_the_projects_own_packages(self):
        self.assertEqual(self.names("/plants"), {"PlantsPage", "Badge", "Panel", "heading", "Words.plants"})
        self.assertEqual(self.names("/tools"), {"ToolsPage", "Panel", "heading", "Words.tools"})
        # The page inside another one has its own page and what wraps it.
        self.assertEqual(self.names("/tools/[tool]"), {"ToolPage", "ToolsPage", "Panel", "heading", "Words.tools"})
        self.assertIn("parts/lib/parts.dart#heading", self.first["routes"]["/plants"])

    def test_data_is_followed_only_as_the_screen_list_says_and_a_route_without_a_source_fails(self):
        self.assertEqual(self.names("/lists/pots"), {"ListPage", "entries", "pots"})
        self.assertEqual(self.done.returncode, 1, self.done.stderr)
        failed = [line.split(": ")[0] for line in self.done.stdout.splitlines() if line.startswith("FAIL ")]
        self.assertEqual(failed, ["FAIL /garden", "FAIL /lists/hoses"])

    def test_each_screen_has_the_functions_its_controls_and_its_opening_call(self):
        water = {"class": "Store", "function": "water", "file": "lib/work.dart"}
        functions = self.first["functions"]
        self.assertEqual(functions["/water"], [{"control": "water", **water}])
        beds = functions["/beds"]
        self.assertIn({"control": "again", **water}, beds)
        self.assertIn({"control": "", "open": True, "class": "Store", "function": "load", "file": "lib/work.dart"}, beds)
        # Through the shared widget: where it is given, with the control's name there.
        self.assertIn({"control": "sow", "class": "Store", "function": "sow", "file": "lib/work.dart"}, beds)
        [unknown] = [entry for entry in beds if "unknown" in entry]
        self.assertEqual((unknown["control"], unknown["unknown"].split(":")[0]), ("hook", "lib/work.dart"))
        # What only changes the screen itself calls no function of the app.
        self.assertEqual(len(beds), 4)
        # A navigator opens a screen, a value that is only read is no function, and a callback of a shared widget
        # with another name than on... is followed where it is given.
        prune = {"class": "Store", "function": "prune", "file": "lib/work.dart"}
        self.assertEqual(functions["/menu"], [
            {"control": "again", **prune}, {"control": "go", "navigation": True}, {"control": "last", **prune},
            {"control": "leave", "navigation": True}, {"control": "prune", **prune}])
        # Work given to one method is named by what is given; a static helper that takes a context only shows something.
        self.assertEqual([(entry["control"], entry["class"], entry["function"]) for entry in functions["/jobs"]],
                         [("mow", "Jobs", "start(Mow)"), ("rake", "Jobs", "start(Jobs.rake)")])
        self.assertEqual(functions["/plants"], [])

    def loaded(self, route):
        return [(entry["class"], entry["function"]) for entry in self.first["functions"][route] if entry.get("open")]

    def test_what_a_screen_loads_is_named_by_what_is_loaded_not_by_the_shared_loader(self):
        self.assertEqual(self.loaded("/orders"), [("", "orderList")])
        self.assertEqual(self.loaded("/order"), [("", "orderDetail")])
        # Through a wrapper, a method and a field, and by a widget that loads it itself.
        self.assertEqual(sorted(self.loaded("/recent")), [("", "orderList"), ("Sources", "tags")])
        # The same source is the same function on both screens.
        self.assertIn(self.first["functions"]["/orders"][0], self.first["functions"]["/recent"])
        # A widget that is given how to load, not what: what is given there is followed the same way.
        self.assertEqual(sorted(self.loaded("/viewed")), [("", "orderDetail"), ("Digging", "dig"), ("Feed", "pull")])
        self.assertEqual(len(self.first["functions"]["/viewed"]), 3)
        [lost] = self.first["functions"]["/lost"]
        self.assertEqual((lost["open"], lost["unknown"].split(":")[0]), (True, "lib/loads.dart"))

    def test_nothing_the_controls_call_is_left_out_silently(self):
        shed = {entry["control"]: entry.get("function", "unknown") for entry in self.first["functions"]["/shed"]}
        # An answer thrown away is work; one that is used (rows, full, name) is none.
        self.assertEqual(shed, {"save": "save", "keep": "keep", "sweep": "sweep", "dig": "dig", "hook": "unknown"})
        [hook] = [entry for entry in self.first["functions"]["/shed"] if entry["control"] == "hook"]
        self.assertEqual(hook["unknown"].split(":")[0], "lib/loads.dart")

    def test_z_a_change_selects_the_screens_that_use_it_and_removed_code_is_found_in_the_list_before(self):
        pages = self.app / "lib/pages.dart"
        text = pages.read_text()
        start, end = text.index("class Badge"), text.index("class PlantsPage")
        pages.write_text((text[:start] + text[end:]).replace(", Badge()", "")
                         .replace("/// The tools.", "/// All tools."))
        (self.app / "lib/lists/hoses.dart").write_text("const hoses = {'hoses': 'Black'};\n")
        (self.app / "README.md").write_text("Notes\n")
        self.commit("second")
        self.listed("second.json")
        done = subprocess.run([sys.executable, str(COMPARE), str(self.work / "first.json"),
                               str(self.work / "second.json")], cwd=self.app, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        got = json.loads(done.stdout)
        self.assertEqual(sorted(got["routes"]), ["/plants"])
        self.assertIn("lib/pages.dart#Badge", got["routes"]["/plants"])
        self.assertEqual(sorted(got["unused"]), ["README.md", "lib/lists/hoses.dart"])


if __name__ == "__main__":
    unittest.main()
