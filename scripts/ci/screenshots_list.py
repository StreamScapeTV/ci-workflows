"""The app's own screens (Agent State NS-55.2 ``--list``) and the numbers of them in the job's report (NS-55.13
``screens``).

``<script> --list TARGET`` prints ``[{"route": "/things/[id]", "state": null, "devices": ["iphone"]}]``: every screen
of the target with the devices it exists on. It draws nothing.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import screenshots_names as names
import screenshots_scope as scope

APPEARANCES = ("light", "dark")
# A script that has to start the app's own code to list its screens builds it first.
SECONDS = 1800


def screen_of(item) -> dict | None:
    """One entry of the list, or None when it cannot be a screen. Several states of one screen are joined by "@"."""
    if not isinstance(item, dict):
        return None
    route, state, devices = item.get("route"), item.get("state") or None, item.get("devices")
    if not isinstance(route, str) or not names.ROUTE.fullmatch(route) or len(route.encode()) > names.MAX_ROUTE:
        return None
    if state is not None and not (isinstance(state, str) and all(names.STATE.fullmatch(p) for p in state.split("@"))):
        return None
    if not isinstance(devices, list) or not all(d in names.DEVICES for d in devices):
        return None
    return {"route": route, "state": state, "devices": devices}


def read(drawing: list, target: str, environ: dict) -> list:
    """The screens the script lists for the target; ``environ`` is the one the project's code gets, without a key."""
    what = f"{Path(drawing[-1]).name} --list {target}"
    done = subprocess.run([*drawing, "--list", target], env=environ, stdout=subprocess.PIPE, timeout=SECONDS)
    if done.returncode != 0:
        raise scope.Refused(f"{what} failed with exit {done.returncode}")
    try:
        listed = json.loads(done.stdout)
    except ValueError:
        listed = None
    if not isinstance(listed, list):
        raise scope.Refused(f"{what} did not print a JSON list")
    screens = [screen_of(item) for item in listed]
    if None in screens:
        raise scope.Refused(f"{what}: not a screen: {json.dumps(listed[screens.index(None)])[:200]}")
    return screens


def numbers(job: scope.Job, indexes: dict) -> dict:
    """For each device of the job: how many screens the app lists and how many of them have no picture, by appearance.
    ``indexes``: device to the entries of its index."""
    found = {}
    for device in job.devices or []:
        screens = {scope.place_of(s["route"], s["state"]) for s in job.listed if device in s["devices"]}
        present = scope.facts_of(indexes.get(device, {}))
        found[device] = {"total": len(screens), **{look: {"missing": sum(
            not scope.has_page(present, place, look) for place in screens)} for look in APPEARANCES}}
    return found
