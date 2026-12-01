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

``runner-label`` (ci-workflows #1226) is what the live workflows use: it reads the project's runner label for one OS
from Agent State (``get_ci_runner_label`` through the Agent State mirror) and prints ``runner_label=<label>`` and ``host_class=<class>``.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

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


# Runner label of a request job (ci-workflows #1226): the label the owner chose for the project and OS in Agent State,
# read with get_ci_runner_label(repository, os) (agent-state-supabase #699). The label is the runs-on label (the owner's
# self-hosted runners carry the same labels). A refusal (runner_not_configured, repository_not_found,
# ambiguous_repository, invalid_request) or an unreachable Agent State fails the run with that code: never a guessed
# label. Each accepted label maps to its OS and the host class the restored workflows expose as CI_HOST_CLASS; a label
# outside this table (or of the other OS) fails closed until Central reviews it.
LABEL_HOST = {
    "ubuntu-latest": ("linux", "linux-hosted"),
    "ubuntu-latest-xl": ("linux", "linux-high-capacity"),
    "macos-latest": ("macos", "macos-hosted"),
    "macos-latest-xl": ("macos", "macos-high-capacity"),
}
HTTP_TIMEOUT_SECONDS = 20


class RunnerLabelError(Exception):
    def __init__(self, code: str, message: str = ""):
        super().__init__(code)
        self.code = code
        self.message = message


# The read goes through the Agent State mirror (MIRROR_URL, the self-hosted Agent State the runner uses): Cloudflare
# Access service token first, then Kong key-auth on apikey (PostgREST role from the Bearer token).
CONFIG = ("MIRROR_URL", "MIRROR_API_KEY", "CF_ACCESS_CLIENT_ID", "CF_ACCESS_CLIENT_SECRET")


def fetch_runner_label(repository: str, host_os: str, config: dict, opener=urllib.request) -> dict:
    request = urllib.request.Request(
        f"{config['MIRROR_URL'].rstrip('/')}/rest/v1/rpc/get_ci_runner_label",
        data=json.dumps({"p_repository": repository, "p_os": host_os}, separators=(",", ":")).encode(),
        method="POST",
        headers={
            "apikey": config["MIRROR_API_KEY"],
            "Authorization": f"Bearer {config['MIRROR_API_KEY']}",
            "CF-Access-Client-Id": config["CF_ACCESS_CLIENT_ID"],
            "CF-Access-Client-Secret": config["CF_ACCESS_CLIENT_SECRET"],
            "Content-Type": "application/json",
            "Content-Profile": "agent_api",
            "Accept-Profile": "agent_api",
        },
    )
    try:
        with opener.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        raise RunnerLabelError("agent_state_unavailable", f"get_ci_runner_label was refused with HTTP {exc.code}") from None
    except (OSError, urllib.error.URLError):
        raise RunnerLabelError("agent_state_unavailable", "get_ci_runner_label request failed") from None
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RunnerLabelError("agent_state_unavailable", "get_ci_runner_label returned invalid JSON") from None
    if not isinstance(value, dict):
        raise RunnerLabelError("agent_state_unavailable", "get_ci_runner_label returned non-object JSON")
    return value


def runner_label(repository: str, host_os: str, config: dict, opener=urllib.request) -> tuple[str, str]:
    """Return (label, host_class) for the repository and OS, or raise RunnerLabelError with the refusal code."""
    if host_os not in ("linux", "macos"):
        raise RunnerLabelError("invalid_request", "runner OS must be linux or macos")
    missing = [name for name in CONFIG if not config.get(name)]
    if missing:
        raise RunnerLabelError("agent_state_not_configured",
                               f"{', '.join(CONFIG)} are required; missing {', '.join(missing)}")
    value = fetch_runner_label(repository, host_os, config, opener)
    if value.get("ok") is not True:
        code = value.get("code")
        raise RunnerLabelError(code if isinstance(code, str) and code else "invalid_response",
                               str(value.get("message") or value.get("field") or ""))
    label = value.get("label")
    if not isinstance(label, str) or label not in LABEL_HOST:
        raise RunnerLabelError("unsupported_runner_label", f"Central has no reviewed host for label {label!r}")
    label_os, host_class = LABEL_HOST[label]
    if label_os != host_os:
        raise RunnerLabelError("unsupported_runner_label", f"label {label} is not a {host_os} runner")
    return label, host_class


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    plan = sub.add_parser("plan", help="write execution_class for the repository to $GITHUB_OUTPUT")
    plan.add_argument("--repository", required=True)
    check = sub.add_parser("check", help="fail unless the class is the one Central resolves for the repository")
    check.add_argument("--repository", required=True)
    check.add_argument("--execution-class", required=True)
    label = sub.add_parser("runner-label", help="print runner_label and host_class from Agent State get_ci_runner_label")
    label.add_argument("--repository", required=True)
    label.add_argument("--host-os", required=True)
    args = parser.parse_args(argv)

    if args.command == "runner-label":
        try:
            found, host_class = runner_label(args.repository, args.host_os,
                                             {name: os.environ.get(name, "") for name in CONFIG})
        except RunnerLabelError as error:
            detail = f": {error.message}" if error.message else ""
            print(f"::error title=CI runner label::get_ci_runner_label {error.code} for {args.repository} "
                  f"{args.host_os}{detail}", file=sys.stderr)
            return 1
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
