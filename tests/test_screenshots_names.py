"""The names of the pictures (Agent State NS-55.3), against the list of examples Agent State's tests copy."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci"))
import screenshots_names as names  # noqa: E402

EXAMPLES = json.loads((ROOT / "tests/fixtures/screenshot_names.json").read_text(encoding="utf-8"))


class NameTests(unittest.TestCase):
    def test_every_example(self):
        for example in EXAMPLES["names"]:
            with self.subTest(case=example["case"]):
                name = names.picture_name(**example["picture"])
                self.assertEqual(name, example["name"])
                self.assertLessEqual(len(name.rsplit("/", 1)[-1].encode()), names.MAX_FILE)
        for example in EXAMPLES["refused"]:
            with self.subTest(case=example["case"]), self.assertRaises(ValueError):
                names.picture_name(**example["picture"])

    def test_no_two_examples_share_a_file_name_so_one_folder_holds_them_all(self):
        files = [e["name"].rsplit("/", 1)[-1] for e in EXAMPLES["names"]]
        self.assertGreaterEqual(len(files), 10)
        self.assertEqual(len(set(files)), len(files))

    def test_a_key_over_1024_bytes_is_refused_with_its_route(self):
        names.check_key("k" * 1024, "/a")
        with self.assertRaisesRegex(ValueError, "/the-route"):
            names.check_key("k" * 1025, "/the-route")

    def test_what_a_file_of_the_project_shows(self):
        def shows(file, steps=()):
            return [tuple(p[k] for k in ("route", "state", "step", "action", "appearance"))
                    for p in names.described(file, list(steps))]

        self.assertEqual(shows("index.png"), [("/", None, None, "page", "light")])
        self.assertEqual(shows("accounts/[id]@dark.png"), [("/accounts/[id]", None, None, "page", "dark")])
        self.assertEqual(shows("accounts@empty@412-menu-open.png"), [("/accounts", "empty", 412, "menu-open", "light")])
        steps = [{"step": 1, "route": "/a"}, {"step": 2, "route": "/a", "actions": [{"do": "wait"}]},
                 {"step": 3, "route": "/a", "actions": [{"do": "shot", "name": "x"}]}, {"step": 4, "route": "/b"}]
        self.assertEqual([p[2] for p in shows("a.png", steps)], [1, 2])

    def test_the_names_are_not_switched_on_before_agent_state_reads_them(self):
        self.assertFalse(names.NAMES_OF_NS_55_3)


if __name__ == "__main__":
    unittest.main()
