#!/usr/bin/env python3
"""The shared drawing of a Flutter project (Agent State NS-55.2): draw.py TARGET OUT_DIR [ROUTE...], in its checkout.

The project has only ``tools/screenshots/app.dart``. The engine beside this file is copied to ``.dart_tool/screenshots/``
with one entry file for each device, ``flutter test`` draws them (no device or simulator), and the folder goes again.
``--supports`` prints the options of a screenshots job it can do. It reads SCREENSHOT_STEPS, SCREENSHOT_DEVICES and
SCREENSHOT_APPEARANCES; FLUTTER (default: flutter) and SHOT_PARALLEL (devices drawn at once, default 2). Every screen
that fails is a line ``FAIL <device>/<name>: <why>`` and the exit code is then not 0; the other pictures stay.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))
from screenshots_scope import TARGET_DEVICES  # noqa: E402

SUPPORTS = "missing routes steps devices appearances"
APP = Path("tools/screenshots/app.dart")
FOLDER = Path(".dart_tool/screenshots")
ENTRY = """// @dart=3.10
import '../../tools/screenshots/app.dart' as app;
import 'engine.dart';

void main() => drawDevice('{device}',
    screens: app.screens, open: app.open, close: app.close);
"""


class Refused(Exception):
    """Something asked for cannot be drawn; it is never replaced by something else."""


def devices_of(target: str, environ) -> list:
    """The devices of the target, or those of them that are asked for. ``web`` cannot be drawn by ``flutter test``."""
    own = TARGET_DEVICES.get(target) if target != "web" else None
    if not own:
        raise Refused(f"{target}: there is no drawing for this target")
    wanted = environ.get("SCREENSHOT_DEVICES", "").split()
    for device in wanted:
        if device not in own:
            raise Refused(f"{device}: the target {target} has no such device")
    return wanted or list(own)


def appearances_of(environ) -> list:
    named = environ.get("SCREENSHOT_APPEARANCES", "").split()
    for appearance in named:
        if appearance not in ("light", "dark"):
            raise Refused(f'appearance: there is no appearance "{appearance}"')
    return named


def write_engine(devices: list) -> list:
    """The engine and one entry for each device, in the project; the entries."""
    shutil.rmtree(FOLDER, ignore_errors=True)
    shutil.copytree(HERE / "engine", FOLDER)
    entries = []
    for device in devices:
        entry = FOLDER / f"{device.replace('-', '_')}_test.dart"
        entry.write_text(ENTRY.format(device=device), encoding="utf-8")
        entries.append(entry.as_posix())
    return entries


def run_printing(command: list, environ: dict) -> tuple[int, bool]:
    """(exit code, whether a line says FAIL); every line is printed as it comes."""
    failed = False
    with subprocess.Popen(command, env=environ, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as process:
        for raw in process.stdout:
            line = raw.decode(errors="replace")
            failed = failed or line.startswith("FAIL ")
            print(line, end="", flush=True)
    return process.returncode, failed


def unmet(marks: Path, devices: list, routes: list, appearances: list) -> list:
    """What was asked for and did not happen, from the marks the engine left."""
    lines = [f"{device}: the run ended before every screen was drawn" for device in devices
             if not (marks / device).exists()]
    for asked in sorted(marks.glob("asked-*")):
        step = asked.name.removeprefix("asked-")
        if not (marks / f"drew-{step}").exists():
            lines.append(f"step {step}: no screen of this target has its route")
    for number, route in enumerate(routes):
        if route.endswith(("@dark", "-dark")) and appearances and "dark" not in appearances:
            lines.append(f"{route}: dark is not among the appearances of this run")
        if not (marks / f"route-{number}").exists():
            lines.append(f"{route}: no screen has this route")
    return lines


def draw(target: str, out: Path, routes: list, environ) -> int:
    devices, appearances = devices_of(target, environ), appearances_of(environ)
    if not APP.is_file():
        raise Refused(f"{target}: the project has no {APP.as_posix()}")
    steps = environ.get("SCREENSHOT_STEPS", "")
    out.mkdir(parents=True, exist_ok=True)
    flutter = shutil.which(environ.get("FLUTTER") or "flutter") or "flutter"
    with tempfile.TemporaryDirectory() as marks:
        environment = {**environ, "SHOT_OUT": str(out.resolve()), "SHOT_ROUTES": "" if steps else " ".join(routes),
                       "SHOT_DONE": marks}
        try:
            entries = write_engine(devices)
            code, failed = run_printing([flutter, "pub", "get"], environment)
            if code == 0:
                code, failed = run_printing(
                    [flutter, "test", "--reporter", "expanded", f"--concurrency={environ.get('SHOT_PARALLEL') or 2}",
                     *entries], environment)
        finally:
            shutil.rmtree(FOLDER, ignore_errors=True)
        missed = unmet(Path(marks), devices, [] if steps else routes, appearances)
    for line in missed:
        print(f"FAIL {line}", flush=True)
    return 1 if code or failed or missed else 0


def main(argv: list, environ=os.environ) -> int:
    if argv == ["--supports"]:
        print(SUPPORTS)
        return 0
    if len(argv) < 2:
        print("usage: draw.py TARGET OUT_DIR [ROUTE...]", file=sys.stderr)
        return 64
    try:
        return draw(argv[0], Path(argv[1]), argv[2:], environ)
    except Refused as error:
        print(f"FAIL {error}", flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
