"""The shared drawing of a Flutter project (Agent State NS-55.2) around the SDK: scripts/ci/flutter/screenshots/draw.py
and how the job chooses it, with a stand-in for ``flutter``. What it draws: test_flutter_engine.py."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.test_screenshots import ROOT, SECRET, StandInTest

DRAW = ROOT / "scripts/ci/flutter/screenshots/draw.py"
# Records its calls, leaves the marks of the engine and writes one picture for each device.
FLUTTER = f"""#!{sys.executable}
import os, pathlib, sys
with open(os.environ["CALLS"], "a") as calls:
    calls.write(" ".join(sys.argv[1:]) + " key=" + os.environ.get("S3_GITHUB_TRANSPORT_SECRET_KEY", "none")
                + " tz=" + os.environ.get("TZ", "none") + " lang=" + os.environ.get("LANG", "none") + "\\n")
if sys.argv[1] == "test":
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
                       "SHOT_PARALLEL": "", **self.env, **env}
        return subprocess.run([sys.executable, str(DRAW), *arguments], cwd=self.project, env=environment,
                              capture_output=True, text=True, timeout=60)

    def calls(self) -> str:
        file = self.project / "calls"
        return file.read_text() if file.exists() else ""

    def test_it_says_what_it_supports_and_runs_nothing(self):
        done = self.draw("--supports")
        self.assertEqual((done.returncode, done.stdout), (0, "missing routes steps devices appearances\n"))
        self.assertEqual(self.calls(), "")

    def test_it_draws_the_devices_of_the_target_and_takes_its_folder_away(self):
        done = self.draw("ios", "out")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("iphone_test.dart", self.calls())
        self.assertIn("ipad_test.dart", self.calls())
        self.assertNotIn("android", self.calls())
        self.assertFalse((self.project / ".dart_tool/screenshots").exists())

    def test_every_machine_draws_with_the_same_clock_and_language(self):
        self.assertEqual(self.draw("macos", "out", TZ="Europe/Berlin", LANG="", LC_ALL="").returncode, 0)
        self.assertIn("tz=UTC lang=en_US.UTF-8", self.calls())

    def test_packages_that_are_current_are_not_fetched_again(self):
        (self.project / "pubspec.yaml").write_text("name: app\n")
        (self.project / ".dart_tool").mkdir()
        config = self.project / ".dart_tool/package_config.json"
        config.write_text("{}")
        os.utime(self.project / "pubspec.yaml", (1000, 1000))
        self.assertEqual(self.draw("macos", "out").returncode, 0)
        self.assertNotIn("pub get", self.calls())
        self.assertIn("--no-pub", self.calls())
        os.utime(config, (500, 500))
        self.assertEqual(self.draw("macos", "out").returncode, 0)
        self.assertIn("pub get", self.calls())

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
        self.assertIn("FAIL step 7: no screen of this target has its route", done.stdout)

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
