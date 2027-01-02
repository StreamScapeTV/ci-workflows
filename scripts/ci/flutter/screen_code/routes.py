"""Which declarations each route uses, from what ``reader/`` read and what the project's screen list names."""
from __future__ import annotations

import json
import re
from fnmatch import fnmatchcase


def parts(path: str) -> list:
    return [part for part in path.split("/") if part]


def fits(declared: str, route: str) -> tuple | None:
    """How well the declared path fits the route, else None. A path without a leading ``/`` is the end of a route: what
    stands before it is put there at run time. ``:name`` takes any part."""
    wanted, have = parts(declared), parts(route)
    if len(wanted) > len(have) or (declared.startswith("/") and len(wanted) != len(have)):
        return None
    tail = have[len(have) - len(wanted):]
    if any(not part.startswith(":") and part != other for part, other in zip(wanted, tail)):
        return None
    return len(wanted), sum(not part.startswith(":") for part in wanted)


def builders_of(declared: list, route: str) -> set:
    """What the best fitting route declarations build."""
    fitting = [(score, entry) for entry in declared if (score := fits(entry["path"], route)) is not None]
    best = max((score for score, _ in fitting), default=None)
    return {name for score, entry in fitting if score == best for name in entry["uses"]}


def names_of(nodes: dict, source: str) -> list:
    return [name for name in nodes if name == source or name.split("#")[0] == source]


def reach(nodes: dict, seeds, stop: set) -> tuple[set, set]:
    """(everything the seeds use, the declarations of ``stop`` met on the way, which are not followed)."""
    seen, blocked, waiting = set(), set(), list(seeds)
    while waiting:
        name = waiting.pop()
        if name in seen or name not in nodes:
            continue
        seen.add(name)
        if name in stop:
            blocked.add(name)
        else:
            waiting += nodes[name]["uses"]
    return seen, blocked


def pattern(text: str) -> re.Pattern:
    """A route of the screen list, where ``*`` stands for any text."""
    return re.compile(".*".join(map(re.escape, text.split("*"))))


def uses_of(code: dict, screens: list, sources: dict) -> tuple[dict, list]:
    """({route: declarations}, problems). ``data`` are registries a screen made from data goes through: a route follows
    one only when the screen list names it for the route, and a route that meets one needs an entry there, which may
    name nothing."""
    nodes, declared = code["nodes"], code["routes"]
    problems = []

    def resolve(names: list) -> set:
        found = set()
        for source in names:
            here = names_of(nodes, source)
            if not here and (line := f"{source}: the screen list names a source the code does not have") not in problems:
                problems.append(line)
            found.update(here)
        return found

    named = [(text, pattern(text), resolve(names)) for text, names in sources.get("routes", {}).items()]
    data = resolve(sources.get("data", []))
    everywhere = reach(nodes, resolve(sources.get("all", [])), data)[0]
    listed = screens or sorted({entry["path"] for entry in declared if entry["path"].startswith("/")})
    routes = sorted(set(listed) | {text for text, _, _ in named if "*" not in text})
    if not routes:
        problems.append("no route: the project has no screen list and its code declares no path")
    used, matched = {}, set()
    for route in routes:
        own, entered = set(), False
        for text, expression, names in named:
            if expression.fullmatch(route):
                own |= names
                entered = True
                matched.add(text)
        built = builders_of(declared, route)
        found, blocked = reach(nodes, built | own, data - own)
        if not own and not built:
            problems.append(f"{route}: no source: the code declares no page for it and the screen list names none")
        elif not entered and blocked:
            problems.append(f"{route}: no source: it is made from {', '.join(sorted(blocked))} "
                            "and the screen list names none")
        used[route] = found | everywhere
    problems += [f"{text}: the screen list names a route the app does not have"
                 for text, _, _ in named if text not in matched]
    return used, problems


def functions_of(code: dict, used: dict, scanned: dict) -> dict:
    """{route: [what its controls and its opening call]}: ``{"control", "class", "function", "file"}``, with
    ``"open": True`` for the opening, else ``{"control", "navigation": True}`` or ``{"control", "unknown": place}``.
    A control the scan found (``scanned``: route to names) and no callback names is unknown, with no place."""
    result = {}
    for route, names in used.items():
        entries, known = [], []
        for act in (act for name in sorted(names) for act in code["nodes"][name].get("acts", [])):
            head = {"control": act["control"], **({"open": True} if act.get("open") else {})}
            if act["control"]:
                known.append(act["control"])
            for function in act.get("functions", []):
                file, _, qualified = function.partition("#")
                called, bracket, given = qualified.partition("(")
                owner, _, name = called.rpartition(".")
                entries.append({**head, "class": owner, "function": name + bracket + given, "file": file})
            entries += [{**head, "unknown": place} for place in act.get("unknown", [])]
            if act.get("navigation") and not act.get("functions") and not act.get("unknown") and not act.get("open"):
                entries.append({**head, "navigation": True})
        entries += [{"control": control, "unknown": ""} for control in scanned.get(route, ())
                    if not any(fnmatchcase(control, pattern) for pattern in known)]
        unique = {(entry["control"], json.dumps(entry, sort_keys=True)): entry for entry in entries}
        result[route] = [unique[key] for key in sorted(unique)]
    return result
