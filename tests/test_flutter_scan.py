"""The rules of a Flutter project's scan (Agent State NS-55.12): scripts/ci/flutter/screenshots/scan.py on what the
engine reads. What the engine reads of an app: test_flutter_engine.py."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts/ci"), str(ROOT / "scripts/ci/flutter/screenshots")]
import scan  # noqa: E402
import screenshots_capture as capture  # noqa: E402


def found(node: int, name: str = "", **more) -> dict:
    return {"node": node, "id": name, "enabled": True, "label": False, "navigation": False, "safe": False, **more}


class ScanRuleTests(unittest.TestCase):
    def test_navigation_is_of_home_alone_and_is_safe_as_back_and_close_are(self):
        position = [found(1, "nav-plants", navigation=True), found(2, "sidenav.more"), found(3, "close", safe=True),
                    found(4, "save")]
        controls, unreached, _ = scan.screen_of("/", "", [position])
        self.assertEqual([c["control"] for c in controls], ["nav-plants", "sidenav.more", "close", "save"])
        self.assertEqual(unreached, [{"control": "save", "why": "not_safe"}])
        controls, _, counts = scan.screen_of("/plants", "", [position + [found(5, navigation=True)]])
        self.assertEqual([c["control"] for c in controls], ["close", "save"])
        self.assertEqual(sum(counts.values()), 2)

    def test_a_scroll_position_is_a_state_only_with_new_controls_and_a_node_counts_once(self):
        positions = [[found(1, "a"), found(9, label=True)], [found(1, "a"), found(9, label=True)],
                     [found(2, "b"), found(8), found(7, "has space")]]
        controls, _, counts = scan.screen_of("/x", "empty", positions)
        self.assertEqual([(c["control"], c["state"]) for c in controls], [("a", "empty"), ("b", "empty-scroll-1")])
        self.assertEqual(counts, {"named": 2, "label_only": 1, "no_name": 1, "bad_id": 1})

    def test_the_file_is_the_one_the_job_reads_and_complete_needs_the_whole_app(self):
        screens = [{"path": "index", "title": "Home", "positions": [[found(1, "add"), found(2)]], "cut": True},
                   {"path": "plants/[id]@empty", "title": None, "positions": [[found(3, "water")]]}]
        with tempfile.TemporaryDirectory() as folder:
            folder, file = Path(folder), Path(folder) / "discovery.json"

            def complete(finished=("iphone",), asked_all=True, failed=()) -> dict:
                (folder / "iphone").write_text(json.dumps({"failed": list(failed), "screens": screens}))
                scan.write(file, folder, ["iphone", "ipad"], list(finished), asked_all)
                problems: list = []
                read = capture.read_discovery(file, None, problems)
                self.assertEqual(problems, [])
                return read

            read = complete()
            # A cut list is counted and takes nothing away.
            self.assertEqual((read["iphone"]["complete"], read["iphone"]["cut"]), (True, 1))
            self.assertNotIn("why", read["iphone"])
            # A device the engine left nothing of is there, and not complete.
            self.assertEqual(read["ipad"], {"complete": False, "routes": [], "why": "the run did not finish"})
            routes = {r["route"]: r for r in read["iphone"]["routes"]}
            self.assertEqual((routes["/"]["title"], routes["/"]["unnamed"]), ("Home", 1))
            self.assertEqual(routes["/plants/[id]"]["controls"], [{"control": "water", "state": "empty", "kind": "ui"}])
            self.assertEqual(complete(asked_all=False)["iphone"]["why"], "not every screen was asked for")
            self.assertEqual(complete(finished=())["iphone"]["why"], "the run did not finish")
            broken = complete(failed=["index", "plants/[id]@empty"])["iphone"]
            self.assertEqual((broken["complete"], broken["why"]), (False, "screens failed: /, /plants/[id]@empty"))
            self.assertEqual(len(complete(failed=["a" * 400])["iphone"]["why"]), 300)


if __name__ == "__main__":
    unittest.main()
