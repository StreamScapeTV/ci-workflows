#!/usr/bin/env python3
"""Central CI request of a ci-broker dispatch, in the form the pre-20 Nov workflows take.

Before 20 Nov 2026 the Central dispatch claimed an Agent State ``ci_runs`` row and read the
request (repository, ref, is_tag, workflow_key, test_profile, inputs) from it. That route is
gone (AS#1225; owner decisions 149 and 157: no run-permission proof, no replacement). The
ci-broker now dispatches the entry workflows ``ci-gradle`` and ``ci-xcode`` with
``repository``, ``ref``, ``is_tag``, ``operation`` and ``options``; this helper derives the
same request the claim used to return, so the restored routing and its tag-version checks run
unchanged.

* ``lint``, ``test``, ``build``, ``ui-test``, ``quality`` -> ``validation.repository`` with that
  profile and ``{host_os, semantic_inputs}``; ``host_os`` is ``linux`` for Gradle and ``macos``
  for Xcode, ``semantic_inputs`` carries the request options the repository scripts accepted
  before (``product_target``, ``test_selectors``, ``ui_mode``, ``device_platform``).
* ``release`` (a tag only) -> the release route each repository had: iptv-android
  ``release.android/play``, iptv-apple and kubepilot ``release.apple/testflight``, streamscape-media
  ``release.library-package/publish``, every other repository ``release.repository/<host_os>``.
  Directus Front uses ``release.mobile/internal`` to run both store workflows.
  Its inputs stay empty: the dispatch derives the release identity from the tag.

Writes ``repository``, ``ref``, ``is_tag``, ``workflow_key``, ``test_profile`` and
``inputs_json`` to ``$GITHUB_OUTPUT`` and prints them as one JSON object.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

ORGANIZATION = "StreamScapeTV"
ECOSYSTEM_HOST_OS = {"gradle": "linux", "xcode": "macos"}
VALIDATION_OPERATIONS = ("lint", "build", "test", "ui-test", "quality")
# Request options the pre-20 Nov repository scripts accepted (validation.repository semantic_inputs).
SEMANTIC_OPTIONS = ("product_target", "test_selectors", "ui_mode", "device_platform")
# Release route of each repository before 20 Nov (workflow_key, test_profile); others: release.repository.
RELEASE_ROUTES = {
    "directus-front": ("release.mobile", "internal"),
    "iptv-android": ("release.android", "play"),
    "iptv-apple": ("release.apple", "testflight"),
    "kubepilot": ("release.apple", "testflight"),
    "streamscape-media": ("release.library-package", "publish"),
}
# Image and chart releases of one component inside a repository whose other tags have another release route. Only the
# tag <component>-<X.Y.Z> of that repository takes it; central-ci-dispatch.yml pins the directory and the artifact name.
COMPONENT_RELEASES = {"directus-front": ("push-relay",)}
COMPONENT_VERSION = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
# Targeted tests (ci-workflows #1298): test_selectors reach the stage's .ci script as CI_INPUTS_JSON and the repository
# script turns them into its own test filter (Gradle --tests, Xcode -only-testing). Nothing may drop them silently, so a
# selector the request cannot carry fails here with a named line instead of becoming a full run.
SELECTOR_OPERATIONS = ("test", "ui-test")
SELECTOR_PATTERN = re.compile(r"[A-Za-z0-9_.$/:+#-]{1,240}")
MAX_SELECTORS = 64
MAX_SEMANTIC_BYTES = 2048
# Option names that look like targeted-test arguments but are not the reviewed `test_selectors`.
UNSUPPORTED_TEST_OPTIONS = ("test_args", "test_filter", "tests", "test_selector", "only_testing")
REPOSITORY_PATTERN = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")


def _fail(message: str):
    raise SystemExit(f"central CI request: {message}")


def _check_test_selectors(selectors, operation: str):
    if operation not in SELECTOR_OPERATIONS:
        _fail(f"test_selectors apply only to the test and ui-test operations, not {operation}; "
              "the request would otherwise run without them")
    if not isinstance(selectors, list) or not selectors:
        _fail("test_selectors must be a non-empty list of test names (an empty list would run the whole suite)")
    if len(selectors) > MAX_SELECTORS:
        _fail(f"test_selectors holds {len(selectors)} items; at most {MAX_SELECTORS}")
    for selector in selectors:
        if not isinstance(selector, str) or selector.startswith("-") or SELECTOR_PATTERN.fullmatch(selector) is None:
            _fail(f"test_selectors contains an invalid selector: {selector!r}")
    if len(set(selectors)) != len(selectors):
        _fail("test_selectors contains a duplicate selector")


def resolve(*, ecosystem: str, repository: str, ref: str, is_tag: str, operation: str, options_raw: str) -> dict:
    if ecosystem not in ECOSYSTEM_HOST_OS:
        _fail(f"unsupported ecosystem {ecosystem!r}")
    if REPOSITORY_PATTERN.fullmatch(repository) is None:
        _fail("repository is outside the reviewed bound")
    if not 1 <= len(ref) <= 255 or any(ord(ch) < 32 or ord(ch) == 127 for ch in ref):
        _fail("ref is outside the reviewed bound")
    if is_tag not in {"true", "false"}:
        _fail("is_tag must be true or false")
    try:
        options = json.loads(options_raw or "{}")
    except json.JSONDecodeError:
        _fail("options must be one JSON object")
    if not isinstance(options, dict):
        _fail("options must be one JSON object")
    host_os = ECOSYSTEM_HOST_OS[ecosystem]

    if operation in VALIDATION_OPERATIONS:
        if operation == "quality":
            if is_tag != "false":
                _fail("quality runs only from a branch or commit, not a tag")
            if any(key in options for key in SEMANTIC_OPTIONS):
                _fail("quality accepts no product semantic options")
        for key in UNSUPPORTED_TEST_OPTIONS:
            if key in options:
                _fail(f"option {key} is not supported and would be dropped; send test_selectors (a list of test names)")
        if "test_selectors" in options:
            _check_test_selectors(options["test_selectors"], operation)
        semantic = {key: options[key] for key in SEMANTIC_OPTIONS if key in options}
        semantic_json = json.dumps(semantic, sort_keys=True, separators=(",", ":"))
        if len(semantic_json.encode("utf-8")) > MAX_SEMANTIC_BYTES:
            _fail(f"the request options encode to more than {MAX_SEMANTIC_BYTES} bytes; send fewer or shorter test_selectors")
        inputs = {"host_os": host_os, "semantic_inputs": semantic_json}
        workflow_key, test_profile = "validation.repository", operation
    elif operation == "release":
        if is_tag != "true":
            _fail("a release runs only from an immutable tag (is_tag true)")
        owner, _, name = repository.partition("/")
        route = RELEASE_ROUTES.get(name) if owner == ORGANIZATION else None
        workflow_key, test_profile = route or ("release.repository", host_os)
        for component in COMPONENT_RELEASES.get(name, ()) if owner == ORGANIZATION else ():
            if re.fullmatch(f"{re.escape(component)}-{COMPONENT_VERSION}", ref):
                workflow_key, test_profile = "release.oci-component", component
        inputs = {}
    else:
        _fail(f"unsupported operation {operation!r}")

    return {
        "repository": repository,
        "ref": ref,
        "is_tag": is_tag,
        "workflow_key": workflow_key,
        "test_profile": test_profile,
        "inputs_json": json.dumps(inputs, sort_keys=True, separators=(",", ":")),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ecosystem", required=True)
    args = parser.parse_args(argv)
    result = resolve(
        ecosystem=args.ecosystem,
        repository=os.environ.get("REPOSITORY", ""),
        ref=os.environ.get("REF", ""),
        is_tag=os.environ.get("IS_TAG", ""),
        operation=os.environ.get("OPERATION", ""),
        options_raw=os.environ.get("OPTIONS", "{}"),
    )
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            for key, value in result.items():
                handle.write(f"{key}={value}\n")
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
