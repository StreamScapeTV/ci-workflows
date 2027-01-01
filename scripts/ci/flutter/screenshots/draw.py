#!/usr/bin/env python3
"""The shared drawing of a Flutter project (Agent State NS-55.2): draw.py TARGET OUT_DIR [ROUTE...], in its checkout.

The project has only ``tools/screenshots/app.dart``. The engine beside this file is copied to ``.dart_tool/screenshots/``
with one entry file for each device, ``flutter test`` draws them (no device or simulator), and the folder goes again.
``--supports`` prints the options of a screenshots job it can do. ``--list TARGET`` prints the app's screens of the
target as JSON ``[{route, state, devices}]`` and draws nothing: the engine asks ``app.dart`` for each device and writes
the names down; what ``flutter`` says goes to stderr. It reads SCREENSHOT_STEPS, SCREENSHOT_DEVICES and
SCREENSHOT_APPEARANCES, SCREENSHOT_DISCOVERY (set: the controls of the drawn screens are read too and
written to that file, ``scan.py``), and SCREENSHOT_FROM_INVENTORY (set: a route or step no screen has is a line ``not drawn:``, not
a failure); FLUTTER (default: flutter), SHOT_PARALLEL (devices drawn at once, default 2) and
SHOT_ACTION_SECONDS (the time of one action beside its own waiting, default 60). Every screen
that fails is a line ``FAIL <device>/<name>: <why>`` and the exit code is then not 0; the other pictures stay.
"""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))
import screenshots_names as names  # noqa: E402
from screenshots_scope import TARGET_DEVICES  # noqa: E402
sys.path.insert(0, str(HERE))
import scan  # noqa: E402

SUPPORTS = "missing routes steps devices appearances list discover"
APP = Path("tools/screenshots/app.dart")
CJK_FAMILY = "Noto Sans CJK"  # what an app names in its fontFamilyFallback; engine/devices.dart loads it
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


def run_printing(command: list, environ: dict, stream=None) -> tuple[int, bool]:
    """(exit code, whether a line says FAIL); every line is printed as it comes, to ``stream`` when given."""
    failed = False
    with subprocess.Popen(command, env=environ, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as process:
        for raw in process.stdout:
            line = raw.decode(errors="replace")
            failed = failed or line.startswith("FAIL ")
            print(line, end="", flush=True, file=stream)
    return process.returncode, failed


def read_steps(file: str) -> list:
    return json.loads(Path(file).read_text(encoding="utf-8")) if file else []


def elsewhere(steps: list, devices: list) -> set:
    """The numbers of the steps that are for none of these devices, by what they name (``isFor`` of the engine)."""
    def here(step: dict) -> bool:
        device, target = step.get("device"), step.get("target")
        return any(device in (None, own) and (target is None or own in TARGET_DEVICES.get(target, (target,)))
                   for own in devices)

    return {str(s.get("step")) for s in steps} - {str(s.get("step")) for s in steps if here(s)}


def unmet(marks: Path, devices: list, routes: list, appearances: list, steps: list) -> tuple[list, list, list]:
    """(broken runs, routes and steps no device of the run has, what a device or the run left out), from the marks the
    engine left."""
    failed = [f"{device}: the run ended before every screen was drawn" for device in devices
              if not (marks / device).exists()]
    absent, left = [], []
    numbers, other = sorted(file.name.removeprefix("asked-") for file in marks.glob("asked-*")), elsewhere(steps, devices)
    left += [f"step {name}: it is for no device of this run" for name in numbers if name in other]
    asked = [(f"step {name}", f"drew-{name}", "no screen of this run has its route") for name in numbers if name not in other]
    asked += [(route, f"route-{number}", "no screen has this route") for number, route in enumerate(routes)]
    for what, mark, why in asked:
        without = [device for device in devices if not (marks / f"{mark}@{device}").exists()]
        if len(without) == len(devices):
            absent.append(f"{what}: {why}")
        else:
            left += [f"{what} on {device}" for device in without]
    failed += [f"{route}: dark is not among the appearances of this run" for route in routes
               if route.endswith(("@dark", "-dark")) and appearances and "dark" not in appearances]
    return failed, absent, left


def written_by(config: Path, flutter: str) -> bool:
    """Whether the package config was written by the SDK of ``flutter``."""
    root = Path(flutter).resolve().parent.parent
    try:
        written = json.loads(config.read_text(encoding="utf-8"))
        version = json.loads((root / "bin/cache/flutter.version.json").read_text(encoding="utf-8"))["flutterVersion"]
        used = Path(url2pathname(urlparse(written["flutterRoot"]).path)).resolve()
        return used == root and written["flutterVersion"] == version
    except (OSError, ValueError, KeyError, TypeError):
        return False


def current(project: Path, flutter: str) -> bool:
    """Whether the packages and what is generated from them are up to date: then nothing has to touch the checkout.
    Every tracked pubspec counts, those of workspace members too."""
    config = project / ".dart_tool/package_config.json"
    if not config.is_file() or not written_by(config, flutter):
        return False
    listed = subprocess.run(["git", "ls-files", "-z", "--", "*pubspec.yaml", "*pubspec.lock", "*l10n.yaml", "*.arb"],
                            cwd=project, capture_output=True, text=True)
    if listed.returncode != 0:
        return False
    sources = [project / name for name in listed.stdout.split("\0") if name] + [project / "pubspec.lock"]
    return all(source.stat().st_mtime <= config.stat().st_mtime for source in sources if source.is_file())


def environment_of(environ) -> dict:
    """The same clock and language on every machine."""
    return {**environ, "LANG": "en_US.UTF-8", "LC_ALL": "en_US.UTF-8", "TZ": "UTC"}


def cjk_font(environ) -> str:
    """The pinned CJK font (quality-tools.tsv) for a project whose Dart code names it, so others wait for no download;
    empty when none names it or it cannot be fetched (the characters then fail their screens)."""
    files = (file for folder in ("lib", "packages") for file in Path(folder).rglob("*.dart"))
    if not any(CJK_FAMILY in file.read_text(encoding="utf-8", errors="replace") for file in files):
        return ""
    if os.name == "nt":  # else bash answers with a path of its own that Windows cannot open
        environ = {"CI_QUALITY_TOOLS_DIR": (Path.home() / ".cache/ci-quality-tools").as_posix(), **environ}
    installer = HERE.parent.parent / "quality-tools.sh"
    done = subprocess.run(["bash", installer.as_posix(), "install", "noto-cjk-font"], env=environ, capture_output=True,
                          text=True)
    if not done.stdout.strip():
        print(f"screenshots: the CJK font was not fetched: {done.stderr.strip()}", flush=True)
        return ""
    return f"{done.stdout.strip()}/noto-cjk-font"


def screen_of(step: dict) -> str:
    """The path of the pictures of a step's screen, as the engine names it."""
    path = re.sub(r"[@-]dark$", "", str(step.get("route", "")).lstrip("/"))
    if step.get("state") and "@" not in path:
        path += f"@{step['state']}"
    return f"index{path}" if not path or path.startswith("@") else path


def looks_of(dark: bool, appearances: list) -> list:
    """The appearances this call draws of a screen."""
    return appearances or ["dark" if dark else "light"]


def files_of(folder: Path, path: str, looks: list) -> list:
    """The pictures of the screen at ``path`` in these appearances."""
    return [folder / f"{path}{'@dark' if look == 'dark' else ''}.png" for look in looks]


def earlier(folder: Path, device: str, routes: list, steps: list, appearances: list) -> list:
    """The pictures an earlier run left where this one draws; a run of every screen draws all of them."""
    if not routes and not steps:
        return list(folder.rglob("*.png"))
    found = []
    for route in routes:
        dark = bool(re.search(r"[@-]dark$", route))
        path, looks = screen_of({"route": route}), looks_of(dark, appearances)
        files = files_of(folder, path, looks)
        if "@" not in path and not any(file.is_file() for file in files):
            # A route that has only pictures with a state: each of them.
            files = [file for file in (folder / path).parent.glob(f"{glob.escape(Path(path).name)}@*.png")
                     if not re.search(r"@\d+-", file.name)
                     and ("dark" if file.stem.endswith("@dark") else "light") in looks]
        found += files
    for step in steps:
        if step.get("device") not in (None, device):
            continue
        path, dark = screen_of(step), bool(re.search(r"[@-]dark$", str(step.get("route", ""))))
        shots = [a.get("name") for a in step.get("actions") or [] if a.get("do") == "shot"]
        for name in [f"{path}@{step.get('step')}-{shot}" for shot in shots] or [path]:
            found += files_of(folder, name, looks_of(dark, appearances))
    return found


def remove_earlier(out: Path, devices: list, routes: list, steps_file: str, appearances: list):
    """Before anything can fail: a run that never draws leaves no old picture where it should have drawn."""
    steps = read_steps(steps_file)
    if steps_file and not steps:
        return
    for device in devices:
        for file in earlier(out / device, device, [] if steps else routes, steps, appearances):
            file.unlink(missing_ok=True)


def run_flutter(entries: list, environment: dict, parallel: str, stream=None) -> tuple[int, bool]:
    flutter = shutil.which(environment.get("FLUTTER") or "flutter") or "flutter"
    command = [flutter, "test", "--reporter", "expanded", f"--concurrency={parallel}"]
    if current(Path("."), flutter):
        command.append("--no-pub")
    else:
        code, failed = run_printing([flutter, "pub", "get"], environment, stream)
        if code != 0:
            return code, failed
    return run_printing([*command, *entries], environment, stream)


def screens_listed(found: dict) -> list:
    """``found``: device to the paths of its screens, as the engine names them. Each screen once, with its devices."""
    screens: dict = {}
    for device, paths in found.items():
        for path in paths:
            screens.setdefault(path, []).append(device)
    listed = []
    for path, devices in screens.items():
        route, words = names.split(path)
        listed.append({"route": route, "state": "@".join(words) or None, "devices": devices})
    return listed


def list_screens(target: str, environ) -> int:
    devices = devices_of(target, {})
    if not APP.is_file():
        raise Refused(f"{target}: the project has no {APP.as_posix()}")
    with tempfile.TemporaryDirectory() as folder:
        environment = {**environment_of(environ), "SHOT_LIST": folder, "SHOT_OUT": folder}
        try:
            code, failed = run_flutter(write_engine(devices), environment, environ.get("SHOT_PARALLEL") or "2",
                                       sys.stderr)
        finally:
            shutil.rmtree(FOLDER, ignore_errors=True)
        missing = [device for device in devices if not Path(folder, device).is_file()]
        if code or failed or missing:
            print(f"FAIL the screens could not be listed: {', '.join(missing) or 'see above'}", file=sys.stderr)
            return 1
        found = {device: json.loads(Path(folder, device).read_text(encoding="utf-8")) for device in devices}
    print(json.dumps(screens_listed(found)))
    return 0


def draw(target: str, out: Path, routes: list, environ) -> int:
    devices, appearances = devices_of(target, environ), appearances_of(environ)
    if not APP.is_file():
        raise Refused(f"{target}: the project has no {APP.as_posix()}")
    steps = environ.get("SCREENSHOT_STEPS", "")
    out.mkdir(parents=True, exist_ok=True)
    remove_earlier(out, devices, routes, steps, appearances)
    discovery = environ.get("SCREENSHOT_DISCOVERY")
    with tempfile.TemporaryDirectory() as marks, tempfile.TemporaryDirectory() as read:
        environment = {**environment_of(environ), "SHOT_OUT": str(out.resolve()),
                       "SHOT_ROUTES": "" if steps else " ".join(routes), "SHOT_DONE": marks,
                       "SHOT_CJK_FONT": cjk_font(environ)}
        if discovery:
            environment["SHOT_SCAN"] = read
        try:
            code, failed = run_flutter(write_engine(devices), environment, environ.get("SHOT_PARALLEL") or "2")
        finally:
            shutil.rmtree(FOLDER, ignore_errors=True)
        missed, absent, left = unmet(Path(marks), devices, [] if steps else routes, appearances,
                                     read_steps(steps))
        if discovery:
            finished = [device for device in devices if Path(marks, device).exists()]
            scan.write(Path(discovery), Path(read), devices, finished, asked_all=not steps and not routes)
    if environ.get("SCREENSHOT_FROM_INVENTORY"):
        # Asked for by the inventory, which also holds the screens of code that is not merged yet.
        for line in absent:
            print(f"not drawn: {line}", flush=True)
    else:
        missed += absent
    if not steps and not routes:
        # Every picture of these devices was removed before the run: none now means no screen was drawn.
        missed += [f"{device}: no screen was drawn" for device in devices if not any((out / device).rglob("*.png"))]
    for line in left:
        print(f"left out: {line}", flush=True)
    for line in missed:
        print(f"FAIL {line}", flush=True)
    return 1 if code or failed or missed else 0


def main(argv: list, environ=os.environ) -> int:
    if argv == ["--supports"]:
        print(SUPPORTS)
        return 0
    listing = len(argv) == 2 and argv[0] == "--list"
    if len(argv) < 2:
        print("usage: draw.py TARGET OUT_DIR [ROUTE...]", file=sys.stderr)
        return 64
    try:
        if listing:
            return list_screens(argv[1], environ)
        return draw(argv[0], Path(argv[1]), argv[2:], environ)
    except Refused as error:
        print(f"FAIL {error}", flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
