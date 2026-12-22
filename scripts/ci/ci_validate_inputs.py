#!/usr/bin/env python3
"""Parse one ecosystem CI request (workflow_dispatch inputs) into the stages and options later steps need.

Agent State decides what runs (repository, ref, operation, runner); this only turns the top ``operation`` into its
stage ladder and ``options`` (a JSON object string) into an object, without ``runner_label`` (the plan job reads that
with ``ci_execution_class.py runner-label``). Each stage receives only the options its contract operation names
(``stage_inputs``).

Prints one JSON object: ``{"stages": [...], "options": {...}}``.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

# The .NET container workflow (ci-dotnet.yml, #1302): release runs the whole ladder and then the Central image+Helm
# release stage (ci-oci-release-stage.yml), from a tag; ui-test (#1303) runs only the repository's .ci/test-ui.sh.
DOTNET_HIERARCHY = ("lint", "build", "test")
DOTNET_OPERATIONS = {name: DOTNET_HIERARCHY[: index + 1] for index, name in enumerate(DOTNET_HIERARCHY)}
DOTNET_OPERATIONS["release"] = (*DOTNET_HIERARCHY, "release")
DOTNET_OPERATIONS["ui-test"] = ("ui-test",)
# Every other kind (docs/convention-ci.md) runs scripts/ci/ci_run.py: lint alone, or the ladder build < test < ui-test < release.
CONVENTION_HIERARCHY = ("build", "test", "ui-test", "release")
CONVENTION_OPERATIONS = {"lint": ("lint",), **{name: CONVENTION_HIERARCHY[: index + 1]
                                               for index, name in enumerate(CONVENTION_HIERARCHY)}}
ECOSYSTEMS = ("node", "python", "dotnet", "flutter", "xcode", "swiftpm", "gradle")
SHA = re.compile(r"[0-9a-f]{40}")


def _fail(message: str):
    raise SystemExit(message)


def validate(*, ecosystem: str, is_tag: str, operation: str, options_raw: str) -> dict:
    if ecosystem not in ECOSYSTEMS:
        _fail("unsupported ecosystem")
    operations_table = DOTNET_OPERATIONS if ecosystem == "dotnet" else CONVENTION_OPERATIONS
    if operation not in operations_table:
        _fail("operation must be one of: " + ", ".join(operations_table))
    if operation == "release" and ecosystem == "dotnet" and is_tag != "true":
        _fail("a dotnet release runs only from a tag (is_tag true); the tag must equal the root VERSION")
    try:
        options = json.loads(options_raw or "{}")
    except json.JSONDecodeError:
        _fail("options must be one JSON object")
    if not isinstance(options, dict):
        _fail("options must be one JSON object")
    options.pop("runner_label", None)
    skip = options.get("skip") or []
    if not isinstance(skip, list) or not all(isinstance(item, str) and item in operations_table for item in skip):
        _fail("options.skip must be a list of operation names")
    scripts_ref = options.get("ci_scripts_ref") or ""
    if scripts_ref and not SHA.fullmatch(str(scripts_ref)):
        _fail("options.ci_scripts_ref must be a full 40-hex ci-workflows commit")
    return {"stages": list(operations_table[operation]), "options": options, "skip": ",".join(skip),
            "scripts_ref": scripts_ref}


def stage_inputs(contract: dict, stage: str, options: dict) -> dict:
    """Project the request options onto the fields the product script of one stage accepts."""
    allowed = set(((contract.get("semanticInputs") or {}).get("operations") or {}).get(stage, {}).get("allowed", []))
    return {"schemaVersion": 1, "inputs": {key: value for key, value in options.items() if key in allowed}}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ecosystem", required=True)
    args = parser.parse_args(argv)
    result = validate(ecosystem=args.ecosystem, is_tag=os.environ["IS_TAG"], operation=os.environ["OPERATION"],
                      options_raw=os.environ.get("OPTIONS", "{}"))
    json.dump(result, sys.stdout, sort_keys=True, separators=(",", ":"))
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
