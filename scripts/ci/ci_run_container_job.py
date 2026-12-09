#!/usr/bin/env python3
"""Run the requested stages of a repository's own ``.ci`` scripts inside the Central-fixed .NET container (#1302).

Central installs nothing language-specific on the runner. It builds the fixed toolchain image from
``scripts/ci/dotnet-container/Dockerfile`` (pinned .NET SDK digest, Node/corepack, Helm and Python 3, every download
checksum-verified) and runs, per stage, the repository's tracked ``./.ci/<stage>.sh`` (no arguments; ``CI_HOST_OS=linux``) in it:

* the ladder is lint < build < test < full (the runner hierarchy, #1234); the stages run one after the other;
* a stage whose script is not tracked is ``skipped`` below the requested operation and fails the request when it is the
  requested operation itself (fail closed); a failed lint is a warning unless lint is the requested operation; after a
  failed build, test or full the later stages are not run (``skipped``, reason in the log);
* the container gets the Central ``CI_*`` variables, the ephemeral home, the source tree, the stage log directories and the
  host Docker socket (Testcontainers needs a daemon) with host networking; it never gets a ``CI_SECRET_*`` value;
* output is scrubbed line by line into ``<log-dir>/stage-<stage>.log`` (Loki streams push it); the Actions log gets status
  lines only. Results go to ``$GITHUB_OUTPUT`` as ``<stage>=passed|failed|skipped`` and ``request_ok``.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ci_run_job  # noqa: E402
import ci_run_stage  # noqa: E402
import ci_stage  # noqa: E402
import ci_validate_inputs  # noqa: E402

LADDER = ci_validate_inputs.DOTNET_HIERARCHY
SCRIPT = {"lint": ".ci/lint.sh", "build": ".ci/build.sh", "test": ".ci/test.sh", "full": ".ci/test-full.sh"}
IMAGE = "central-ci-dotnet:fixed"
PLATFORM = "linux/amd64"  # the one reviewed platform of the profile (the Dockerfile pins the amd64 Node and Helm builds)
DOCKER_SOCKET = "/var/run/docker.sock"
# The only host environment names the container sees (values are taken from the docker client's own environment, never put
# on the command line). CI_SECRET_* never reaches the child environment (ci_run_stage.child_environment).
PASSED_NAMES = ("CI_HOST_OS", "CI_HOST_CLASS", "CI_OPERATION", "CI_INPUTS_JSON", "CI_LOG_DIR", "CI_ARTIFACT_DIR",
                "CI_PROGRESS_FILE", "GIT_CONFIG_GLOBAL", "GIT_TERMINAL_PROMPT")


def tool_environment(home: str) -> dict:
    """Fixed, product-neutral tool settings: caches and tool homes live in the ephemeral home."""
    return {
        "HOME": home, "CI": "true", "DOTNET_NOLOGO": "1", "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
        "DOTNET_SKIP_FIRST_TIME_EXPERIENCE": "1", "DOTNET_CLI_HOME": f"{home}/.dotnet",
        "NUGET_PACKAGES": f"{home}/.nuget/packages", "COREPACK_HOME": f"{home}/.cache/corepack",
        "COREPACK_ENABLE_DOWNLOAD_PROMPT": "0", "npm_config_update_notifier": "false",
    }


def resolve_script(source: Path, stage: str):
    """The tracked ``.ci`` entrypoint of a stage, or None when the repository has none; fails closed on a bad file."""
    relative = SCRIPT[stage]
    mode = ci_stage._tracked(source, relative)
    if mode is None:
        return None
    path = source / relative
    if mode != "100755" or path.is_symlink() or not path.is_file():
        raise SystemExit(f"{relative} must be a tracked regular executable file (mode 100755)")
    return relative


def docker_run_argv(*, source: Path, work_dir: Path, home: str, relative: str, stage: str, uid: int, gid: int,
                    socket_gid: int, extra_env: dict) -> list:
    """The one fixed ``docker run`` of a stage. Paths are mounted at their host path so tools that hand paths to the
    host daemon (Testcontainers bind mounts) see the same location."""
    argv = ["docker", "run", "--rm", "--init", "--platform", PLATFORM, "--network", "host", "--user", f"{uid}:{gid}", "--group-add", str(socket_gid),
            "--security-opt", "no-new-privileges", "--name", f"central-ci-{stage}-{os.getpid()}",
            "-v", f"{source}:{source}", "-w", str(source),
            "-v", f"{work_dir}/logs:{work_dir}/logs", "-v", f"{work_dir}/artifacts:{work_dir}/artifacts",
            "-v", f"{work_dir}/progress.txt:{work_dir}/progress.txt",
            "-v", f"{home}:{home}", "-v", f"{DOCKER_SOCKET}:{DOCKER_SOCKET}"]
    for name in PASSED_NAMES:
        argv += ["-e", name]
    for name, value in {**tool_environment(home), **extra_env}.items():
        argv += ["-e", f"{name}={value}"]
    argv += [IMAGE, f"./{relative}"]  # no argument: the host OS is CI_HOST_OS, as on every other Central route
    return argv


def run_ladder(stages, top, commands, run_stage) -> dict:
    """Pure ladder logic: results per stage. ``commands`` maps a stage to its script or None; ``run_stage`` returns an exit code."""
    results = {}
    blocked = ""
    for stage in stages:
        if commands[stage] is None:
            results[stage] = "failed" if stage == top else "skipped"
            continue
        if blocked:
            results[stage] = "skipped"
            continue
        results[stage] = "passed" if run_stage(stage) == 0 else "failed"
        if results[stage] == "failed" and stage != "lint":
            blocked = stage
    return results


def request_ok(stages: list, results: dict, top: str) -> bool:
    return ci_run_job.request_ok(stages, results, top)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stages", required=True, help="JSON array of requested stages")
    parser.add_argument("--top", required=True)
    parser.add_argument("--source", default="source")
    parser.add_argument("--contract", required=True)
    parser.add_argument("--work-dir", required=True)
    parser.add_argument("--log-dir", required=True)
    parser.add_argument("--home", required=True)
    parser.add_argument("--git-config", default="")
    parser.add_argument("--s3-base", default="")
    parser.add_argument("--image-context", default=str(Path(__file__).resolve().parent / "dotnet-container"))
    args = parser.parse_args(argv)

    requested = json.loads(args.stages)
    stages = [s for s in LADDER if s in requested]
    if not stages or sorted(stages) != sorted(requested) or args.top not in LADDER:
        raise SystemExit("stages must be a non-empty subset of lint, build, test, full")
    contract = json.loads(Path(args.contract).read_text(encoding="utf-8"))
    options = json.loads(os.environ.get("CI_OPTIONS_JSON", "{}"))
    source = Path(args.source).resolve()
    work_dir = Path(args.work_dir).resolve()
    commands = {stage: resolve_script(source, stage) for stage in stages}
    namespace = dict(home=args.home, gradle_user_home="", git_config=args.git_config, host_os="linux", work_dir=str(work_dir))

    def env_for(stage: str) -> dict:
        return ci_run_stage.child_environment(argparse.Namespace(**namespace, stage=stage),
                                              ci_validate_inputs.stage_inputs(contract, stage, options))

    secrets = ci_run_stage.secrets_from_environment()
    logs = {stage: ci_run_stage.LogFile(Path(args.log_dir) / f"stage-{stage}.log", secrets) for stage in stages}

    def where(stage):
        return f" s3={args.s3_base}{stage}/" if args.s3_base else ""

    for stage in stages:
        ci_run_stage.status(f"stage {stage} started{where(stage)}")
        logs[stage].add(f"== stage {stage} (container script {commands[stage] or 'missing'}) ==\n".encode())
    for stage in stages:
        if commands[stage] is None:
            reason = "no tracked executable " + SCRIPT[stage]
            logs[stage].add(f"== stage {stage} {'failed' if stage == args.top else 'skipped'}: {reason} ==\n".encode())

    active = [s for s in stages if commands[s]]
    image_ok = True
    if active:
        code = ci_run_job.run_logged(["docker", "build", "--quiet", "--platform", PLATFORM, "--tag", IMAGE, args.image_context],
                                     source, env_for(active[0]), [logs[s] for s in active])
        image_ok = code == 0
        if not image_ok:
            for stage in active:
                logs[stage].add(b"== the fixed toolchain image could not be built ==\n")
    socket_gid = os.stat(DOCKER_SOCKET).st_gid if os.path.exists(DOCKER_SOCKET) else None
    if active and image_ok and socket_gid is None:
        image_ok = False
        for stage in active:
            logs[stage].add(f"== no Docker socket at {DOCKER_SOCKET}: the Testcontainers stages need the host daemon ==\n".encode())

    def run_stage(stage: str) -> int:
        if not image_ok:
            return 1
        command = docker_run_argv(source=source, work_dir=work_dir, home=args.home, relative=commands[stage], stage=stage,
                                  uid=os.getuid(), gid=os.getgid(), socket_gid=socket_gid, extra_env={})
        return ci_run_job.run_logged(command, source, env_for(stage), [logs[stage]])

    results = run_ladder(stages, args.top, commands, run_stage)
    for stage in stages:
        if results[stage] == "skipped" and commands[stage]:
            logs[stage].add(b"== stage skipped: an earlier stage of the ladder failed ==\n")
        logs[stage].add(f"== stage {stage} exit {1 if results[stage] == 'failed' else 0} ==\n".encode())
        logs[stage].close()
        outcome = {"passed": "ok", "failed": "failed", "skipped": "skipped"}[results[stage]]
        ci_run_stage.status(f"stage {stage} finished result={outcome}{where(stage)}")
    ok = request_ok(stages, results, args.top)
    ci_run_stage.status(f"request {'ok' if ok else 'failed'} lint_is_warning_only={args.top != 'lint'}")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            for stage in LADDER:
                handle.write(f"{stage}={results.get(stage, 'skipped')}\n")
            handle.write(f"request_ok={'true' if ok else 'false'}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
