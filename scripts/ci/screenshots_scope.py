"""What a screenshots job draws (Agent State NS-55.11): from the job's options, its target, the inventory of Agent State
and, for the scope ``missing``, the app's own screens and the index files of the bucket, the calls of the project's script.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace

import screenshots_names as names

# The devices a job of one target draws; a target that is not listed narrows nothing.
TARGET_DEVICES = {"ios": ("iphone", "ipad"), "android": ("android-phone", "android-tablet"), "macos": ("macos",),
                  "windows": ("windows",), "linux": ("linux",), "web": ("web",)}
SCOPES = ("full", "missing", "routes", "steps")
# What every script did before it had `--supports`: routes as arguments and steps as SCREENSHOT_STEPS.
BASE = {"routes", "steps"}


class Refused(Exception):
    """The job asks for something this run cannot do; it never draws everything instead."""


@dataclass
class Call:
    """One run of the project's script. ``steps`` None: no SCREENSHOT_STEPS."""

    routes: list = field(default_factory=list)
    steps: list | None = None
    devices: list | None = None
    appearances: list | None = None


def of_target(steps: list, target: str) -> list:
    """The steps of this target: one that names no target is of every target."""
    return [s for s in steps if not isinstance(s, dict) or s.get("target") in (None, target)]


def target_inventory(inventory: dict, target: str) -> tuple[dict, set]:
    """The inventory without the steps of other targets, and the routes that only those are about: a route with no devices
    of its own (the read then names all of the job's, or none) whose steps are all of other targets."""
    steps = inventory.get("steps") or []
    kept = of_target(steps, target)
    others = {names.step_place(s)[0] for s in steps if s not in kept} - {names.step_place(s)[0] for s in kept}
    every = set(inventory.get("devices") or [])
    routes = inventory.get("routes") or []
    gone = {r["route"] for r in routes if r["route"] in others and set(r.get("devices") or every) == every}
    return {**inventory, "steps": kept, "routes": [r for r in routes if r["route"] not in gone]}, gone


@dataclass
class Job:
    options: dict
    target: str
    routes: list  # the routes asked for, as arguments
    inventory: dict | None = None
    listed: list | None = None  # the app's own screens (``--list``); None: the script has no list

    def __post_init__(self) -> None:
        # The one place where what is of another target goes: nothing after it plans, names or counts it.
        if "screenshot_steps" in self.options:
            self.options = {**self.options, "screenshot_steps": of_target(self.options["screenshot_steps"] or [], self.target)}
        gone: set = set()
        if self.inventory is not None:
            self.inventory, gone = target_inventory(self.inventory, self.target)
        o = self.options
        listed = "screenshot_issue" in o or "screenshot_steps" in o
        self.scope = o.get("scope") or ("steps" if listed else "routes" if self.routes else "full")
        if self.scope not in SCOPES:
            raise Refused(f"unknown scope: {self.scope}")
        self.routes = [r for r in self.routes if names.split(r)[0] not in gone]
        self.discover = o.get("discover") is True
        source = self.inventory if self.inventory is not None else o
        self.appearances = list(source.get("appearances") or []) or None
        asked, own = list(source.get("devices") or []), TARGET_DEVICES.get(self.target)
        # None: any device the script draws; an empty list: none of the enabled devices is of this target.
        self.devices = [d for d in asked if not own or d in own] if asked else list(own) if own else None
        self.narrowed = bool(asked and own and self.devices and set(own) - set(self.devices))
        if self.scope != "steps":
            self.drop_steps_of_other_devices()
        if self.inventory is None and (self.scope == "missing" or self.discover):
            raise Refused("missing and discover need a job of Agent State: CI_SCREENSHOT_JOB, AGENT_STATE_URL and "
                          "AGENT_STATE_KEY (update the client)")

    def drop_steps_of_other_devices(self):
        """A step of a device this job does not draw is not asked for. One the job lists by number stays, and fails."""
        def kept(steps: list) -> list:
            return [s for s in steps if not isinstance(s, dict) or self.devices is None or not s.get("device")
                    or s["device"] in self.devices]

        if "screenshot_steps" in self.options:
            self.options = {**self.options, "screenshot_steps": kept(self.options["screenshot_steps"])}
        if self.inventory is not None:
            self.inventory = {**self.inventory, "steps": kept(self.inventory.get("steps") or [])}

    def needs(self) -> set:
        """The options the project's script has to support."""
        needed = {"missing": self.scope == "missing", "routes": self.scope == "routes",
                  "steps": self.scope == "steps", "devices": self.narrowed,
                  "appearances": self.appearances not in (None, ["light"]), "discover": self.discover}
        return {name for name, wanted in needed.items() if wanted}

    def from_inventory(self) -> bool:
        """Whether the routes and steps drawn are the inventory's, not ones the job names itself. One that no screen of
        this commit has (its code is not merged yet) is then not drawn, and no failure (NS-55.11)."""
        return self.scope in ("full", "missing") and not {"screenshot_issue", "screenshot_steps"} & set(self.options)

    def empty(self) -> bool:
        return self.devices == []


def step_entry(step: dict) -> dict:
    """A step of the inventory as the script gets it in SCREENSHOT_STEPS."""
    route = names.written(step["route"], step.get("state"))
    entry = {name: step[name] for name in ("step", "state", "device", "control", "actions") if step.get(name)}
    return {**entry, "route": route}


def naming_steps(job: Job) -> list:
    """The steps whose numbers the uploader puts into names."""
    listed = [s for s in job.options.get("screenshot_steps") or [] if isinstance(s, dict)]
    if job.inventory is None or job.scope == "routes":
        return listed
    steps = [step_entry(s) for s in job.inventory.get("steps") or []]
    if job.scope != "steps":
        return steps
    numbers = {s["step"] for s in steps}
    return [s for s in listed if s.get("step") in numbers]


def upload_steps(job: Job) -> list:
    """``naming_steps`` and the other steps of the inventory, marked ``unlisted``: a screen that one of them shows too
    belongs to no step."""
    named = naming_steps(job)
    if job.inventory is None:
        return named
    numbers = {s.get("step") for s in named}
    return named + [{**step_entry(s), "unlisted": True} for s in job.inventory.get("steps") or []
                    if s["step"] not in numbers]


def route_devices(job: Job) -> dict:
    """Each route of the inventory with the devices of this job it exists on."""
    found = {}
    for route in job.inventory.get("routes") or []:
        own = route.get("devices") or job.devices or []
        found[route["route"]] = [d for d in own if job.devices is None or d in job.devices]
    return found


def calls_of(job: Job) -> list[Call]:
    """The calls of a scope other than ``missing``."""
    every = {"devices": job.devices, "appearances": job.appearances}
    if job.scope == "steps":
        return [Call(steps=naming_steps(job), **every)]
    if job.scope == "routes" and not job.routes:
        return []  # every route asked for is of another target: never every screen instead
    calls = [Call(routes=job.routes if job.scope == "routes" else [], **every)]
    if job.scope == "full" and job.inventory is not None:
        # The tour draws each screen; a step with actions or a state has pictures of its own.
        own = [s for s in naming_steps(job) if s.get("actions") or s.get("state")]
        if own:
            calls.append(Call(steps=own, **every))
    return calls


def after_tour(job: Job, call: Call, files: dict) -> Call | None:
    """The call of the steps after the tour, without each step that has no actions and whose picture the tour has written
    for every device and appearance of the job. ``files``: device to the files it holds. None: nothing is left."""
    drawn = {(device, p["route"], p["state"], p["appearance"]) for device, found in files.items() for name in found
             for p in names.described(name, []) if p["step"] is None and p["action"] == "page"}
    routes = route_devices(job)

    def written(step: dict) -> bool:
        route, state = names.step_place(step)
        devices = [step["device"]] if step.get("device") else routes.get(route, [])
        return not step.get("actions") and bool(devices) and all(
            (device, route, state, appearance) in drawn for device in devices for appearance in job.appearances or ["light"])

    left = [s for s in call.steps if not written(s)]
    return replace(call, steps=left) if left else None


def facts_of(entries: dict) -> list[dict]:
    """What each picture of an index shows; an entry without facts is read from its name. A walker's picture is not one."""
    found = []
    for name, entry in entries.items():
        if name.endswith("__walk.png"):
            continue
        facts = names.facts_in(name, entry)
        found.append({"route": facts.get("route"), "state": facts.get("state") or None, "step": facts.get("step"),
                      "action": facts.get("action") or "page", "appearance": facts.get("appearance") or "light"})
    return found


def place_of(route: str, state: str | None) -> tuple:
    """A listed screen as a picture's facts name it."""
    return names.step_place({"route": route, "state": state.replace("@", "-") if state else None})


def has_page(present: list, place: tuple, appearance: str) -> bool:
    """The picture of the screen itself is there."""
    return any((p["route"], p["state"]) == place and p["action"] == "page" and p["appearance"] == appearance
               for p in present)


def has_step(present: list, step: dict, appearance: str) -> bool:
    """Every picture of the step is there, matched as Agent State reads them."""
    route, state = names.step_place(step)
    shots = [a.get("name") for a in step.get("actions") or [] if a.get("do") == "shot"]
    numbers = (step["step"],) if shots else (step["step"], None)
    return all(any(p["route"] == route and p["state"] == state and p["action"] == action and p["step"] in numbers
                   and p["appearance"] == appearance for p in present) for action in shots or ["page"])


def screens_of(job: Job, device: str) -> dict:
    """The screens of one device, each as a route argument of the script with its place: those the app lists, and the
    routes of Agent State the app does not name."""
    named = {s["route"] for s in job.listed or []}
    found = {route: (route, None) for route, devices in route_devices(job).items()
             if device in devices and route not in named}
    for screen in job.listed or []:
        if device in screen["devices"]:
            written = names.written(screen["route"], screen["state"])
            found[written] = place_of(screen["route"], screen["state"])
    return found


def missing_of(job: Job, device: str, appearance: str, present: list) -> tuple:
    """(routes, steps) of one device and appearance that have no picture."""
    routes = route_devices(job)
    screens = screens_of(job, device)
    pages = [written for written, place in screens.items() if not has_page(present, place, appearance)]
    steps = [s for s in naming_steps(job)
             if device in ([s["device"]] if s.get("device") else routes.get(names.step_place(s)[0], []))
             and not has_step(present, s, appearance)]
    if job.listed is not None:
        # The run of the route writes the picture of a step without actions, and the upload gives it the step's number.
        drawn = {screens[written] for written in pages}
        steps = [s for s in steps if s.get("actions") or names.step_place(s) not in drawn]
    return pages, steps


def missing_calls(job: Job, index_of) -> list[Call]:
    """One call for each set of devices and appearances that miss the same: exactly the missing pictures are drawn.
    ``index_of(device)`` gives the entries of that device's index."""
    if job.devices is None:
        raise Refused(f"missing: the devices of the target {job.target} are not known")
    by_device: dict = {}
    for device in job.devices:
        present = facts_of(index_of(device))
        for appearance in job.appearances or ["light"]:
            routes, steps = missing_of(job, device, appearance, present)
            if routes or steps:
                key = (tuple(routes), tuple(s["step"] for s in steps))
                by_device.setdefault(device, {}).setdefault(key, (routes, steps, []))[2].append(appearance)
    groups: dict = {}
    for device, found in by_device.items():
        for key, (routes, steps, appearances) in found.items():
            groups.setdefault((key, tuple(appearances)), (routes, steps, list(appearances), []))[3].append(device)
    calls = []
    for routes, steps, appearances, devices in groups.values():
        if routes:
            calls.append(Call(routes=routes, devices=devices, appearances=appearances))
        if steps:
            calls.append(Call(steps=steps, devices=devices, appearances=appearances))
    return calls


def plan(job: Job, index_of) -> list[Call]:
    """The calls of the project's script; none: there is nothing to draw."""
    if job.empty():
        return []
    return missing_calls(job, index_of) if job.scope == "missing" else calls_of(job)
