"""What a scan found (NS-55.12): the count of controls without a name on each route."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/ci"))
import screenshots_capture as capture  # noqa: E402


def read(*routes: dict) -> tuple[list, list]:
    """(the routes kept, the problems) of a file with these routes."""
    problems: list = []
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder, "discovery.json")
        file.write_text(json.dumps({"devices": {"iphone": {"complete": True, "routes": list(routes)}}}))
        found = capture.read_discovery(file, ["iphone"], problems)
    return found["iphone"]["routes"], problems


class UnnamedTests(unittest.TestCase):
    def test_the_count_is_passed_on_and_no_key_is_made_up(self):
        routes, problems = read({"route": "/a", "unnamed": 3}, {"route": "/b", "unnamed": 0}, {"route": "/c"})
        self.assertEqual(problems, [])
        self.assertEqual([r.get("unnamed") for r in routes], [3, 0, None])
        self.assertNotIn("unnamed", routes[2])

    def test_a_value_that_is_no_count_is_left_out_and_named(self):
        for value in (-1, 1.5, 2.0, "3", True, None, [1]):
            routes, problems = read({"route": "/a", "unnamed": value})
            self.assertNotIn("unnamed", routes[0], value)
            self.assertEqual(len(problems), 1, value)
            self.assertIn("iphone/a: unnamed is not a whole number", problems[0])

    def test_a_route_scanned_again_counts_once_with_the_larger_number(self):
        total: dict = {}
        for routes in ([{"route": "/a", "unnamed": 2}, {"route": "/b"}, {"route": "/c", "unnamed": 4}],
                       [{"route": "/a", "unnamed": 5}, {"route": "/b", "unnamed": 1}, {"route": "/c"}],
                       [{"route": "/a", "unnamed": 3}]):
            capture.merge(total, {"iphone": {"complete": True, "routes": read(*routes)[0]}})
        self.assertEqual({r["route"]: r["unnamed"] for r in total["iphone"]["routes"]}, {"/a": 5, "/b": 1, "/c": 4})


if __name__ == "__main__":
    unittest.main()
