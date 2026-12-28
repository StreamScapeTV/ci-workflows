#!/usr/bin/env python3
"""The screenshots stage (Agent State NS-55): screenshots_job.py TARGET [DRAWING], in the project's checkout.

One read of Agent State, the list of the app's own screens, the runs of the drawing script that the job's options name,
the upload of the pictures, one report. The drawing script is DRAWING (the shared one of the kind) when the project has tools/screenshots/app.dart, else
the project's tools/screenshots.sh. The keys of Agent State and of the bucket are for this process alone: the drawing
script and all it starts, the project's code too, get none of them. Exit 78 without a drawing script.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import screenshots_capture as capture  # noqa: E402
import screenshots_list as applist  # noqa: E402
import screenshots_scope as scope  # noqa: E402
import screenshots_upload as upload  # noqa: E402
from screenshots_state import State, StateError  # noqa: E402
from screenshots_unfinished import Unfinished  # noqa: E402

SCRIPT = "tools/screenshots.sh"
# What a project of the shared drawing has instead (NS-55.2).
APP = "tools/screenshots/app.dart"
# Never in the environment of the project's code (NS-55.5, NS-55.13); the report of the stage is this process's too.
KEPT = ("S3_ENDPOINT", "S3_BUCKET", "S3_REGION", "S3_GITHUB_TRANSPORT_ACCESS_KEY", "S3_GITHUB_TRANSPORT_SECRET_KEY",
        "AGENT_STATE_URL", "AGENT_STATE_KEY", "CI_REPORT_FILE", "CI_REPORT_TOOL")
INPUTS = ("SCREENSHOT_STEPS", "SCREENSHOT_DEVICES", "SCREENSHOT_APPEARANCES", "SCREENSHOT_DISCOVERY",
          "SCREENSHOT_FROM_INVENTORY")


def note(message: str) -> None:
    """One line of the job's result."""
    program = Path(__file__).with_name("report_lines.py")
    subprocess.run([sys.executable, str(program), "line", "error", "--rule", "screenshots", message], check=False)


def drawing_of(shared: str) -> list | None:
    """The command that draws; None: the project has nothing to draw with."""
    if shared and Path(APP).is_file():
        return [sys.executable, shared]
    if not os.access(SCRIPT, os.X_OK):
        return None
    # Windows does not run a script by its first line.
    return ["bash", SCRIPT] if os.name == "nt" else [f"./{SCRIPT}"]


def project_environ(environ, extra: dict) -> dict:
    kept = {k: v for k, v in environ.items() if k not in KEPT and k not in INPUTS}
    return {**kept, **extra}


def supported(drawing: list, environ) -> set:
    """What `--supports` prints. A script that does not name it is not asked: it would draw."""
    if "--supports" not in Path(drawing[-1]).read_text(encoding="utf-8", errors="replace"):
        return set(scope.BASE)
    done = subprocess.run([*drawing, "--supports"], env=project_environ(environ, {}), capture_output=True,
                          text=True, timeout=300)
    if done.returncode != 0:
        raise scope.Refused(f"{Path(drawing[-1]).name} --supports failed with exit {done.returncode}")
    return set(done.stdout.split())


def draw_once(drawing: list, job, call, out: Path, number: int, discovery: Path | None,
              environ) -> tuple[int, list, int]:
    """One run of the script: its exit code, its FAIL lines and how many of them are only about unfinished steps, which
    are printed as ``not drawn:`` (NS-55.11)."""
    extra = {"SCREENSHOT_FROM_INVENTORY": "1"} if job.from_inventory() else {}
    if call.steps is not None:
        steps = out.parent / f"screenshot-steps-{number}.json"
        steps.write_text(json.dumps(call.steps), encoding="utf-8")
        extra["SCREENSHOT_STEPS"] = str(steps)
    if call.devices is not None:
        extra["SCREENSHOT_DEVICES"] = " ".join(call.devices)
    if call.appearances is not None:
        extra["SCREENSHOT_APPEARANCES"] = " ".join(call.appearances)
    if discovery is not None:
        extra["SCREENSHOT_DISCOVERY"] = str(discovery)
    failures, spared, unfinished = [], 0, Unfinished(job)
    sys.stdout.flush()
    with subprocess.Popen([*drawing, job.target, str(out), *call.routes], env=project_environ(environ, extra),
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as process:
        for raw in process.stdout:
            line = raw.decode(errors="replace")
            failure = line[len("FAIL "):].rstrip("\r\n") if line.startswith("FAIL ") else None
            instead = unfinished.lines(failure) if failure is not None else []
            if instead:
                spared += 1
                print(*instead, sep="\n", flush=True)
                continue
            print(line, end="", flush=True)
            if failure is not None:
                failures.append(failure)
    # Exit 1 says "some screens failed"; any other code is a broken run whatever was said before it.
    code = 0 if process.returncode == 1 and spared and not failures else process.returncode
    return code, failures, spared


def drawn_files(out: Path) -> dict:
    return {folder.name: [f.relative_to(folder).as_posix() for f in folder.rglob("*.png")]
            for folder in out.iterdir() if folder.is_dir()}


def not_kept(value: dict, why: str) -> None:
    """The scan of this device is not a whole one; the first reason given stays."""
    value["complete"] = False
    value.setdefault("why", why)


def draw(drawing: list, job, calls: list, out: Path, environ) -> tuple[bool, dict]:
    """Every call; (all passed, what the scans found by device). The scan goes with the tour, else with every call."""
    tours = [c for c in calls if c.steps is None]
    passed, found, problems = True, {}, []
    for number, call in enumerate(calls):
        if job.scope == "full" and call.steps is not None and tours:
            call = scope.after_tour(job, call, drawn_files(out))
            if call is None:
                continue
        discovery = None
        if job.discover and (call in tours or not tours):
            discovery = out.parent / f"screenshot-discovery-{number}.json"
            discovery.unlink(missing_ok=True)
        code, failures, spared = draw_once(drawing, job, call, out, number, discovery, environ)
        passed = passed and code == 0
        for failure in failures:
            note(failure)
        if discovery is not None:
            scanned = capture.read_discovery(discovery, job.devices, problems)
            if spared:  # a screen that was not opened makes the scan no whole one
                for value in scanned.values():
                    not_kept(value, "a screen of an unfinished step was not drawn")
            capture.merge(found, scanned)
    for problem in problems:
        print(f"screenshots: discovery: {problem}")
        note(f"discovery: {problem}")
    # A device the job asked for and no run said anything about.
    for device in (job.devices or []) if job.discover else []:
        found.setdefault(device, {"complete": False, "routes": [], "why": "the run did not finish"})
    for value in found.values():
        if not passed:
            not_kept(value, "the drawing run failed")
        elif problems:
            not_kept(value, "part of what the scan found could not be stored")
        elif not value["complete"]:
            not_kept(value, "the drawing script did not say why")
    return passed and not problems, found


def index_reader(bucket, project: str, issue: str):
    def read(device: str) -> dict:
        current, previous = upload.folders(project, device, issue)
        return upload.Folder(bucket, current, previous, {}, "", "").read()[0]["pictures"]
    return read


def upload_pictures(job, out: Path, project: str, commit: str, issue: str, whole: bool, environ) -> tuple[bool, list]:
    """(everything uploaded, the pictures that were). A failed upload is named."""
    done = upload.Uploaded()
    try:
        upload.upload(out, project, commit, whole, environ, issue, steps=scope.naming_steps(job),
                      devices=job.devices, appearances=job.appearances, done=done, held=Unfinished(job).holds)
    except upload.UploadError as error:
        for failure in done.failed:
            note(f"upload {failure}")
        print(f"screenshots upload failed: {error}", file=sys.stderr)
        if not done.failed:
            note(f"upload: {error}")
        return False, done.pictures
    return True, done.pictures


def counted(job, project: str, commit: str, supports: set, environ) -> tuple[dict | None, dict | None]:
    """(``stock``, ``screens``) of the report, both from one read of the index files after the upload."""
    bucket = upload.Bucket(environ)
    indexes = upload.newest(bucket, project)
    if indexes is None:
        return None, None
    stock = upload.stock(bucket, project, indexes)
    if job.listed is None:
        return stock, None
    return stock, {"commit": commit, "at": stock["at"], "supports": sorted(supports),
                   "devices": applist.numbers(job, indexes)}


def report(state: State, commit: str, found: dict, pictures: list, stock: dict | None, screens: dict | None) -> None:
    reply = state.report(capture.result(commit, upload.commit_time(commit), found, pictures, stock, screens))
    print(f"screenshots: reported {reply.get('pictures')} pictures, {reply.get('routes_added')} new routes, "
          f"{reply.get('steps_added')} new steps, {reply.get('unreached')} controls not reached")


def options_of(environ) -> dict:
    try:
        options = json.loads(environ.get("CI_OPTIONS_JSON") or "{}")
        return dict(options)
    except (ValueError, TypeError):
        raise scope.Refused("CI_OPTIONS_JSON cannot be read") from None


def read_job(drawing: list, target: str, environ) -> tuple:
    """The one read, the job it describes and what the script supports, refused before anything runs when the project
    cannot do it. The app's own screens are listed for a job that reports the integration branch."""
    state = State.from_env(environ)
    inventory = state.inventory() if state else None
    job = scope.Job(options_of(environ), target, environ.get("CI_TEST_SELECTORS", "").split(), inventory)
    needed = job.needs()
    supports = supported(drawing, environ) if needed or state else set()
    if unsupported := needed - supports:
        name = Path(drawing[-1]).name
        raise scope.Refused(f"{name} does not support: {', '.join(sorted(unsupported))} (see `{name} --supports`)")
    if state and "list" in supports and not job.empty() and "screenshot_issue" not in job.options:
        job.listed = applist.read(drawing, target, project_environ(environ, {}))
    return state, job, supports


def run(drawing: list, target: str, environ) -> int:
    state, job, supports = read_job(drawing, target, environ)
    text = environ.get("CI_OPTIONS_JSON", "")
    project = job.inventory["project"] if job.inventory else upload.project_name("", text)
    issue, commit = upload.issue_key("", text), upload.git("rev-parse", "HEAD")
    # A bucket that takes no picture is known now, not after half an hour of drawing.
    upload.check(project, environ)
    out = Path(environ["CI_OUT"]) / "screenshots"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    calls = scope.plan(job, index_reader(upload.Bucket(environ), project, issue))
    # A scan opens the screens even when no picture is wanted; the pictures of that run are not uploaded.
    scan_only = not calls and job.discover and not job.empty()
    if not calls:
        print("screenshots: nothing to draw")
    if scan_only:
        calls = [scope.Call(devices=job.devices, appearances=job.appearances)]
    passed, found = draw(drawing, job, calls, out, environ)
    pictures = []
    if calls and not scan_only:
        # A whole run that drew everything also moves away the pictures of screens that are gone.
        whole = job.scope == "full" and passed
        uploaded, pictures = upload_pictures(job, out, project, commit, issue, whole, environ)
        passed = passed and uploaded
    if state:
        report(state, commit, found, pictures, *counted(job, project, commit, supports, environ))
    # Never silent (NS-55.12). The run page is public: the device and a number alone, the reason is in the report.
    for device, value in found.items():
        if not value["complete"]:
            line = f"the scan of {device} was not kept ({len(value['routes'])} screens read)"
            print(f"screenshots: {line}")
            note(line)
            passed = False
    return 0 if passed else 1


def main(argv: list, environ=os.environ) -> int:
    target = environ.get("CI_PRODUCT_TARGET") or argv[0]
    drawing = drawing_of(argv[1] if len(argv) > 1 else "")
    if drawing is None:
        print(f"the project has no executable {SCRIPT}" + (f" and no {APP}" if len(argv) > 1 else ""))
        return 78
    try:
        return run(drawing, target, environ)
    except upload.UploadError as error:
        print(f"screenshots upload failed: {error}", file=sys.stderr)
        note(f"upload: {error}")
    except (StateError, scope.Refused) as error:
        print(f"screenshots failed: {error}", file=sys.stderr)
        note(str(error))
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
