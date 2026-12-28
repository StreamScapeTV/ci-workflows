#!/usr/bin/env python3
"""The store pictures of a project (Agent State NS-56.11): draw.py DESIGN PARTS OUT [SIZE...].

A picture is a short headline and, below it, parts of one real screen that the app drew itself. DESIGN is a JSON file:

    {"colors": {"green": {"background": "linear-gradient(#17826f, #0b5b50)", "text": "#ffffff"}},
     "sizes": [{"name": "phone", "folder": "android/phone", "parts": "android", "layout": "tall",
                "width": 1080, "height": 1920, "headline": 116, "lines": 2}],
     "pictures": [{"name": "01_accounts", "headline": "All your money in one place", "screen": "accounts",
                   "colors": "green", "layouts": {"tall": [["total", "banks"]]}}]}

``headline`` of a size is the height of its letters in pixels, ``lines`` how many lines it may take. A layout is a list
of columns beside each other, each a list of parts from top to bottom; or ``{"sheet": "page"}``, one part from edge to
edge that ends at the bottom of the picture. Columns that are a little too high get narrower. The part ``total`` lies in
``PARTS/<parts of the size>/<screen>/total.png``. The pictures go to ``OUT/<folder>/<name>.png`` and replace the PNG
files there, only when every one of them could be made. Without a SIZE it makes all.

It draws with the headless Chromium of Playwright (``npx playwright install --only-shell chromium``), never with an
installed browser, and with the font beside this file, so every machine makes the same picture.
"""
from __future__ import annotations

import base64
import html
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
FONT = HERE / "inter-latin-700-normal.woff2"
LINE = 1.06
SHARE = 5  # The headline takes at most this part of the height (Google Play).
# Of the shorter side of the picture.
MARGIN, SMALLEST_GAP, LARGEST_GAP = 0.06, 0.035, 0.075
SHRINK = 0.75  # Columns that are too high get narrower, but not more than this.
RADIUS = 0.085  # Of the width of a column, but at most this part of the height:
LARGEST_RADIUS = 0.035


class Refused(Exception):
    """What is wrong with the design, in words for its author."""


def png_header(path: Path) -> tuple[int, int, int]:
    """Width, height and colour type."""
    data = path.read_bytes()[:26]
    if len(data) < 26 or data[:8] != b"\x89PNG\r\n\x1a\n":
        raise Refused(f"{path} is not a PNG")
    width, height = struct.unpack(">II", data[16:24])
    return width, height, data[25]


def browser() -> str:
    folders = [os.environ.get("PLAYWRIGHT_BROWSERS_PATH"), Path.home() / "Library/Caches/ms-playwright",
               Path.home() / ".cache/ms-playwright"]
    for folder in filter(None, folders):
        found = [path for path in Path(folder).glob("chromium_headless_shell-*/*/*")
                 if path.name in ("chrome-headless-shell", "headless_shell")]
        if found:
            return str(max(found, key=lambda path: int(path.parts[-3].rsplit("-", 1)[1])))
    raise Refused("The Chromium of Playwright is missing: npx playwright install --only-shell chromium")


def run_browser(url: str, size: dict, *options: str) -> str:
    done = subprocess.run(
        [browser(), "--headless", "--no-sandbox", "--hide-scrollbars", "--force-device-scale-factor=1",
         "--force-color-profile=srgb",
         f"--window-size={size['width']},{size['height']}", *options, url],
        capture_output=True, text=True, timeout=120)
    if done.returncode:
        raise Refused(f"Chromium failed: {done.stderr.strip()[-400:]}")
    return done.stdout


def scaled(part: Path, width: int, where: str) -> int:
    """The height of a part that is made this wide."""
    drawn = png_header(part)
    if drawn[0] < width:
        raise Refused(f"{where}: {part} is {drawn[0]} pixels wide and would be enlarged to {width}")
    return round(drawn[1] * width / drawn[0])


def place(size: dict, layout: list[list[Path]] | Path, where: str) -> list[tuple[Path, int, int, int, int]]:
    """Each part with its left, top, width and height."""
    width, height = size["width"], size["height"]
    side = min(width, height)
    margin = round(side * MARGIN)
    top = round(margin * 2.2 + size["headline"] * LINE * size["lines"])
    if isinstance(layout, Path):
        sheet = scaled(layout, width, where)
        if height - sheet < top:
            raise Refused(f"{where}: the sheet is {top - height + sheet} pixels too high")
        return [(layout, 0, height - sheet, width, sheet)]
    room = height - top - margin
    between = round(side * MARGIN * 0.75)
    widest = (width - 2 * margin - between * (len(layout) - 1)) // len(layout)
    column = widest
    for parts in layout:
        free = room - (len(parts) - 1) * side * SMALLEST_GAP
        column = min(column, int(free / sum(scaled(part, widest, where) / widest for part in parts)))
    if column < widest * SHRINK:
        raise Refused(f"{where}: the parts are too high, they would be {column} pixels wide instead of {widest}")
    left = (width - column * len(layout) - between * (len(layout) - 1)) // 2
    placed = []
    heights = [[scaled(part, column, where) for part in parts] for parts in layout]
    gap = min([side * LARGEST_GAP] + [(room - sum(one)) / (len(one) - 1) for one in heights if len(one) > 1])
    # The columns start at the same height, the highest one in the middle of the room.
    first = top + (room - max(sum(one) + gap * (len(one) - 1) for one in heights)) / 2
    for index, parts in enumerate(layout):
        y = first
        for part, part_height in zip(parts, heights[index]):
            placed.append((part, left + index * (column + between), round(y), column, part_height))
            y += part_height + gap
    return placed


def page(size: dict, picture: dict, colors: dict, layout: list[list[Path]] | Path, where: str) -> str:
    side = min(size["width"], size["height"])
    margin = round(side * MARGIN)
    def radius(w: int) -> int:
        return round(min(w * RADIUS, size["height"] * LARGEST_RADIUS))

    cards = "".join(
        f'<img src="{html.escape(part.resolve().as_uri())}" style="left:{x}px;top:{y}px;width:{w}px;height:{h}px;'
        f'border-radius:{radius(w)}px{"" if x else f" {radius(w)}px 0 0"}">'
        for part, x, y, w, h in place(size, layout, where))
    font = base64.b64encode(FONT.read_bytes()).decode()
    return f"""<!doctype html><meta charset="utf-8"><style>
*{{margin:0;box-sizing:border-box}}
body{{width:{size['width']}px;height:{size['height']}px;overflow:hidden;position:relative;
background:{colors['background']};color:{colors['text']}}}
h1{{position:absolute;left:{margin}px;top:{round(margin * 1.2)}px;width:{size['width'] - 2 * margin}px;
font:700 {size['headline']}px/{LINE} Headline;letter-spacing:-.03em;text-wrap:balance}}
img{{position:absolute;display:block;box-shadow:0 {round(side * .025)}px {round(side * .06)}px rgba(3,40,34,.26)}}
</style><h1>{html.escape(picture['headline'])}</h1>{cards}<script>
// Read from bytes, a font is there at once; from an address it can come after the picture was taken.
const font = new FontFace('Headline', Uint8Array.from(atob('{font}'), (one) => one.charCodeAt(0)), {{weight: '700'}});
document.fonts.add(font);
addEventListener('load', () => {{
  if (font.status !== 'loaded' || [...document.images].some((one) => !one.naturalWidth)) return;
  const line = document.querySelector('h1');
  document.body.dataset.headline = Math.ceil(line.getBoundingClientRect().height);
  document.body.dataset.wide = Math.max(0, line.scrollWidth - line.clientWidth);
}});</script>"""


def make(size: dict, picture: dict, colors: dict, parts: Path, out: Path) -> Path:
    where = f"{picture['name']} at {size['name']}"
    layout = picture["layouts"].get(size["layout"])
    if not layout or not all(layout):
        raise Refused(f"{where}: there is no layout {size['layout']}")
    strange = re.sub(r"[\x20-\x7e\xa0-\xac\xae-\xff‘’‚“”„–—…]", "", picture["headline"])
    if strange or not picture["headline"].strip():
        raise Refused(f"{where}: the headline is empty or has letters the font lacks: {strange!r}")
    screen = parts / size["parts"] / picture["screen"]
    if not screen.is_dir():
        raise Refused(f"{where}: the app drew no screen {picture['screen']}")

    def drawn(part: str) -> Path:
        file = screen / f"{part}.png"
        if not file.is_file():
            raise Refused(f"{where}: the screen {picture['screen']} has no part {part}")
        return file

    files = (drawn(layout["sheet"]) if isinstance(layout, dict)
             else [[drawn(part) for part in column] for column in layout])
    target = out / size["folder"] / f"{picture['name']}.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    source = target.with_suffix(".html")
    source.write_text(page(size, picture, colors, files, where), encoding="utf-8")
    seen = re.search(r'<body[^>]*data-headline="(\d+)"[^>]*data-wide="(\d+)"',
                     run_browser(source.as_uri(), size, "--dump-dom"))
    if not seen:
        raise Refused(f"{where}: Chromium could not load the font or a part")
    if int(seen[1]) * SHARE > size["height"]:
        raise Refused(f"{where}: the headline is {seen[1]} of {size['height']} pixels high, more than a fifth")
    if int(seen[2]) or int(seen[1]) > size["headline"] * LINE * size["lines"] + 2:
        raise Refused(f"{where}: the headline does not fit into {size['lines']} line(s)")
    run_browser(source.as_uri(), size, f"--screenshot={target}")
    source.unlink()
    check(target, size, where)
    return target


def check(target: Path, size: dict, where: str) -> None:
    """The stores take the exact size only, without transparency."""
    width, height, color_type = png_header(target)
    if (width, height) != (size["width"], size["height"]):
        raise Refused(f"{where}: the picture is {width} x {height}, not {size['width']} x {size['height']}")
    if color_type != 2:
        raise Refused(f"{where}: the picture is not a PNG without transparency")


def draw(design: dict, parts: Path, out: Path, only: list[str]) -> list[Path]:
    unknown = set(only) - {size["name"] for size in design["sizes"]}
    if unknown:
        raise Refused(f"The design has no size {', '.join(sorted(unknown))}")
    sizes = [size for size in design["sizes"] if not only or size["name"] in only]
    with tempfile.TemporaryDirectory() as scratch:
        jobs = [(size, picture, design["colors"][picture["colors"]], parts, Path(scratch))
                for size in sizes for picture in design["pictures"]]
        with ThreadPoolExecutor(4) as pool:
            made = list(pool.map(lambda job: make(*job), jobs))
        for folder in {out / size["folder"] for size in sizes}:
            folder.mkdir(parents=True, exist_ok=True)
            for old in folder.glob("*.png"):
                old.unlink()
        finished = [out / file.relative_to(scratch) for file in made]
        for file, target in zip(made, finished):
            target.write_bytes(file.read_bytes())
    return finished


def main(arguments: list[str]) -> int:
    if len(arguments) < 3:
        sys.exit("usage: draw.py DESIGN PARTS OUT [SIZE...]")
    design, parts, out, *only = arguments
    try:
        finished = draw(json.loads(Path(design).read_text(encoding="utf-8")), Path(parts), Path(out), only)
    except KeyError as missing:
        print(f"store pictures: the design lacks {missing}", file=sys.stderr)
        return 1
    except Refused as refused:
        print(f"store pictures: {refused}", file=sys.stderr)
        return 1
    print(f"{len(finished)} store pictures: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
