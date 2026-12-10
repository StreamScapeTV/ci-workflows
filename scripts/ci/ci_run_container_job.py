#!/usr/bin/env python3
"""Run the requested stages of a repository's own ``.ci`` scripts inside the Central-fixed .NET container (#1302).

Central installs nothing language-specific on the runner. It builds the fixed toolchain image from
``scripts/ci/dotnet-container/Dockerfile`` (pinned .NET SDK digest, Node/corepack, Helm and Python 3, every download
checksum-verified) and runs, per stage, the repository's tracked ``./.ci/<stage>.sh`` (no arguments; ``CI_HOST_OS=linux``) in it:

* the ladder is lint < build < test (the runner hierarchy, #1234; test is the whole suite, #1304); the stages run one after the other; ``ui-test``
  (#1303) is its own operation outside the ladder (one stage, ``.ci/test-ui.sh``; it needs no earlier stage because the
  browser suite starts its own API and web servers) and runs in the same fixed image;
* a stage whose script is not tracked is ``skipped`` below the requested operation and fails the request when it is the
  requested operation itself (fail closed); a failed lint is a warning unless lint is the requested operation; after a
  failed build or test the later stages are not run (``skipped``, reason in the log);
* the container gets the Central ``CI_*`` variables, the ephemeral home, the source tree, the stage log directories and the
  host Docker socket (Testcontainers needs a daemon) with host networking; it never gets a ``CI_SECRET_*`` value;
* caches (``--cache-dir``, ci-workflows #1302, rules in docs/ci-conventions/dotnet.md): the NuGet packages and the pnpm store
  live in two persistent directories under it, mounted at their host path and selected by ``NUGET_PACKAGES`` and
  ``npm_config_store_dir`` (restored/saved by actions/ci-cache, integration branch only). The toolchain image is loaded from
  ``<cache-dir>/image/<tag>.tar.zst`` when the restore step supplied it and built (``docker build``) only on a miss; with
  ``--image-cache-write`` a freshly built image is saved there for the cache save step. A cache problem never fails a stage;
  the image is simply built;
* output is scrubbed line by line into ``<log-dir>/stage-<stage>.log`` (Loki streams push it); the Actions log gets status
  lines only. Results go to ``$GITHUB_OUTPUT`` as ``<stage>=passed|failed|skipped`` and ``request_ok``.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ci_run_job  # noqa: E402
import ci_run_stage  # noqa: E402
import ci_stage  # noqa: E402
import ci_validate_inputs  # noqa: E402

LADDER = ci_validate_inputs.DOTNET_HIERARCHY
STAGES = (*LADDER, "ui-test")  # every stage this runner knows; ui-test is outside the ladder (#1303)
SCRIPT = {"lint": ".ci/lint.sh", "build": ".ci/build.sh", "test": ".ci/test.sh",
          "ui-test": ".ci/test-ui.sh"}
IMAGE = "central-ci-dotnet:fixed"
IMAGE_ARCHIVE = "central-ci-dotnet-fixed.tar.zst"  # <cache-dir>/image/ (zstd of `docker save`, one file)
PLATFORM = "linux/amd64"  # the one reviewed platform of the profile (the Dockerfile pins the amd64 Node and Helm builds)
DOCKER_SOCKET = "/var/run/docker.sock"
# The only host environment names the container sees (values are taken from the docker client's own environment, never put
# on the command line). CI_SECRET_* never reaches the child environment (ci_run_stage.child_environment).
PASSED_NAMES = ("CI_HOST_OS", "CI_HOST_CLASS", "CI_OPERATION", "CI_INPUTS_JSON", "CI_LOG_DIR", "CI_ARTIFACT_DIR",
                "CI_PROGRESS_FILE", "GIT_CONFIG_GLOBAL", "GIT_TERMINAL_PROMPT")


def cache_dirs(cache_dir: str) -> dict:
    """The persistent package-cache directories under the cache root ({} without a cache root)."""
    if not cache_dir:
        return {}
    return {"nuget": f"{cache_dir}/nuget", "pnpm": f"{cache_dir}/pnpm-store"}


def tool_environment(home: str, cache_dir: str = "") -> dict:
    """Fixed, product-neutral tool settings: tool homes live in the ephemeral home; the NuGet packages and the pnpm store
    live in the persistent cache directories when there are any."""
    caches = cache_dirs(cache_dir)
    environment = {
        "HOME": home, "CI": "true", "DOTNET_NOLOGO": "1", "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
        "DOTNET_SKIP_FIRST_TIME_EXPERIENCE": "1", "DOTNET_CLI_HOME": f"{home}/.dotnet",
        "NUGET_PACKAGES": f"{home}/.nuget/packages", "COREPACK_HOME": f"{home}/.cache/corepack",
        "COREPACK_ENABLE_DOWNLOAD_PROMPT": "0", "npm_config_update_notifier": "false",
    }
    if caches:
        environment["NUGET_PACKAGES"] = caches["nuget"]
        # pnpm 11+ reads its settings from pnpm_config_* (npm_config_* only for npm settings), pnpm 9/10 from npm_config_*:
        # the first proof run (#1302) saved no pnpm cache because only the npm_config_ name was set and the store stayed elsewhere.
        environment["pnpm_config_store_dir"] = caches["pnpm"]
        environment["npm_config_store_dir"] = caches["pnpm"]
    return environment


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
                    socket_gid: int, extra_env: dict, cache_dir: str = "", passed_names: tuple = ()) -> list:
    """The one fixed ``docker run`` of a stage. Paths are mounted at their host path so tools that hand paths to the
    host daemon (Testcontainers bind mounts) see the same location."""
    argv = ["docker", "run", "--rm", "--init", "--platform", PLATFORM, "--network", "host", "--user", f"{uid}:{gid}", "--group-add", str(socket_gid),
            "--security-opt", "no-new-privileges", "--name", f"central-ci-{stage}-{os.getpid()}",
            "-v", f"{source}:{source}", "-w", str(source),
            "-v", f"{work_dir}/logs:{work_dir}/logs", "-v", f"{work_dir}/artifacts:{work_dir}/artifacts",
            "-v", f"{work_dir}/progress.txt:{work_dir}/progress.txt",
            "-v", f"{home}:{home}", "-v", f"{DOCKER_SOCKET}:{DOCKER_SOCKET}"]
    for directory in cache_dirs(cache_dir).values():
        argv += ["-v", f"{directory}:{directory}"]
    for name in (*PASSED_NAMES, *passed_names):  # a name without value: the docker client reads it from its own environment
        argv += ["-e", name]
    for name, value in {**tool_environment(home, cache_dir), **extra_env}.items():
        argv += ["-e", f"{name}={value}"]
    argv += [IMAGE, f"./{relative}"]  # no argument: the host OS is CI_HOST_OS, as on every other Central route
    return argv


def prepare_image(*, context: str, cache_dir: str, write: bool, source: Path, env: dict, logs: list) -> bool:
    """Make the fixed toolchain image available: load the cached archive, else build it (and archive it when asked)."""
    archive = Path(cache_dir) / "image" / IMAGE_ARCHIVE if cache_dir else None
    zstd = shutil.which("zstd")
    if archive is not None and zstd and archive.is_file():
        for log in logs:
            log.add(b"== toolchain image: loading the cached archive (no rebuild) ==\n")
        loaded = ci_run_job.run_logged(["bash", "-c", 'set -o pipefail; zstd -dc "$1" | docker load', "load", str(archive)],
                                       source, env, logs)
        if loaded == 0 and ci_run_job.run_logged(["docker", "image", "inspect", IMAGE], source, env, logs) == 0:
            return True
        for log in logs:
            log.add(b"== toolchain image: the cached archive could not be loaded; building it ==\n")
    code = ci_run_job.run_logged(["docker", "build", "--quiet", "--platform", PLATFORM, "--tag", IMAGE, context], source, env, logs)
    if code != 0:
        return False
    if write and archive is not None and zstd:
        archive.parent.mkdir(parents=True, exist_ok=True)
        part = archive.with_name(archive.name + ".part")
        saved = ci_run_job.run_logged(["bash", "-c", 'set -o pipefail; docker save "$1" | zstd -T0 -3 -q -f -o "$2"', "save", IMAGE, str(part)],
                                      source, env, logs)
        if saved == 0:
            part.replace(archive)  # an interrupted save never leaves a half archive under the cached name
            for log in logs:
                log.add(b"== toolchain image: archived for the integration-branch cache ==\n")
        else:
            part.unlink(missing_ok=True)
    return True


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
    parser.add_argument("--cache-dir", default="", help="root of the persistent NuGet/pnpm/image caches (empty: no caches)")
    parser.add_argument("--image-cache-write", action="store_true",
                        help="archive a freshly built toolchain image under the cache dir (integration branch, exact key missing)")
    parser.add_argument("--image-context", default=str(Path(__file__).resolve().parent / "dotnet-container"))
    args = parser.parse_args(argv)

    requested = json.loads(args.stages)
    stages = [s for s in STAGES if s in requested]
    if not stages or sorted(stages) != sorted(requested) or args.top not in STAGES or ("ui-test" in stages and stages != ["ui-test"]):
        raise SystemExit("stages must be a non-empty subset of lint, build, test, or exactly ui-test")
    stages, off = ci_stage.split_lint(stages)
    if off:
        print("lint is switched off: stage skipped", flush=True)
        ci_stage.report_lint_off(off, ok=not stages)
        if not stages:
            return 0
    contract = json.loads(Path(args.contract).read_text(encoding="utf-8"))
    options = json.loads(os.environ.get("CI_OPTIONS_JSON", "{}"))
    source = Path(args.source).resolve()
    work_dir = Path(args.work_dir).resolve()
    commands = {stage: resolve_script(source, stage) for stage in stages}
    namespace = dict(home=args.home, gradle_user_home="", git_config=args.git_config, host_os="linux", work_dir=str(work_dir))

    def env_for(stage: str) -> dict:
        return ci_run_stage.child_environment(argparse.Namespace(**namespace, stage=stage),
                                              ci_validate_inputs.stage_inputs(contract, stage, options))

    cache_dir = str(Path(args.cache_dir).resolve()) if args.cache_dir else ""
    for directory in cache_dirs(cache_dir).values():
        Path(directory).mkdir(parents=True, exist_ok=True)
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
        image_ok = prepare_image(context=args.image_context, cache_dir=cache_dir, write=args.image_cache_write, source=source,
                                 env=env_for(active[0]), logs=[logs[s] for s in active])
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
                                  uid=os.getuid(), gid=os.getgid(), socket_gid=socket_gid, extra_env={}, cache_dir=cache_dir)
        return ci_run_job.run_logged(command, source, env_for(stage), [logs[stage]])

    results = run_ladder(stages, args.top, commands, run_stage)
    pnpm_dir = cache_dirs(cache_dir).get("pnpm")
    if pnpm_dir and active:  # make an ignored store setting visible in the log instead of a silent skipped cache save
        count = sum(1 for _ in Path(pnpm_dir).rglob("*") if _.is_file())
        logs[active[-1]].add(f"== pnpm-store: {count} file(s) in the cache directory ==\n".encode())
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
            for stage in STAGES:
                handle.write(f"{stage}={results.get(stage, 'skipped')}\n")
            handle.write(f"request_ok={'true' if ok else 'false'}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
