"""The shared store pictures (Agent State NS-56.11): scripts/ci/store_pictures/draw.py."""
from __future__ import annotations

import importlib.util
import os
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("store_pictures_draw", ROOT / "scripts/ci/store_pictures/draw.py")
draw = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(draw)


def png(width: int, height: int, color_type: int = 2) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    row = b"\0" + b"\xf3" * (width * (4 if color_type == 6 else 3))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(row * height)) + chunk(b"IEND", b""))


def has_browser() -> bool:
    try:
        return bool(draw.browser())
    except draw.Refused:
        return False


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.parts, self.out = self.root / "parts", self.root / "out"
        for name, height in (("total", 200), ("rows", 300), ("tower", 4000)):
            self.part("app/start", name, 600, height)
        self.design = {
            "colors": {"green": {"background": "linear-gradient(#17826f,#0b5b50)", "text": "#fff"}},
            "sizes": [
                {"name": "phone", "folder": "a/phone", "parts": "app", "layout": "tall",
                 "width": 540, "height": 960, "headline": 58, "lines": 2},
                {"name": "desk", "folder": "b/desk", "parts": "app", "layout": "wide",
                 "width": 1280, "height": 800, "headline": 60, "lines": 1},
            ],
            "pictures": [{"name": "01_start", "headline": "All of it in one place", "screen": "start",
                          "colors": "green", "layouts": {"tall": [["total", "rows"]], "wide": [["total"], ["rows"]]}}],
        }
        self.picture = self.design["pictures"][0]

    def part(self, folder: str, name: str, width: int, height: int) -> None:
        file = self.parts / folder / f"{name}.png"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(png(width, height))

    def make(self, *only: str) -> list[Path]:
        return draw.draw(self.design, self.parts, self.out, list(only))

    def refuses(self, words: str) -> None:
        with self.assertRaisesRegex(draw.Refused, words):
            self.make()
        self.assertFalse(self.out.exists(), "nothing is written when a picture is refused")


class RefusedStorePicturesTest(Fixture):
    def test_a_missing_screen_is_refused(self) -> None:
        self.picture["screen"] = "gone"
        self.refuses("drew no screen gone")

    def test_a_missing_part_is_refused(self) -> None:
        self.picture["layouts"]["tall"] = [["total", "gone"]]
        self.refuses("has no part gone")

    def test_a_missing_layout_is_refused(self) -> None:
        del self.picture["layouts"]["wide"]
        self.picture["layouts"]["tall"] = [[]]
        self.refuses("there is no layout")

    def test_parts_that_do_not_fit_are_refused(self) -> None:
        self.picture["layouts"]["tall"] = [["total", "tower"]]
        self.refuses("the parts are too high")

        self.picture["layouts"]["tall"] = {"sheet": "tower"}
        self.refuses("the sheet is .* pixels too high")

    def test_a_column_a_little_too_high_gets_narrower(self) -> None:
        size, file = self.design["sizes"][0], self.parts / "app/start/rows.png"
        (_, left, top, width, height), = draw.place(size, [[file]], "01")
        self.assertEqual((32, 476), (left, width))
        self.part("app/start", "rows", 600, 1000)
        (_, left, top, width, height), = draw.place(size, [[file]], "01")
        self.assertLess(width, 476)
        self.assertAlmostEqual(270, left + width / 2, delta=1)
        self.assertLessEqual(top + height, 960 - 32)

    def test_a_sheet_ends_at_the_bottom_edge(self) -> None:
        size, part = self.design["sizes"][0], self.parts / "app/start/rows.png"
        self.assertEqual([(part, 0, 690, 540, 270)], draw.place(size, part, "01"))

    def test_a_part_is_never_enlarged(self) -> None:
        self.part("app/start", "total", 300, 100)
        self.refuses("would be enlarged")

    def test_a_letter_the_font_lacks_is_refused(self) -> None:
        self.picture["headline"] = "Alles für 金"
        self.refuses("letters the font lacks: '金'")

    def test_an_unknown_size_is_refused(self) -> None:
        with self.assertRaisesRegex(draw.Refused, "no size watch"):
            self.make("watch")

    def test_a_wrong_size_and_transparency_are_refused(self) -> None:
        file = self.root / "made.png"
        size = self.design["sizes"][0]
        file.write_bytes(png(540, 959))
        with self.assertRaisesRegex(draw.Refused, "540 x 959, not 540 x 960"):
            draw.check(file, size, "01")
        file.write_bytes(png(540, 960, color_type=6))
        with self.assertRaisesRegex(draw.Refused, "without transparency"):
            draw.check(file, size, "01")
        file.write_bytes(png(540, 960))
        draw.check(file, size, "01")


@unittest.skipUnless(has_browser() or os.environ.get("REQUIRE_BROWSER"), "the Chromium of Playwright is not installed")
class DrawnStorePicturesTest(Fixture):
    def test_every_size_is_exact_and_replaces_the_earlier_pictures(self) -> None:
        old = self.out / "a/phone/02_old.png"
        old.parent.mkdir(parents=True)
        old.write_bytes(b"old")
        made = self.make()
        self.assertEqual([self.out / "a/phone/01_start.png", self.out / "b/desk/01_start.png"], made)
        self.assertEqual([(540, 960, 2), (1280, 800, 2)], [draw.png_header(file) for file in made])
        self.assertFalse(old.exists())

    def test_only_the_named_size_is_made(self) -> None:
        self.assertEqual([self.out / "b/desk/01_start.png"], self.make("desk"))

    def test_a_headline_above_a_fifth_is_refused(self) -> None:
        self.design["sizes"][0].update(headline=100, lines=3)
        self.picture["layouts"]["tall"] = [["total"]]
        self.refuses("more than a fifth")

    def test_a_headline_with_too_many_lines_is_refused(self) -> None:
        self.design["sizes"][1]["lines"] = 1
        self.picture["headline"] = "All of it in one place, and then a good deal more of it than that"
        self.design["sizes"].pop(0)
        self.refuses(r"does not fit into 1 line")


if __name__ == "__main__":
    unittest.main()
