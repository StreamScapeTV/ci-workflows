"""The shared drawing of a Flutter project (Agent State NS-55.2, NS-55.8) with the real SDK: draw.py on the invented app
of tests/fixtures/flutter_screens. Skipped without ``flutter``; REQUIRE_FLUTTER=1 fails instead."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
DRAW = ROOT / "scripts/ci/flutter/screenshots/draw.py"
APP = ROOT / "tests/fixtures/flutter_screens"
MISSING = not shutil.which("flutter") and not os.environ.get("REQUIRE_FLUTTER")


def shot(name: str) -> dict:
    return {"do": "shot", "name": name}


def wait(text: str) -> dict:
    return {"do": "wait", "text": text}


def swipe(direction: str, then: str) -> list:
    return [{"do": "swipe", "direction": direction}, wait(then)]


@unittest.skipIf(MISSING, "no flutter on PATH")
class EngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.work = Path(temporary.name)
        cls.app = cls.work / "app"
        shutil.copytree(APP, cls.app, ignore=shutil.ignore_patterns(".dart_tool", "build", "pubspec.lock"))

    def draw(self, target: str, *routes: str, steps: list | None = None, out: Path | None = None, **env):
        out = out or Path(tempfile.mkdtemp(dir=self.work))
        environment = {**os.environ, "SCREENSHOT_STEPS": "", "SCREENSHOT_DEVICES": "", "SCREENSHOT_APPEARANCES": "", **env}
        if steps is not None:
            file = out.parent / f"{out.name}.json"
            file.write_text(json.dumps(steps))
            environment["SCREENSHOT_STEPS"] = str(file)
        done = subprocess.run([sys.executable, str(DRAW), target, str(out), *routes], cwd=self.app, env=environment,
                              capture_output=True, text=True, timeout=900)
        pictures = {file.relative_to(out).as_posix(): file.read_bytes() for file in out.rglob("*") if file.is_file()}
        return done, pictures

    def failures(self, done) -> list:
        return sorted(line.split(": ")[0] for line in done.stdout.splitlines() if line.startswith("FAIL "))

    def test_every_screen_on_each_device_and_a_broken_one_beside_the_others(self):
        done, pictures = self.draw("ios")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(self.failures(done), ["FAIL ipad/broken.png", "FAIL iphone/broken.png"], done.stdout)
        self.assertIn("the pot is broken", done.stdout)
        names = ["flaky.png", "index.png", "plants.png", "plants/[id].png", "plants@empty.png"]
        every = [f"{d}/{n}" for d in ("ipad", "iphone") for n in names] + ["ipad/tablet.png"]
        self.assertEqual(sorted(pictures), sorted(every), done.stdout)
        # Width and height of a PNG: its points twice, the safe area inside.
        self.assertEqual(struct.unpack(">II", pictures["iphone/index.png"][16:24]), (804, 1748))
        self.assertEqual(struct.unpack(">II", pictures["ipad/index.png"][16:24]), (2388, 1668))
        self.assertNotEqual(pictures["iphone/plants.png"], pictures["iphone/plants@empty.png"])

    def test_the_list_names_the_screens_of_app_dart_and_draws_nothing(self):
        done = subprocess.run([sys.executable, str(DRAW), "--list", "ios"], cwd=self.app, capture_output=True,
                              text=True, timeout=900)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        listed = {(s["route"], s["state"]): s["devices"] for s in json.loads(done.stdout)}
        self.assertEqual(listed["/", None], ["iphone", "ipad"])
        self.assertEqual(listed["/plants", "empty"], ["iphone", "ipad"])
        self.assertEqual(listed["/tablet", None], ["ipad"])
        self.assertFalse((self.app / ".dart_tool/screenshots").exists())

    def test_routes_in_the_appearances_asked_for_and_dark_looks_dark(self):
        done, pictures = self.draw("macos", "/plants", SCREENSHOT_APPEARANCES="light dark")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(sorted(pictures), ["macos/plants.png", "macos/plants@dark.png"])
        self.assertNotEqual(pictures["macos/plants.png"], pictures["macos/plants@dark.png"])
        done, pictures = self.draw("macos", "/@dark", "/nowhere")
        self.assertEqual(self.failures(done), ["FAIL /nowhere"], done.stdout)
        self.assertEqual(sorted(pictures), ["macos/index@dark.png"])

    def test_each_picture_has_exactly_the_pixels_of_its_device(self):
        pixels = {"iphone": (804, 1748), "ipad": (2388, 1668), "android-phone": (1080, 2400),
                  "android-tablet": (2560, 1600), "macos": (2880, 1800), "windows": (2880, 1800), "linux": (2880, 1800)}
        for target in ("ios", "android", "macos", "windows", "linux"):
            done, pictures = self.draw(target, "/plants")
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            for name, data in pictures.items():
                self.assertEqual(struct.unpack(">II", data[16:24]), pixels.pop(name.split("/")[0]), name)
        self.assertEqual(pixels, {})

    def test_screens_that_ask_get_the_size_and_platform_of_the_device(self):
        file = self.app / "tools/screenshots/app.dart"
        source = file.read_text()
        self.addCleanup(file.write_text, source)
        asking = source.replace("List<String> screens(String device) => [",
                                "List<String> screens(String device, {Size? size, TargetPlatform? platform}) => [")
        asking = asking.replace("if (device == 'ipad') '/tablet',",
                                "if (size!.shortestSide >= 600 && platform == TargetPlatform.iOS) '/tablet',")
        file.write_text(asking)
        done, pictures = self.draw("ios", "/tablet")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(sorted(pictures), ["ipad/tablet.png"], done.stdout)
        self.assertIn("left out: /tablet on iphone", done.stdout)

    def test_fixed_width_families_have_a_font_and_an_unknown_one_is_named(self):
        routes = [f"/type/{family}{state}" for family in ("Menlo", "monospace", "Nowhere") for state in ("", "@wide")]
        done, pictures = self.draw("macos", *routes, GARDEN_SCREENS=" ".join(routes))
        self.assertEqual(self.failures(done), ["FAIL macos/type/Nowhere.png", "FAIL macos/type/Nowhere@wide.png"],
                         done.stdout)
        self.assertIn('there is no font for the family "Nowhere"', done.stdout)
        narrow = {family: pictures[f"macos/type/{family}.png"] for family in ("Menlo", "monospace")}
        wide = {family: pictures[f"macos/type/{family}@wide.png"] for family in narrow}
        # The box glyph is the same for every letter.
        self.assertNotEqual(narrow["Menlo"], wide["Menlo"])
        self.assertNotEqual(narrow["monospace"], wide["monospace"])
        self.assertEqual(narrow["Menlo"], narrow["monospace"])

    def test_a_character_no_font_of_the_text_has_fails_and_the_named_cjk_font_draws_it(self):
        done, pictures = self.draw("macos", "/words", "/words@wide", GARDEN_SCREENS="/words /words@wide")
        self.assertEqual(self.failures(done), ["FAIL macos/words.png"], done.stdout + done.stderr)
        self.assertIn('no font of its text has "植物カタ"', done.stdout)
        self.assertEqual(sorted(pictures), ["macos/words@wide.png"])

    def scan(self, target: str, *routes: str, **env):
        file = Path(tempfile.mkdtemp(dir=self.work)) / "discovery.json"
        done, pictures = self.draw(target, *routes, SCREENSHOT_DISCOVERY=str(file),
                                   GARDEN_SCREENS="/controls /controls@empty", **env)
        return done, pictures, json.loads(file.read_text())["devices"]

    def test_a_scan_lists_the_controls_of_each_screen_and_state_and_taps_nothing(self):
        done, pictures, found = self.scan("android", "/controls", "/controls@empty",
                                          SCREENSHOT_APPEARANCES="light dark")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(len(pictures), 8)
        # Once for each screen and state of a device, not once for each appearance.
        self.assertEqual(sum(line.startswith("scan android-phone/controls") and line.endswith("ms")
                             for line in done.stdout.splitlines()), 2, done.stdout)
        route = {r["route"]: r for r in found["android-phone"]["routes"]}["/controls"]
        controls = {(c["control"], c["state"]) for c in route["controls"]}
        # A wrapper's identifier, else the test key; the switch is there only after a scroll. The navigation bar is of
        # Home alone, and the framework's back button has no name.
        self.assertEqual(controls, {("water", ""), ("feed", ""), ("delete-plant", ""), ("remind", "scroll-1"),
                                    ("add", "empty")}, done.stdout)
        self.assertEqual({u["control"]: u["why"] for u in route["unreached"]},
                         {"water": "not_safe", "feed": "disabled", "delete-plant": "not_safe", "remind": "not_safe",
                          "add": "not_safe"})
        # Nameless and the back button, on the screen and on its empty state.
        self.assertEqual(route["unnamed"], 3, done.stdout)
        self.assertEqual(route["title"], "Controls")
        self.assertFalse(found["android-phone"]["complete"])
        _, _, again = self.scan("android", "/controls", "/controls@empty", SCREENSHOT_APPEARANCES="light dark")
        self.assertEqual(again, found)

    def test_a_scan_of_the_whole_app_is_complete_only_when_every_screen_was_read(self):
        done, _, found = self.scan("macos")
        self.assertEqual(done.returncode, 1, done.stdout)  # /broken
        self.assertFalse(found["macos"]["complete"])
        file = self.app / "tools/screenshots/app.dart"
        source = file.read_text()
        self.addCleanup(file.write_text, source)
        file.write_text(source.replace("  '/broken',\n", ""))
        done, _, found = self.scan("macos")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(found["macos"]["complete"], done.stdout)
        routes = {r["route"]: r for r in found["macos"]["routes"]}
        self.assertIn("/controls", routes)

    def test_a_scan_reads_a_long_list_up_to_100_scrolls_and_counts_it_as_cut(self):
        file = Path(tempfile.mkdtemp(dir=self.work)) / "discovery.json"
        done, _ = self.draw("android", "/long", SCREENSHOT_DISCOVERY=str(file), SCREENSHOT_DEVICES="android-phone",
                            GARDEN_SCREENS="/long")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        device = json.loads(file.read_text())["devices"]["android-phone"]
        self.assertEqual((device["cut"], device["why"]), (1, "not every screen was asked for"))
        controls = [c["control"] for c in device["routes"][0]["controls"]]
        # Far beyond 15 scrolls, and not the end of the list.
        self.assertIn("row-4", controls, done.stdout)
        self.assertNotIn("row-19", controls)

    def test_a_step_taps_a_control_by_its_semantics_identifier(self):
        done, pictures = self.draw("macos", steps=[{"step": 1, "route": "/controls", "actions": [
            {"do": "tap", "on": "water"}, shot("tap_water")]}], GARDEN_SCREENS="/controls")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(sorted(pictures), ["macos/controls@1-tap_water.png"])

    def test_the_actions_of_steps_give_their_shots(self):
        steps = [
            {"step": 1, "route": "/", "actions": [
                {"do": "type", "on": "Note", "text": "Sunny"}, wait("Sunny"),
                {"do": "tap", "on": "Water"}, wait("Watered"),
                {"do": "long_press", "on": "Hold me"}, wait("Held"), shot("after_tapping"),
                {"do": "type", "on": "Last note", "text": "Far down"}, wait("Far down"),
                {"do": "scroll", "to": "end"}, shot("at_the_end")]},
            {"step": 2, "route": "/", "actions": [
                {"do": "tap", "on": "Open plants"}, wait("Basil"), {"do": "back"}, {"do": "wait", "seconds": 0.2},
                wait("Water"), shot("back_home")]},
            {"step": 3, "route": "/pages", "actions": [
                *swipe("left", "Right page"), *swipe("right", "Middle page"), *swipe("up", "Bottom page"),
                *swipe("down", "Middle page"), *swipe("down", "Top page"), shot("top_page")]},
            {"step": 4, "route": "/plants", "state": "empty"},
        ]
        done, pictures = self.draw("android", steps=steps, SCREENSHOT_DEVICES="android-phone", GARDEN_SCREENS="/pages")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        names = ["index@1-after_tapping", "index@1-at_the_end", "index@2-back_home", "pages@3-top_page", "plants@empty"]
        self.assertEqual(sorted(pictures), [f"android-phone/{n}.png" for n in names])
        self.assertNotEqual(pictures["android-phone/index@1-after_tapping.png"],
                            pictures["android-phone/index@1-at_the_end.png"])

    def test_a_step_that_cannot_be_done_names_the_action_and_keeps_no_picture(self):
        steps = [
            {"step": 5, "route": "/", "actions": [shot("before_the_tap"), {"do": "tap", "on": "no such thing"}]},
            {"step": 6, "route": "/plants", "actions": [shot("Not A Name")]},
            {"step": 7, "route": "/plants", "actions": [shot("the_list")]},
            {"step": 8, "route": "/nowhere"},
        ]
        done, pictures = self.draw("macos", steps=steps)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn('FAIL macos/index.png: step 5: action 2 tap "no such thing": not on screen', done.stdout)
        self.assertIn('step 6: action 1 shot: "shot" needs a "name"', done.stdout)
        self.assertIn("FAIL step 8: no screen of this run has its route", done.stdout)
        self.assertEqual(sorted(pictures), ["macos/plants@7-the_list.png"])


    def test_windows_and_linux_have_the_fonts_of_their_own_text(self):
        for target in ("windows", "linux"):
            with self.subTest(target=target):
                done, pictures = self.draw(target, "/plants")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(sorted(pictures), [f"{target}/plants.png"])

    def test_an_error_of_the_app_fails_its_screen_alone_and_the_next_ones_are_drawn(self):
        routes = ["/overflow", "/unawaited", "/plants"]
        out = Path(tempfile.mkdtemp(dir=self.work))
        (out / "macos").mkdir()
        (out / "macos/overflow.png").write_bytes(b"of an earlier run")
        done, pictures = self.draw("macos", *routes, out=out, GARDEN_SCREENS="/overflow /unawaited")
        self.assertEqual(self.failures(done), ["FAIL macos/overflow.png", "FAIL macos/unawaited.png"], done.stdout)
        self.assertRegex(done.stdout, "FAIL macos/overflow.png: A RenderFlex overflowed")
        self.assertRegex(done.stdout, "FAIL macos/unawaited.png: MissingPluginException")
        self.assertIn("close saw true", done.stdout)
        self.assertEqual(sorted(pictures), ["macos/plants.png"])
        steps = [{"step": 4, "route": "/on-tap", "actions": [{"do": "tap", "on": "Feed"}, shot("fed")]},
                 {"step": 5, "route": "/plants"}]
        done, pictures = self.draw("macos", steps=steps, GARDEN_SCREENS="/on-tap")
        self.assertEqual(self.failures(done), ["FAIL macos/on-tap.png"], done.stdout)
        self.assertRegex(done.stdout, "step 4: MissingPluginException.*feed")
        self.assertEqual(sorted(pictures), ["macos/plants.png"])

    def test_a_picture_waits_for_images_and_a_screen_that_moves_must_say_so(self):
        routes = ["/slow", "/quick", "/spinner", "/spinner@declared"]
        done, pictures = self.draw("macos", *routes, GARDEN_SCREENS=" ".join(routes))
        self.assertEqual(self.failures(done), ["FAIL macos/spinner.png"], done.stdout)
        self.assertIn("FAIL macos/spinner.png: still moving after 20 seconds", done.stdout)
        self.assertEqual(pictures["macos/slow.png"], pictures["macos/quick.png"])
        self.assertIn("macos/spinner@declared.png", pictures)

    def test_a_handled_bad_image_is_drawn_and_one_that_never_comes_fails_its_screen_alone(self):
        routes = ["/bad-image", "/never", "/quick", "/plants"]
        done, pictures = self.draw("macos", *routes, GARDEN_SCREENS=" ".join(routes))
        self.assertEqual(self.failures(done), ["FAIL macos/never.png"], done.stdout)
        self.assertIn("FAIL macos/never.png: still loading an image after 20 seconds", done.stdout)
        self.assertEqual(sorted(pictures), ["macos/bad-image.png", "macos/plants.png", "macos/quick.png"])
        # Only the handled one is given up, and nothing of either is left for a screen after it.
        self.assertEqual(done.stdout.count("an image does not load"), 1, done.stdout)

    def test_a_late_error_fails_its_own_screen_and_not_the_next(self):
        routes = ["/late", "/slow"]
        done, pictures = self.draw("macos", *routes, GARDEN_SCREENS=" ".join(routes))
        self.assertEqual(self.failures(done), ["FAIL macos/late.png"], done.stdout)
        self.assertIn("FAIL macos/late.png: late water (after the screen was left)", done.stdout)
        self.assertEqual(sorted(pictures), ["macos/slow.png"])

    def test_with_animations_off_images_are_waited_for_and_scrolling_is_not_slow(self):
        done, pictures = self.draw("macos", "/slower@declared", "/quick",
                                   GARDEN_SCREENS="/slower@declared /quick")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(pictures["macos/slower@declared.png"], pictures["macos/quick.png"])
        steps = [{"step": 6, "route": "/busy-list", "state": "declared",
                  "actions": [{"do": "scroll", "to": "end"}, shot("at_the_end")]}]
        done, pictures = self.draw("macos", steps=steps, GARDEN_SCREENS="/busy-list@declared",
                                   SHOT_ACTION_SECONDS="12")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(sorted(pictures), ["macos/busy-list@declared@6-at_the_end.png"])

    def test_an_action_that_takes_too_long_is_named_and_not_tried_again(self):
        steps = [
            {"step": 1, "route": "/stuck", "actions": [{"do": "back"}]},
            # Longer than an action may take beside its own waiting.
            {"step": 2, "route": "/plants", "actions": [{"do": "wait", "seconds": 10}, shot("after_waiting")]},
        ]
        done, pictures = self.draw("macos", steps=steps, GARDEN_SCREENS="/stuck", SHOT_ACTION_SECONDS="8")
        self.assertIn("FAIL macos/stuck.png: step 1: action 1 back: took more than 8 seconds", done.stdout)
        self.assertEqual(done.stdout.count("asked to leave"), 1, done.stdout)
        self.assertEqual(sorted(pictures), ["macos/plants@2-after_waiting.png"])

    def test_the_cursor_of_a_field_is_always_drawn_the_same(self):
        steps = [{"step": 3, "route": "/", "actions": [
            {"do": "type", "on": "Note", "text": "Rain"}, shot("first_look"),
            {"do": "wait", "seconds": 0.3}, shot("second_look"),
            {"do": "wait", "seconds": 0.3}, shot("third_look")]}]
        done, pictures = self.draw("macos", steps=steps)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(len(set(pictures.values())), 1)

    def test_what_a_device_leaves_out_is_said_and_what_none_has_fails(self):
        done, _ = self.draw("ios", "/tablet")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("left out: /tablet on iphone", done.stdout)
        steps = [{"step": 9, "route": "/plants", "device": "ipad"}, {"step": 10, "route": "/gone", "device": "iphone"}]
        done, _ = self.draw("ios", steps=steps, SCREENSHOT_DEVICES="iphone")
        self.assertEqual(self.failures(done), ["FAIL step 10"], done.stdout)
        self.assertIn("left out: step 9", done.stdout)


if __name__ == "__main__":
    unittest.main()
