"""The names of the pictures (Agent State NS-55.3) and what a picture of the project's script is.

``tests/fixtures/screenshot_names.json`` is the list of examples; Agent State's own naming is tested with the same list.
"""
from __future__ import annotations

import hashlib
import re

# THE SWITCH. True: a picture is uploaded under ``picture_name`` and the picture of its old name moves to the folder
# before; Agent State's route_file makes the same names. False: under the path the project's script gave it.
NAMES_OF_NS_55_3 = True

DEVICES = ("iphone", "ipad", "android-phone", "android-tablet", "macos", "windows", "linux", "web")
MAX_FILE, MAX_KEY, MAX_ROUTE, CUT = 240, 1024, 512, 24
ROUTE = re.compile(r"/|(/(?!\.)[A-Za-z0-9_.\[\]+-]+)+")
SHOT = re.compile(r"[a-z0-9]+(_[a-z0-9]+)*")
STATE = re.compile(r"[A-Za-z0-9_-]+")
FOLDER = re.compile(r"(?!\.)[A-Za-z0-9_.\[\]+~-]+")
# "@412-menu" behind a route of the project's script: the shot of a step.
STEP_SHOT = re.compile(r"([0-9]+)-([A-Za-z0-9_-]+)")


def picture_name(route: str | None, action: str = "page", state: str | None = None, step: int | None = None,
                 appearance: str = "light", walk: bool = False) -> str:
    """``<route folders>/<route>__<action>[__state-<state>][__step-<number>][__dark][__walk].png``, below the device's
    folder. ``route`` None: a walker's step without a route. ValueError names what cannot be a name."""
    if route is not None and (not ROUTE.fullmatch(route) or len(route.encode()) > MAX_ROUTE):
        raise ValueError(f"not a route: {route}")
    if len(action) > 64 or not SHOT.fullmatch(action):
        raise ValueError(f"not the name of an action: {action} of {route}")
    if state and not STATE.fullmatch(state):
        raise ValueError(f"not the name of a state: {state} of {route}")
    if appearance not in ("light", "dark"):
        raise ValueError(f"not an appearance: {appearance}")
    if route is None:
        folders = named = "_no-route"
    else:
        folders = route[1:]
        named = folders.replace("_", "~").replace("/", "_") or "_root"
    rest = "".join([f"__{action}", f"__state-{state.replace('_', '~')}" if state else "",
                    f"__step-{step}" if step is not None else "", "__dark" if appearance == "dark" else "",
                    "__walk" if walk else "", ".png"])
    if len((named + rest).encode()) > MAX_FILE:
        # A route is ASCII, so a byte is a character.
        named = f"{named[:CUT]}{named[-CUT:]}~cut-{hashlib.sha256((route or '').encode()).hexdigest()[:12]}"
        if len((named + rest).encode()) > MAX_FILE:
            raise ValueError(f"the name of a picture of {route} is too long")
    return f"{folders}/{named}{rest}" if folders else f"{named}{rest}"


def facts_of(name: str) -> dict | None:
    """What ``picture_name`` made this name of; None when it made no such name."""
    folders, _, last = name.rpartition("/")
    parts = last.removesuffix(".png").split("__")
    facts = {"route": None if folders == "_no-route" else f"/{folders}", "state": None, "step": None,
             "action": parts[1] if len(parts) > 1 else "", "appearance": "light"}
    for part in parts[2:]:
        if part.startswith("state-"):
            facts["state"] = part[6:].replace("~", "_")
        elif part.startswith("step-") and part[5:].isdigit():
            facts["step"] = int(part[5:])
        elif part == "dark":
            facts["appearance"] = "dark"
    try:
        made = picture_name(**facts, walk=parts[-1] == "walk")
    except ValueError:
        return None
    return facts if made == name else None


def is_cut(name: str) -> bool:
    return "~cut-" in name.rsplit("/", 1)[-1]


def check_key(key: str, route: str) -> None:
    """A whole key that the storage cannot hold is refused, never cut."""
    if len(key.encode()) > MAX_KEY:
        raise ValueError(f"the key of a picture of {route} is over {MAX_KEY} bytes")


def split(written: str) -> tuple[str, list]:
    """``<path>[@<word>]...``, as a step, the project's script or a file has it: the route and the words behind it, however
    many. The one place that takes such a name apart."""
    path, *words = written.split("@")
    path = path.removeprefix("/")
    return "/" if path in ("", "index") else f"/{path}", words


def read(written: str) -> dict:
    """What such a name says: a word is a step with its shot, an appearance, or else a state."""
    route, words = split(written)
    facts = {"route": route, "state": None, "step": None, "action": "page", "appearance": "light"}
    states = []
    for word in words:
        if match := STEP_SHOT.fullmatch(word):
            facts["step"], facts["action"] = int(match[1]), match[2]
        elif word in ("light", "dark"):
            facts["appearance"] = word
        else:
            states.append(word)
    return {**facts, "state": "-".join(states) or None}


def written(route: str, state: str | None) -> str:
    """A route with its state, as ``split`` reads it."""
    return f"{route}@{state}" if state else route


def is_picture(file: str) -> bool:
    """Whether the path of a file below its device's folder is the name of a picture; it becomes a key of the bucket."""
    route, words = split(file.removesuffix(".png"))
    return (file.endswith(".png") and FOLDER.match(file) is not None and all(STATE.fullmatch(w) for w in words)
            and (route == "/" or all(FOLDER.fullmatch(part) for part in route[1:].split("/"))))


def facts_in(name: str, entry: dict) -> dict:
    """The facts of a picture of an index: its entry's, else what its name says."""
    return entry if "route" in entry else facts_of(name) or read(name.removesuffix(".png"))


def step_place(step: dict) -> tuple:
    """The route and state of a step, whose written route may carry them behind "@"."""
    facts = read(str(step.get("route")))
    return facts["route"], step.get("state") or facts["state"]


def steps_showing(picture: dict, steps: list, device: str | None = None) -> list[dict]:
    """The steps without shots whose screen a picture named by its route and state alone shows."""
    return [s for s in steps if step_place(s) == (picture["route"], picture["state"]) and isinstance(s.get("step"), int)
            and s.get("device") in (None, "", device or s.get("device"))
            and not any(a.get("do") == "shot" for a in s.get("actions") or [])]


def described(file: str, steps: list, device: str | None = None) -> list[dict]:
    """What the picture ``<route>[@<state>][@<step>-<shot>].png`` of the project's script shows: route, state, step,
    action and appearance. A picture of a step without shots takes its number from ``steps`` (CI_OPTIONS_JSON) when that
    step is the only one of its route and state; several share one screen, so it is none's. A step marked ``unlisted``
    counts but gives no number."""
    picture = read(file.removesuffix(".png"))
    if picture["step"] is None:
        showing = steps_showing(picture, steps, device)
        if len({s["step"] for s in showing}) == 1 and not showing[0].get("unlisted"):
            return [{**picture, "step": showing[0]["step"]}]
    return [picture]
