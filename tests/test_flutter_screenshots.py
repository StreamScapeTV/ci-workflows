"""The shared drawing of a Flutter project (Agent State NS-55.2) around the SDK: scripts/ci/flutter/screenshots/draw.py
and how the job chooses it, with a stand-in for ``flutter``. What it draws: test_flutter_engine.py."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests.test_screenshots import ROOT, SECRET, StandInTest

DRAW = ROOT / "scripts/ci/flutter/screenshots/draw.py"
# Records its calls, leaves the marks of the engine and writes one picture for each device.
FLUTTER = f"""#!{sys.executable}
import json, os, pathlib, sys
with open(os.environ["CALLS"], "a") as calls:
    calls.write(" ".join(sys.argv[1:]) + " key=" + os.environ.get("S3_GITHUB_TRANSPORT_SECRET_KEY", "none")
                + " tz=" + os.environ.get("TZ", "none") + " lang=" + os.environ.get("LANG", "none") + "\\n")
if sys.argv[1] == "pub" and os.environ.get("PUB_FAILS"):
    sys.exit(1)
if sys.argv[1] == "test" and os.environ.get("SHOT_LIST"):
    for entry in [a for a in sys.argv if a.endswith("_test.dart")]:
        device = pathlib.Path(entry).name.removesuffix("_test.dart").replace("_", "-")
        screens = ["index", "plants/[id]@empty"] + (["garden"] if device == "ipad" else [])
        if device != os.environ.get("BREAKS"):
            pathlib.Path(os.environ["SHOT_LIST"], device).write_text(json.dumps(screens))
    print("flutter says something")
elif sys.argv[1] == "test":
    marks = pathlib.Path(os.environ["SHOT_DONE"])
    for entry in [a for a in sys.argv if a.endswith("_test.dart")]:
        device = pathlib.Path(entry).name.removesuffix("_test.dart").replace("_", "-")
        assert "drawDevice('" + device + "'" in pathlib.Path(entry).read_text()
        assert pathlib.Path(entry).parent.joinpath("engine.dart").is_file()
        if device != os.environ.get("BREAKS"):
            (marks / device).touch()
            (marks / ("route-0@" + device)).touch()
        picture = pathlib.Path(os.environ["SHOT_OUT"], device, "settings.png")
        picture.parent.mkdir(parents=True, exist_ok=True)
        picture.write_bytes(b"picture")
        if device == os.environ.get("EMPTY"):
            picture.unlink()
    if os.environ.get("ASKS"):
        (marks / ("asked-" + os.environ["ASKS"])).touch()
    print(os.environ.get("SAYS", "ok"))
"""


def flutter_in(folder: Path) -> dict:
    program = folder / "flutter"
    program.write_text(FLUTTER)
    program.chmod(0o755)
    return {"FLUTTER": str(program), "CALLS": str(folder / "calls")}


@unittest.skipIf(os.name == "nt", "the stand-in is run by its first line")
class DrawTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name)
        self.env = flutter_in(self.project)
        (self.project / "tools/screenshots").mkdir(parents=True)
        (self.project / "tools/screenshots/app.dart").write_text("// the app's screens\n")

    def draw(self, *arguments: str, **env):
        environment = {**os.environ, "SCREENSHOT_STEPS": "", "SCREENSHOT_DEVICES": "", "SCREENSHOT_APPEARANCES": "",
                       "SCREENSHOT_FROM_INVENTORY": "", "SHOT_PARALLEL": "", **self.env, **env}
        return subprocess.run([sys.executable, str(DRAW), *arguments], cwd=self.project, env=environment,
                              capture_output=True, text=True, timeout=60)

    def calls(self) -> str:
        file = self.project / "calls"
        return file.read_text() if file.exists() else ""

    def test_it_says_what_it_supports_and_runs_nothing(self):
        done = self.draw("--supports")
        self.assertEqual((done.returncode, done.stdout), (0, "missing routes steps devices appearances list discover\n"))
        self.assertEqual(self.calls(), "")

    def test_the_list_names_each_screen_with_its_devices_and_draws_nothing(self):
        done = self.draw("--list", "ios", SCREENSHOT_DEVICES="iphone")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(json.loads(done.stdout), [
            {"route": "/", "state": None, "devices": ["iphone", "ipad"]},
            {"route": "/plants/[id]", "state": "empty", "devices": ["iphone", "ipad"]},
            {"route": "/garden", "state": None, "devices": ["ipad"]}])
        self.assertIn("flutter says something", done.stderr)
        self.assertFalse((self.project / ".dart_tool/screenshots").exists())
        self.assertEqual(list(self.project.rglob("*.png")), [])
        broken = self.draw("--list", "ios", BREAKS="ipad")
        self.assertEqual((broken.returncode, broken.stdout), (1, ""))

    def test_it_draws_the_devices_of_the_target_and_takes_its_folder_away(self):
        done = self.draw("ios", "out")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("iphone_test.dart", self.calls())
        self.assertIn("ipad_test.dart", self.calls())
        self.assertNotIn("android", self.calls())
        self.assertFalse((self.project / ".dart_tool/screenshots").exists())

    def test_every_machine_draws_with_the_same_clock_and_language(self):
        self.assertEqual(self.draw("macos", "out", TZ="Europe/Berlin", LANG="de_DE.UTF-8", LC_ALL="fr_FR.UTF-8").returncode, 0)
        self.assertIn("tz=UTC lang=en_US.UTF-8", self.calls())

    def test_packages_that_are_current_are_not_fetched_again(self):
        sdk = self.project / "sdk"
        (sdk / "bin/cache").mkdir(parents=True)
        shutil.copy2(self.env["FLUTTER"], sdk / "bin/flutter")
        self.env["FLUTTER"] = str(sdk / "bin/flutter")
        (sdk / "bin/cache/flutter.version.json").write_text(json.dumps({"flutterVersion": "3.0.0"}))
        (self.project / "member").mkdir()
        sources = [self.project / "pubspec.yaml", self.project / "member/pubspec.yaml"]
        for source in sources:
            source.write_text("name: app\n")
        subprocess.run(["git", "init", "-q"], cwd=self.project, check=True)
        subprocess.run(["git", "add", "pubspec.yaml", "member"], cwd=self.project, check=True)
        config = self.project / ".dart_tool/package_config.json"
        config.parent.mkdir()

        def fetched(version: str = "3.0.0", newer: Path | None = None) -> bool:
            config.write_text(json.dumps({"flutterRoot": sdk.resolve().as_uri(), "flutterVersion": version}))
            for source in sources:
                os.utime(source, (1000, 1000))
            os.utime(config, (2000, 2000))
            if newer:
                os.utime(newer, (3000, 3000))
            (self.project / "calls").unlink(missing_ok=True)
            done = self.draw("macos", "out")
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertEqual("pub get" in self.calls(), "--no-pub" not in self.calls())
            return "pub get" in self.calls()

        self.assertFalse(fetched())
        self.assertTrue(fetched(newer=sources[1]), "a member of the workspace changed")
        self.assertTrue(fetched(version="2.0.0"), "another SDK wrote the package config")

    def test_a_run_that_never_draws_leaves_no_old_picture_where_it_would_draw(self):
        steps = self.project / "steps.json"
        steps.write_text(json.dumps([{"step": 7, "route": "/plants", "actions": [{"do": "shot", "name": "open"}]}]))
        names = ["index.png", "plants.png", "plants@7-open.png", "pots@empty.png"]
        for routes, env, gone in (((), {}, names), (("/", "/pots"), {}, ["index.png", "pots@empty.png"]),
                                  ((), {"SCREENSHOT_STEPS": str(steps)}, ["plants@7-open.png"])):
            with self.subTest(gone=gone):
                folder = self.project / "out/macos"
                folder.mkdir(parents=True, exist_ok=True)
                for name in names:
                    (folder / name).write_bytes(b"old")
                done = self.draw("macos", "out", *routes, PUB_FAILS="1", **env)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertEqual(sorted(file.name for file in folder.iterdir()), sorted(set(names) - set(gone)))

    def test_a_call_removes_no_picture_of_another_appearance_or_device(self):
        # A job calls several times into one folder: these are of an earlier call.
        kept = ["iphone/plants@empty.png", "ipad/plants@empty@dark.png"]
        for name in [*kept, "iphone/plants@empty@dark.png"]:
            (self.project / "out" / name).parent.mkdir(parents=True, exist_ok=True)
            (self.project / "out" / name).write_bytes(b"drawn before")
        done = self.draw("ios", "out", "/plants", PUB_FAILS="1", SCREENSHOT_DEVICES="iphone",
                         SCREENSHOT_APPEARANCES="dark")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(sorted(file.relative_to(self.project / "out").as_posix()
                                for file in (self.project / "out").rglob("*.png")), sorted(kept))

    def test_only_the_devices_asked_for_are_drawn(self):
        self.assertEqual(self.draw("ios", "out", SCREENSHOT_DEVICES="ipad").returncode, 0)
        self.assertNotIn("iphone_test.dart", self.calls())

    def test_what_cannot_be_drawn_is_refused_before_anything_runs(self):
        for target, env, line in (("ios", {"SCREENSHOT_DEVICES": "iphone macos"}, "FAIL macos: the target ios"),
                                  ("web", {}, "FAIL web: there is no drawing"),
                                  ("ios", {"SCREENSHOT_APPEARANCES": "sepia"}, 'no appearance "sepia"')):
            with self.subTest(line=line):
                done = self.draw(target, "out", **env)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn(line, done.stdout)
        (self.project / "tools/screenshots/app.dart").unlink()
        self.assertIn("has no tools/screenshots/app.dart", self.draw("ios", "out").stdout)
        self.assertEqual(self.calls(), "")

    def test_a_failed_screen_a_broken_device_and_what_nobody_drew_fail_the_run(self):
        done = self.draw("macos", "out", SAYS="FAIL macos/plants.png: the pot is broken")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        done = self.draw("ios", "out", "/settings", "/nowhere", BREAKS="ipad", ASKS="7")
        self.assertEqual(done.returncode, 1)
        self.assertIn("FAIL ipad: the run ended before every screen was drawn", done.stdout)
        self.assertIn("FAIL /nowhere: no screen has this route", done.stdout)
        self.assertNotIn("FAIL /settings", done.stdout)
        self.assertIn("FAIL step 7: no screen of this run has its route", done.stdout)

    def test_a_step_for_no_device_of_the_run_is_left_out_and_one_for_a_device_of_it_still_fails(self):
        steps = self.project / "steps.json"
        steps.write_text(json.dumps([{"step": 7, "route": "/a", "device": "iphone"},
                                     {"step": 8, "route": "/a", "target": "ios"},
                                     {"step": 9, "route": "/gone", "device": "android-phone"},
                                     {"step": 10, "route": "/a", "device": "iphone"},
                                     {"step": 10, "route": "/gone", "device": "android-tablet"}]))
        for number, fails in (("7", False), ("8", False), ("9", True), ("10", True)):
            with self.subTest(step=number):
                done = self.draw("android", "out", ASKS=number, SCREENSHOT_STEPS=str(steps))
                self.assertEqual(done.returncode, int(fails), done.stdout + done.stderr)
                self.assertIn(f"{'FAIL' if fails else 'left out:'} step {number}: ", done.stdout)

    def test_what_only_the_inventory_names_is_not_drawn_and_no_failure(self):
        done = self.draw("ios", "out", "/settings", "/nowhere", ASKS="7", SCREENSHOT_FROM_INVENTORY="1")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("not drawn: /nowhere: no screen has this route", done.stdout)
        self.assertIn("not drawn: step 7: no screen of this run has its route", done.stdout)
        self.assertNotIn("FAIL", done.stdout)
        for env, line in (({"BREAKS": "ipad"}, "FAIL ipad: the run ended"),
                          ({"SAYS": "FAIL ipad/plants.png: broken"}, "FAIL ipad/plants.png")):
            done = self.draw("ios", "out", "/settings", SCREENSHOT_FROM_INVENTORY="1", **env)
            self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
            self.assertIn(line, done.stdout)

    def test_a_run_of_every_screen_that_draws_none_on_a_device_fails_and_names_it(self):
        done = self.draw("ios", "out", EMPTY="ipad", SCREENSHOT_FROM_INVENTORY="1")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("FAIL ipad: no screen was drawn", done.stdout)
        self.assertNotIn("FAIL iphone", done.stdout)
        # A call whose routes no screen has draws nothing either, and is no failure.
        done = self.draw("macos", "out", "/settings", "/nowhere", EMPTY="macos", SCREENSHOT_FROM_INVENTORY="1")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_a_dark_route_without_dark_among_the_appearances_fails(self):
        done = self.draw("macos", "out", "/settings@dark", SCREENSHOT_APPEARANCES="light")
        self.assertEqual(done.returncode, 1)
        self.assertIn("FAIL /settings@dark: dark is not among", done.stdout)


@unittest.skipIf(os.name == "nt", "the stand-in is run by its first line")
class JobTests(StandInTest):
    """scripts/ci/flutter/screenshots.sh chooses what draws."""

    OWN = '#!/usr/bin/env bash\nmkdir -p "$2/android-phone"\nprintf own > "$2/android-phone/own.png"\n'

    def app(self, script: str | None) -> Path:
        source = self.checkout(script)
        (source / "tools/screenshots").mkdir(parents=True)
        (source / "tools/screenshots/app.dart").write_text("// the app's screens\n")
        return source

    def test_a_project_with_app_dart_is_drawn_by_the_shared_script_which_gets_no_key(self):
        for script in (None, self.OWN):
            with self.subTest(own=bool(script)):
                stand_in = flutter_in(Path(tempfile.mkdtemp(dir=self.work)))
                done = self.stage(self.app(script), CI_OPTIONS_JSON=json.dumps({"appearances": ["light", "dark"]}),
                                  **stand_in)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                calls = Path(stand_in["CALLS"]).read_text()
                self.assertIn("android_tablet_test.dart", calls)
                self.assertNotIn(SECRET, calls)
                self.assertIn("screenshots/example/android-phone/settings/settings__page.png", self.server.fake.objects)
                self.assertNotIn("screenshots/example/android-phone/own/own__page.png", self.server.fake.objects)

    def test_without_app_dart_the_projects_own_script_draws_as_before(self):
        done = self.stage(self.checkout(self.OWN))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("screenshots/example/android-phone/own/own__page.png", self.server.fake.objects)

    def test_another_kind_does_not_use_app_dart(self):
        self.assertEqual(self.stage(self.app(None), kind="xcode").returncode, 78)


if __name__ == "__main__":
    unittest.main()
