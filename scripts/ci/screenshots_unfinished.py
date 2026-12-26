"""The steps whose issue is still worked on (Agent State NS-55.11): the read marks them ``unfinished``. In a run of what
the inventory names, one that cannot be drawn is a line ``not drawn:`` and no failure, and its picture stays.

A ``FAIL`` line of the drawing script, the shared one or a project's own, is about a step when it says so
(``[<device>/<file>.png: ]step N: why``) or names the step's picture (``<device>/<route>[@<state>][@N-<shot>].png: why``).
"""
from __future__ import annotations

import re

import screenshots_names as names
import screenshots_scope as scope

STEP = re.compile(r"(?:(?P<picture>\S+\.png): )?step (?P<step>\d+): (?P<why>.*)")
PICTURE = re.compile(r"(?P<picture>(?P<device>[a-z-]+)/(?P<file>\S+)\.png): (?P<why>.*)")


class Unfinished:
    """The steps of one job's inventory; none when the job names itself what it draws: then every failure counts."""

    def __init__(self, job: scope.Job) -> None:
        read = job.inventory.get("steps") or [] if job.inventory is not None and job.from_inventory() else []
        self.steps = [(s, names.step_place(scope.step_entry(s))) for s in read]
        self.numbers = {s["step"] for s, _ in self.steps if s.get("unfinished") is True}
        self.places = {place for s, place in self.steps if s["step"] in self.numbers}

    def of_screen(self, device: str, file: str) -> list:
        """The numbers of the steps a screen's picture stands for, when each step of that screen is unfinished and one of
        them has no actions, so that this picture is its own. Else none: the screen fails."""
        facts = names.described(f"{file}.png", [], device)[0]
        if facts["step"] is not None:
            return [facts["step"]] if facts["step"] in self.numbers else []
        place = (facts["route"], facts["state"])
        here = [s for s, own in self.steps if own == place and s.get("device") in (None, "", device)]
        if any(s["step"] not in self.numbers for s in here) or all(s.get("actions") for s in here):
            return []
        return [s["step"] for s in here]

    def lines(self, failure: str) -> list:
        """The ``not drawn:`` lines that stand for this failure; none: it stays a failure."""
        if match := STEP.match(failure):
            numbers = [int(match["step"])] if int(match["step"]) in self.numbers else []
        elif match := PICTURE.match(failure):
            numbers = self.of_screen(match["device"], match["file"])
        else:
            return []
        where = f" ({match['picture']})" if match["picture"] else ""
        return [f"not drawn: step {number}: {match['why']}{where}" for number in numbers]

    def holds(self, name: str, entry: dict) -> bool:
        """Whether a picture of the bucket is one of an unfinished step, which a whole run does not move away."""
        facts = entry if "route" in entry else names.facts_of(name) or names.described(name, [])[0]
        if facts.get("step") is not None:
            return facts["step"] in self.numbers
        return (facts.get("action") or "page") == "page" and (facts.get("route"), facts.get("state") or None) in self.places
