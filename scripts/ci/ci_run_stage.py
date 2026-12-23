#!/usr/bin/env python3
"""Shared library of the stage runners (ci_run_job.py, ci_run_container_job.py, ci_run_dotnet_rehearsal.py, ci_release.py).

* The product process never receives ``CI_SECRET_*`` values; it only sees credential *files* under
  the ephemeral home. Those values are used here to redact its output.
* Stage ``release`` (Xcode, Gradle) runs the tracked ``.ci/release.sh``; only that stage's process gets each
  ``CI_RELEASE_SECRET_<NAME>`` as ``<NAME>`` (the store credentials its script reads), redacted like the rest.
* Output is scrubbed line by line and appended to the stage log file (flushed per line). It is NEVER echoed
  to the GitHub step log: the Actions UI shows only the status lines ``status()`` prints (stage started,
  stage finished with its result and the S3 prefix). The shared ``actions/loki-log-stream`` action (started before this step, stopped
  with ``if: always()`` after it) pushes that growing file line by line to
  Loki (labels project, request_id, stage, source=github); no log object is written to S3.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ci_scrub_log  # noqa: E402


class LogFile:
    def __init__(self, path: Path, secrets: list):
        self.secrets = secrets
        self.handle = path.open("ab", buffering=0)
        path.chmod(0o600)

    def add(self, line: bytes):
        data, _ = ci_scrub_log.scrub(line, self.secrets)
        self.handle.write(data)

    def close(self):
        self.handle.close()


def status(text: str) -> None:
    """The only thing a stage prints to the Actions log: one plain status line (no tool output)."""
    print(f"== {text} ==", flush=True)


# A release credential the repository's .ci/release.sh needs by name: CI_RELEASE_SECRET_<NAME> reaches the release
# stage's process as <NAME> (and no other stage's), and its value is redacted from the log like every CI_SECRET_*.
RELEASE_SECRET_PREFIX = "CI_RELEASE_SECRET_"


def secrets_from_environment() -> list:
    secrets = set()
    for name, value in os.environ.items():
        if name.startswith(("CI_SECRET_", RELEASE_SECRET_PREFIX)) and value:
            secrets |= ci_scrub_log.variants(value)
    return sorted(secrets, key=len, reverse=True)


def child_environment(args, stage_inputs: dict) -> dict:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("CI_SECRET_", RELEASE_SECRET_PREFIX, "INPUT_", "ACTIONS_RUNTIME", "ACTIONS_ID_TOKEN"))}
    if args.stage == "release":
        env.update({k[len(RELEASE_SECRET_PREFIX):]: v for k, v in os.environ.items()
                    if k.startswith(RELEASE_SECRET_PREFIX) and k != RELEASE_SECRET_PREFIX})
    if args.home:
        env["HOME"] = args.home
    if args.gradle_user_home:
        env["GRADLE_USER_HOME"] = args.gradle_user_home
    if args.git_config:
        env["GIT_CONFIG_GLOBAL"] = args.git_config
        env["GIT_TERMINAL_PROMPT"] = "0"
    env.update({
        # xcodebuild buffers all its output until it exits when stdout is a pipe (parallel testing); this makes it flush
        # live, so the log reaches Loki while the stage runs. Set here once for every repository; harmless off Apple.
        "NSUnbufferedIO": "YES",
        "CI_HOST_OS": args.host_os,
        "CI_HOST_CLASS": f"{args.host_os}-hosted",
        "CI_OPERATION": args.stage,
        "CI_INPUTS_JSON": json.dumps(stage_inputs, sort_keys=True, separators=(",", ":")),
        "CI_LOG_DIR": args.work_dir + "/logs",
        "CI_ARTIFACT_DIR": args.work_dir + "/artifacts",
        "CI_PROGRESS_FILE": args.work_dir + "/progress.txt",
    })
    for key in ("CI_LOG_DIR", "CI_ARTIFACT_DIR"):
        Path(env[key]).mkdir(parents=True, exist_ok=True, mode=0o700)
    Path(env["CI_PROGRESS_FILE"]).touch(mode=0o600)
    return env
