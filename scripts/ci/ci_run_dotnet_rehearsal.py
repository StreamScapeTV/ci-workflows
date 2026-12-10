#!/usr/bin/env python3
"""Run the repository's production-backup rehearsal gate before a .NET release is published (ci-workflows, IncomeTax #329).

Opt-in per repository: the gate runs only when ``.ci/production-backup-rehearsal.sh`` is a tracked file; a repository
without it gets ``rehearsal=skipped`` and is unaffected. When it is tracked it must be a regular executable file (mode
100755), otherwise the gate fails closed.

The script runs exactly as a stage does (``ci_run_container_job.docker_run_argv``): the Central-fixed .NET container, host
networking, the host Docker socket for a throwaway PostgreSQL, no arguments. The only addition is the read-only backup
store credential, projected as the five ``CI_BACKUP_S3_*`` variables:

* the values arrive as ``CI_SECRET_BACKUP_S3_*`` (so every value is redacted from the log like any Central secret),
  are placed in the environment of the ``docker run`` client only and are named without value on its command line
  (``-e NAME``); they never appear in argv, in ``CI_INPUTS_JSON`` or in any other stage;
* ``ENDPOINT``, ``BUCKET``, ``ACCESS_KEY_ID`` and ``SECRET_ACCESS_KEY`` must be non-empty (fail closed, the missing names
  are logged, never a value); ``REGION`` may be empty;
* exit 0 is a pass; any other exit code fails the gate and therefore the release (nothing is published).

Results go to ``$GITHUB_OUTPUT`` as ``rehearsal=passed|failed|skipped``; the process exits 0 on skipped and passed and 1 on failed.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ci_run_container_job as container  # noqa: E402
import ci_run_job  # noqa: E402
import ci_run_stage  # noqa: E402
import ci_stage  # noqa: E402

SCRIPT = ".ci/production-backup-rehearsal.sh"
STAGE = "rehearsal"
REQUIRED = ("ENDPOINT", "BUCKET", "ACCESS_KEY_ID", "SECRET_ACCESS_KEY")
OPTIONAL = ("REGION",)
SECRET_PREFIX = "CI_SECRET_BACKUP_S3_"
PASSED_PREFIX = "CI_BACKUP_S3_"
NAMES = tuple(PASSED_PREFIX + name for name in (*REQUIRED, *OPTIONAL))


def resolve_script(source: Path):
    """The tracked rehearsal entrypoint, None when the repository has none (gate skipped); fails closed on a bad file."""
    mode = ci_stage._tracked(source, SCRIPT)
    if mode is None:
        return None
    path = source / SCRIPT
    if mode != "100755" or path.is_symlink() or not path.is_file():
        raise SystemExit(f"{SCRIPT} must be a tracked regular executable file (mode 100755)")
    return SCRIPT


def backup_credentials(environ) -> tuple:
    """(values for the docker client environment keyed by CI_BACKUP_S3_*, names of missing required values)."""
    values = {PASSED_PREFIX + name: environ.get(SECRET_PREFIX + name, "") for name in (*REQUIRED, *OPTIONAL)}
    missing = [PASSED_PREFIX + name for name in REQUIRED if not values[PASSED_PREFIX + name]]
    return values, missing


def socket_gid():
    """The group of the host Docker socket, None when there is no socket."""
    return os.stat(container.DOCKER_SOCKET).st_gid if os.path.exists(container.DOCKER_SOCKET) else None


def write_output(result: str) -> None:
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"rehearsal={result}\n")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", default="source")
    parser.add_argument("--work-dir", required=True)
    parser.add_argument("--log-dir", required=True)
    parser.add_argument("--home", required=True)
    parser.add_argument("--git-config", default="")
    parser.add_argument("--s3-base", default="")
    parser.add_argument("--image-context", default=str(Path(__file__).resolve().parent / "dotnet-container"))
    args = parser.parse_args(argv)

    source = Path(args.source).resolve()
    work_dir = Path(args.work_dir).resolve()
    relative = resolve_script(source)
    where = f" s3={args.s3_base}{STAGE}/" if args.s3_base else ""
    if relative is None:
        ci_run_stage.status(f"stage {STAGE} skipped: no tracked {SCRIPT}")
        write_output("skipped")
        return 0

    secrets = ci_run_stage.secrets_from_environment()
    log = ci_run_stage.LogFile(Path(args.log_dir) / f"stage-{STAGE}.log", secrets)
    ci_run_stage.status(f"stage {STAGE} started{where}")
    log.add(f"== stage {STAGE} (container script {relative}) ==\n".encode())

    def finish(code: int) -> int:
        log.add(f"== stage {STAGE} exit {code} ==\n".encode())
        log.close()
        ci_run_stage.status(f"stage {STAGE} finished result={'ok' if code == 0 else 'failed'}{where}")
        write_output("passed" if code == 0 else "failed")
        return 0 if code == 0 else 1

    credentials, missing = backup_credentials(os.environ)
    if missing:
        log.add(f"== the production-backup rehearsal needs {', '.join(missing)}: create the Central secrets BACKUP_S3_ENDPOINT, "
                f"BACKUP_S3_BUCKET, BACKUP_S3_ACCESS_KEY_ID and BACKUP_S3_SECRET_ACCESS_KEY (read-only) ==\n".encode())
        return finish(1)

    namespace = argparse.Namespace(home=args.home, gradle_user_home="", git_config=args.git_config, host_os="linux",
                                   work_dir=str(work_dir), stage="release")
    env = ci_run_stage.child_environment(namespace, {"schemaVersion": 1, "inputs": {}})
    if not container.prepare_image(context=args.image_context, cache_dir="", write=False, source=source, env=env, logs=[log]):
        log.add(b"== the fixed toolchain image could not be built ==\n")
        return finish(1)
    gid = socket_gid()
    if gid is None:
        log.add(f"== no Docker socket at {container.DOCKER_SOCKET}: the rehearsal needs the host daemon ==\n".encode())
        return finish(1)
    command = container.docker_run_argv(source=source, work_dir=work_dir, home=args.home, relative=relative, stage=STAGE,
                                        uid=os.getuid(), gid=os.getgid(), socket_gid=gid,
                                        extra_env={}, passed_names=NAMES)
    code = ci_run_job.run_logged(command, source, {**env, **credentials}, [log])
    return finish(0 if code == 0 else 1)


if __name__ == "__main__":
    raise SystemExit(main())
