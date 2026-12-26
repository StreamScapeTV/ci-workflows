#!/usr/bin/env python3
"""Check the inputs of ci-pipeline.yml before anything runs (Agent State NS-51.1, NS-51.4).

``ci_pipeline_plan.py check <kind> <stages-json> [<options-json>]`` exits 0 when the job is well formed, else 2 with the reason on
stderr. The stages are a JSON array in the order of the kind (lint, build, test, release), without a repeat, each one the
kind has; lint is a job of its own (NS-51.12), so it comes alone. A release needs
options.version (the version is never the caller's guess). A release check (RELEASE_CHECK=true, NS-50.16) is the release
stage of a flutter target android, ios or macos; it takes the version from pubspec.yaml and needs none here.
"""
from __future__ import annotations

import json
import os
import sys

ORDER = ("lint", "build", "test", "release")  # no ui-test in a pipeline (owner, 23 Dec 2026, ASS#837)
STAGES_OF_KIND = {
    "flutter": ORDER,
    "xcode": ORDER,
    "gradle": ORDER,
    "swiftpm": ("lint", "build", "test"),
    "node": ("lint", "build", "test", "release"),
    "python": ("lint", "build", "test", "release"),
    "dotnet": ("lint", "build", "test", "release"),
}


def check(kind: str, stages_json: str, options_json: str = "{}", release_check: bool = False) -> list[str]:
    errors: list[str] = []
    if kind not in STAGES_OF_KIND:
        return [f"unknown kind {kind!r}"]
    try:
        stages = json.loads(stages_json)
        options = json.loads(options_json or "{}")
    except ValueError as error:
        return [f"stages and options must be JSON: {error}"]
    if not isinstance(stages, list) or not stages or not all(isinstance(item, str) for item in stages):
        return ["stages must be a non-empty JSON array of stage names"]
    if not isinstance(options, dict):
        return ["options must be a JSON object"]
    for stage in stages:
        if stage not in STAGES_OF_KIND[kind]:
            errors.append(f"{kind} has no {stage} stage")
    if not errors and stages != [stage for stage in ORDER if stage in stages]:
        errors.append("stages must be in the order lint, build, test, release, each once")
    if not errors and "lint" in stages and len(stages) > 1:
        errors.append('lint is a job of its own: give stages ["lint"] alone, and the other stages without lint')
    if release_check and (kind != "flutter" or "release" not in stages
                          or options.get("product_target") not in ("android", "ios", "macos")):
        errors.append("release-check is the release stage of a flutter target android, ios or macos")
    if "release" in stages and not release_check and not str(options.get("version") or "").strip():
        errors.append("a release needs options.version")
    if not str(options.get("runner_label") or "").strip():
        errors.append("options.runner_label is required")
    return errors


def main(argv: list[str]) -> int:
    if len(argv) not in (4, 5) or argv[1] != "check":
        print("usage: ci_pipeline_plan.py check <kind> <stages-json> [<options-json>]", file=sys.stderr)
        return 2
    errors = check(argv[2], argv[3], argv[4] if len(argv) == 5 else "{}", os.environ.get("RELEASE_CHECK") == "true")
    for error in errors:
        print(f"ci-pipeline: {error}", file=sys.stderr)
    return 2 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
