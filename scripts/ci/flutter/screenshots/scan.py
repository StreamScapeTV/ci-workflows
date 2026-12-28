"""What the engine read on the screens (``engine/scan.dart``), written as the file SCREENSHOT_DISCOVERY of a scan (Agent
State NS-55.12).

A control is known by its semantics identifier, else by the test key the steps of a walkthrough find it by, never by its
text or place. One without either, or with one that cannot be stored, is not listed: each route says how many there are
in ``unnamed``, summed over its states, and the log says why they have no name.

A list longer than the engine scrolls is read up to there and counted in ``cut``; the scan is kept all the same. A scan
that is not complete says ``why``, which may name routes: it goes into the report alone, never into a log.
"""
from __future__ import annotations

import collections
import json
import re
from pathlib import Path

from screenshots_capture import CONTROL, short

# Navigation, open and close by identifier, the names a native app's scan knows too. With what the engine marks (the
# navigation bars, back, close and tabs) it is what a scan may tap; every other control is "not_safe". Nothing is tapped.
SAFE = re.compile(r"sidenav\.(home|more|scrim|recent\.all|row\..*|group\..*)")
SIDE_NAV = re.compile(r"sidenav\..*")


def screen_of(route: str, state: str, positions: list) -> tuple[list, list, dict]:
    """(controls, unreached, counts) of one screen; ``positions``: the controls on screen at each scroll position.

    The side navigation and the tab bar are of Home alone. A scroll position is a state of its own only when controls
    appear there that the screen did not have before."""
    controls, unreached, seen, unnamed, new_positions = [], [], set(), {}, 0
    for number, position in enumerate(positions):
        named = []
        for found in position:
            side = found["navigation"] or SIDE_NAV.fullmatch(found["id"])
            if route != "/" and side:
                continue
            if not CONTROL.fullmatch(found["id"]):
                # The same node after a scroll is the same control. For counting alone, never a name.
                unnamed[found["node"]] = "bad_id" if found["id"] else "label_only" if found["label"] else "no_name"
            elif found["id"] not in seen:
                seen.add(found["id"])
                named.append(found)
        if named and number:
            new_positions += 1
        at = "-".join(part for part in (state, f"scroll-{new_positions}" if number else "") if part)
        for found in named:
            controls.append({"control": found["id"], "state": at, "kind": "ui"})
            why = None if found["enabled"] else "disabled"
            if not why and not (found["navigation"] or found["safe"] or SAFE.fullmatch(found["id"])):
                why = "not_safe"
            if why:
                unreached.append({"control": found["id"], "why": why})
    counts = {"named": len(seen), "label_only": 0, "no_name": 0, "bad_id": 0}
    for why in unnamed.values():
        counts[why] += 1
    return controls, unreached, counts


def described(counts) -> str:
    return ("%(named)d named, %(label_only)d with a label alone, %(no_name)d without a name, "
            "%(bad_id)d with an identifier that cannot be stored" % counts)


def route_name(path: str) -> str:
    return "/" if path == "index" else f"/{path}"


def device_of(screens: list) -> tuple[list, dict]:
    """(the routes of one device, {path: counts}); ``screens``: what the engine wrote, by the path of each picture."""
    routes, counts = {}, {}
    for screen in screens:
        path, _, state = screen["path"].partition("@")
        name = route_name(path)
        controls, unreached, counted = screen_of(name, state.replace("@", "-"), screen["positions"])
        route = routes.setdefault(name, {"route": name, "controls": [], "unreached": [], "unnamed": 0})
        if screen.get("title") and "title" not in route:
            route["title"] = screen["title"]
        route["controls"] += [c for c in controls if c not in route["controls"]]
        route["unreached"] += [u for u in unreached if u not in route["unreached"]]
        route["unnamed"] += counted["label_only"] + counted["no_name"] + counted["bad_id"]
        counts[screen["path"]] = counted
    return list(routes.values()), counts


def write(file: Path, folder: Path, devices: list, finished: list, asked_all: bool) -> None:
    """The file of the devices the engine left in ``folder``. ``complete`` only when the whole app was asked for
    (``asked_all``), the device's run finished and every screen was drawn and read; a cut list does not count."""
    document = {"devices": {}}
    for device in devices:
        try:
            read = json.loads((folder / device).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            read = {"failed": [], "screens": []}
        routes, counts = device_of(read["screens"])
        why = [] if device in finished else ["the run did not finish"]
        if read["failed"]:
            why.append("screens failed: " + ", ".join(route_name(path) for path in read["failed"]))
        if not asked_all:
            why.append("not every screen was asked for")
        if not routes and not why:
            why.append("no screen was read")
        cut = sum(1 for screen in read["screens"] if screen.get("cut"))
        document["devices"][device] = {"complete": not why, "routes": routes, **({"cut": cut} if cut else {}),
                                       **({"why": short("; ".join(why))} if why else {})}
        total = collections.Counter(named=0, label_only=0, no_name=0, bad_id=0)
        for path, counted in counts.items():
            total.update(counted)
            print(f"scan {device} {path}: {described(counted)}")
        print(f"scan {device}: {len(counts)} screens: {described(total)}", flush=True)
    file.write_text(json.dumps(document), encoding="utf-8")
