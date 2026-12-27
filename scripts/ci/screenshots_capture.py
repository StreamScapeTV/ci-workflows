"""What a scan found (Agent State NS-55.12) and the one report of a job (NS-55.13).

The project's script writes the file SCREENSHOT_DISCOVERY names:
``{"devices": {"<device>": {"complete": true, "routes": [{"route", "title", "controls": [{"control", "state", "kind"}],
"unreached": [{"control", "why"}], "unnamed"}]}}}``. ``unnamed``, how many controls of the route have no name, is 0
when left out. An entry Agent State cannot store is left out and named; one of them would refuse the whole report.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import screenshots_names as names

CONTROL = re.compile(r"[A-Za-z0-9_.-]{1,128}")
STATE = re.compile(r"[A-Za-z0-9_-]{0,64}")
WHY = ("hidden", "disabled", "needs_permission", "not_safe", "not_reached")
MAX_TITLE = 512


def controls_of(listed, where: str, problems: list) -> list:
    found = []
    for item in listed:
        control, state, kind = item.get("control"), item.get("state") or "", item.get("kind")
        if (not isinstance(control, str) or not CONTROL.fullmatch(control) or not STATE.fullmatch(str(state))
                or state in ("light", "dark") or kind not in (None, "ui", "feature")):
            problems.append(f"{where}: not a control: {control!r}")
            continue
        found.append({"control": control, "state": state, **({"kind": kind} if kind else {})})
    return found


def unreached_of(listed, where: str, problems: list) -> list:
    found = []
    for item in listed:
        control, why = item.get("control"), item.get("why")
        if not isinstance(control, str) or not CONTROL.fullmatch(control) or why not in WHY:
            problems.append(f"{where}: not an unreached control: {control!r} ({why!r}); why is one of {', '.join(WHY)}")
            continue
        found.append({"control": control, "why": why})
    return found


def unnamed_of(item: dict, where: str, problems: list) -> dict:
    """The key only when the script gave it: an Agent State without the field takes the report all the same."""
    if "unnamed" not in item:
        return {}
    count = item["unnamed"]
    if type(count) is not int or count < 0:
        problems.append(f"{where}: unnamed is not a whole number of 0 or more: {count!r}")
        return {}
    return {"unnamed": count}


def route_of(item: dict, device: str, problems: list) -> dict | None:
    route = item.get("route")
    if not isinstance(route, str) or not names.ROUTE.fullmatch(route) or len(route.encode()) > names.MAX_ROUTE:
        problems.append(f"{device}: not a route: {route!r}")
        return None
    where, title = f"{device}{route}", item.get("title")
    titled = isinstance(title, str) and len(title.encode()) <= MAX_TITLE
    return {"route": route, **({"title": title} if titled else {}),
            "controls": controls_of(item.get("controls") or [], where, problems),
            "unreached": unreached_of(item.get("unreached") or [], where, problems),
            **unnamed_of(item, where, problems)}


def read_discovery(file: Path, devices: list | None, problems: list) -> dict:
    """The devices of one file, those of the job alone."""
    try:
        document = json.loads(file.read_text(encoding="utf-8"))
        found = {}
        for device, value in document["devices"].items():
            if device not in (devices if devices is not None else names.DEVICES):
                problems.append(f"{device} is not a device of this job")
                continue
            routes = [route_of(r, device, problems) for r in value.get("routes") or []]
            found[device] = {"complete": value.get("complete") is True, "routes": [r for r in routes if r]}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        problems.append("the file SCREENSHOT_DISCOVERY was not written or cannot be read")
        return {}
    return found


def merge(total: dict, found: dict) -> None:
    """Add what one more call of the script found: each route and control once, and of ``unnamed``, which names no
    control, the larger number."""
    for device, value in found.items():
        whole = total.setdefault(device, {"complete": True, "routes": []})
        whole["complete"] = whole["complete"] and value["complete"]
        routes = {r["route"]: r for r in whole["routes"]}
        for route in value["routes"]:
            known = routes.get(route["route"])
            if known is None:
                whole["routes"].append(route)
                continue
            for part in ("controls", "unreached"):
                known[part] += [item for item in route[part] if item not in known[part]]
            if "unnamed" in route:
                known["unnamed"] = max(known.get("unnamed", 0), route["unnamed"])


def result(commit: str, committed_at: str, devices: dict, pictures: list, stock: dict | None,
           screens: dict | None = None) -> dict:
    return {"commit": commit, "committed_at": committed_at, "devices": devices, "pictures": pictures,
            **({"stock": stock} if stock else {}), **({"screens": screens} if screens else {})}
