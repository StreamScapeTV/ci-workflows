#!/usr/bin/env python3
"""Runner label of a CI job: the label Agent State decided, as the agent runner sent it.

The agent runner (and ci-broker for tag pushes) reads ``get_ci_runner_label(repository, os)`` from Agent State and
sends it as ``options.runner_label``. ``runner-label`` prints ``runner_label=<label>`` and ``host_class=<class>``;
the job runs on that label. Agent State owns placement: any label it sends is used as sent. Known labels only add
their OS and host class (exposed as ``CI_HOST_CLASS``); a known label of the other OS (one request reaches every leg
of a multi-OS matrix) makes that leg use its OS default label. No workflow calls Agent State for it.
"""
from __future__ import annotations

import argparse
import json
import sys

LABEL_HOST = {
    "ubuntu-latest": ("linux", "linux-hosted"),
    "ubuntu-latest-xl": ("linux", "linux-high-capacity"),
    "macos-latest": ("macos", "macos-hosted"),
    "xcode-27": ("macos", "macos-hosted"),
    "macos-latest-xl": ("macos", "macos-high-capacity"),
}
RUNNER_LABEL_OPTION = "runner_label"
OS_DEFAULT_LABEL = {"linux": "ubuntu-latest", "macos": "macos-latest"}


class RunnerLabelError(Exception):
    pass


def runner_label(host_os: str, options_raw: str) -> tuple[str, str, str]:
    """Return (label, host_class, source); source is "options" or "other-os" (a label of the other OS: OS default)."""
    if host_os not in OS_DEFAULT_LABEL:
        raise RunnerLabelError("runner OS must be linux or macos")
    try:
        options = json.loads(options_raw or "{}")
    except json.JSONDecodeError:
        raise RunnerLabelError("options must be one JSON object") from None
    label = options.get(RUNNER_LABEL_OPTION) if isinstance(options, dict) else None
    if not isinstance(label, str) or not label:
        raise RunnerLabelError("options.runner_label is required: the dispatcher sends the runner label from Agent State")
    label_os, host_class = LABEL_HOST.get(label, (host_os, f"{host_os}-hosted"))
    if label_os != host_os:
        default = OS_DEFAULT_LABEL[host_os]
        return default, LABEL_HOST[default][1], "other-os"
    return label, host_class, "options"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    label = sub.add_parser("runner-label", help="print runner_label and host_class from options.runner_label")
    label.add_argument("--repository", required=True)
    label.add_argument("--host-os", required=True)
    label.add_argument("--options", default="{}", help="the request's options JSON object")
    args = parser.parse_args(argv)
    try:
        found, host_class, source = runner_label(args.host_os, args.options)
    except RunnerLabelError as error:
        print(f"::error title=CI runner label::{error} ({args.repository} {args.host_os})", file=sys.stderr)
        return 1
    if source == "other-os":
        print(f"options.runner_label is not a {args.host_os} label: this {args.host_os} job uses the default label "
              f"{found} (ci-workflows #1238)", file=sys.stderr)
    print(f"runner_label={found}")
    print(f"host_class={host_class}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
