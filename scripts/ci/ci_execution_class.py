#!/usr/bin/env python3
"""Central execution class of a macOS CI request, resolved from the repository being built.

The class is chosen by Central only: a reviewed repository allow-list maps a repository to a
semantic class, and the class maps to fixed runner labels. No workflow input (request options,
target, ref) can select a class or a label; the caller only names the repository.

* ``macos-high-capacity``: the owner's persistent high-performance self-hosted Mac
  (``[self-hosted, macOS, ARM64, macos-latest-xl]``), for the complete Streamscape Media library
  workload (owner rule, codex-skills ``cards/media/product.md``).
* ``macos-hosted``: GitHub-hosted ``macos-latest``, every other repository.

``plan`` writes ``execution_class=<class>`` to ``$GITHUB_OUTPUT``; ``check`` fails when a stage
job was handed a class that is not the one Central resolves for its repository.

``runner-label`` (ci-workflows #1226) is what the live workflows use: it takes the runner label the agent runner read
from Agent State (``get_ci_runner_label``) and sent as ``options.runner_label``, checks it against the reviewed labels
and prints ``runner_label=<label>`` and ``host_class=<class>``. No workflow calls Agent State or the CI mirror.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HOSTED = "macos-hosted"
HIGH_CAPACITY = "macos-high-capacity"

# Reviewed class -> exact runs-on labels. The stage workflows hold the same mapping in one fixed
# expression (a test keeps both equal); raw labels never come from a caller.
RUNS_ON = {
    HOSTED: ["macos-latest"],
    HIGH_CAPACITY: ["self-hosted", "macOS", "ARM64", "macos-latest-xl"],
}

ORGANIZATION = "StreamScapeTV"
# Reviewed allow-list of repository names in ORGANIZATION (exact, case-sensitive). Every repository not
# listed keeps the hosted class.
REPOSITORY_CLASS = {
    "streamscape-media": HIGH_CAPACITY,
}


def resolve(repository: str) -> str:
    owner, _, name = repository.partition("/")
    if owner != ORGANIZATION:
        return HOSTED
    return REPOSITORY_CLASS.get(name, HOSTED)


# Runner label of a request job (ci-workflows #1226, owner decision: GitHub workflows never call Agent State or the CI
# mirror). The agent runner reads get_ci_runner_label(repository, os) from Agent State itself and sends the label in the
# existing options dispatch input as options.runner_label (a string). The label is the runs-on label (the owner's
# self-hosted runners carry the same labels). Each reviewed label maps to its OS and the host class the restored
# workflows expose as CI_HOST_CLASS; any other value is rejected. A known label of the other OS (one request reaches
# every leg of a multi-OS matrix, e.g. the library-package readiness on macOS and Linux) leaves that leg on the
# fallback mapping below.
LABEL_HOST = {
    "ubuntu-latest": ("linux", "linux-hosted"),
    "ubuntu-latest-xl": ("linux", "linux-high-capacity"),
    "macos-latest": ("macos", "macos-hosted"),
    "macos-latest-xl": ("macos", "macos-high-capacity"),
}
RUNNER_LABEL_OPTION = "runner_label"

# Fallback while the agent runner that sends options.runner_label is not deployed everywhere: the pre-#1226 mapping,
# unchanged (the OS default plus the reviewed macOS allow-list above).
# TODO(#1226): make options.runner_label required and remove this fallback once the agent runner is deployed.
REPOSITORY_HOST_CLASS = {"linux": "linux-hosted", "macos": "macos-hosted"}
CLASS_LABEL = {"linux-hosted": "ubuntu-latest", "macos-hosted": "macos-latest", HIGH_CAPACITY: "macos-latest-xl"}


def repository_host_class(repository: str, host_os: str) -> str:
    if host_os not in REPOSITORY_HOST_CLASS:
        raise SystemExit("repository host OS must be linux or macos")
    if host_os == "macos" and resolve(repository) == HIGH_CAPACITY:
        return HIGH_CAPACITY
    return REPOSITORY_HOST_CLASS[host_os]


class RunnerLabelError(Exception):
    pass


def runner_label(repository: str, host_os: str, options_raw: str, fallback_label: str = "") -> tuple[str, str, str]:
    """Return (label, host_class, source); source is "options", "fallback" (absent) or "other-os" (label of the other OS).

    fallback_label (a route's fixed runner, e.g. the Apple release jobs' macos-latest-xl) replaces the repository mapping
    wherever the fallback applies (absent label, or a known label of the other OS); it must be a known label of host_os.
    """
    if host_os not in REPOSITORY_HOST_CLASS:
        raise RunnerLabelError("runner OS must be linux or macos")
    if fallback_label and (fallback_label not in LABEL_HOST or LABEL_HOST[fallback_label][0] != host_os):
        raise RunnerLabelError(f"--fallback-label {fallback_label!r} is not a known {host_os} runner label")

    def fallback() -> tuple[str, str]:
        if fallback_label:
            return fallback_label, LABEL_HOST[fallback_label][1]
        host_class = repository_host_class(repository, host_os)
        return CLASS_LABEL[host_class], host_class

    try:
        options = json.loads(options_raw or "{}")
    except json.JSONDecodeError:
        raise RunnerLabelError("options must be one JSON object") from None
    if not isinstance(options, dict):
        raise RunnerLabelError("options must be one JSON object")
    if RUNNER_LABEL_OPTION not in options:
        return (*fallback(), "fallback")
    label = options[RUNNER_LABEL_OPTION]
    if not isinstance(label, str) or label not in LABEL_HOST:
        raise RunnerLabelError(f"options.runner_label {label!r} is not a known runner label "
                               f"(known: {', '.join(LABEL_HOST)})")
    label_os, host_class = LABEL_HOST[label]
    if label_os != host_os:
        return (*fallback(), "other-os")
    return label, host_class, "options"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    plan = sub.add_parser("plan", help="write execution_class for the repository to $GITHUB_OUTPUT")
    plan.add_argument("--repository", required=True)
    check = sub.add_parser("check", help="fail unless the class is the one Central resolves for the repository")
    check.add_argument("--repository", required=True)
    check.add_argument("--execution-class", required=True)
    label = sub.add_parser("runner-label", help="print runner_label and host_class from options.runner_label")
    label.add_argument("--repository", required=True)
    label.add_argument("--host-os", required=True)
    label.add_argument("--options", default="{}", help="the request's options JSON object")
    label.add_argument("--fallback-label", default="", help="the route's fixed runner when the label is absent or of the other OS")
    args = parser.parse_args(argv)

    if args.command == "runner-label":
        try:
            found, host_class, source = runner_label(args.repository, args.host_os, args.options, args.fallback_label)
        except RunnerLabelError as error:
            print(f"::error title=CI runner label::{error} ({args.repository} {args.host_os})", file=sys.stderr)
            return 1
        if source == "fallback":
            print(f"options.runner_label is absent: fallback label {found} (temporary, ci-workflows #1226)", file=sys.stderr)
        elif source == "other-os":
            print(f"options.runner_label is not a {args.host_os} label: this {args.host_os} job uses the fallback label "
                  f"{found} (ci-workflows #1226)", file=sys.stderr)
        print(f"runner_label={found}")
        print(f"host_class={host_class}")
        return 0

    expected = resolve(args.repository)
    if args.command == "plan":
        line = f"execution_class={expected}\n"
        output = os.environ.get("GITHUB_OUTPUT")
        if output:
            with open(output, "a", encoding="utf-8") as handle:
                handle.write(line)
        print(f"execution class {expected} runs-on {json.dumps(RUNS_ON[expected])}")
        return 0
    if args.execution_class not in RUNS_ON:
        print(f"unknown execution class {args.execution_class!r}", file=sys.stderr)
        return 2
    if args.execution_class != expected:
        print(f"execution class {args.execution_class} is not the class Central resolves for this repository ({expected})",
              file=sys.stderr)
        return 1
    print(f"execution class {expected} matches the Central allow-list")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
