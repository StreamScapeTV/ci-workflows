# Convention: .NET in a Linux container — workflow `ci-dotnet.yml`

Central installs **no language toolchain** for this workflow. It runs the repository's own tracked
`.ci/<stage>.sh` scripts inside a Central-fixed Linux container; the scripts own every product command
(`dotnet restore/build/test`, `corepack pnpm ...`, `helm lint`) and their own toolchain checks
(`ci_require dotnet|corepack|helm|python3`). A typical consumer has a .NET 10 backend and a Next.js web app.

| Operation (ladder) | Entrypoint | When it is missing |
| --- | --- | --- |
| `lint` | `.ci/lint.sh` | skipped below the requested operation, fails when `lint` is the requested operation |
| `build` | `.ci/build.sh` | same |
| `test` | `.ci/test.sh` | same |
| `full` | `.ci/test-full.sh` | same |
| `release` | none: publishes what `.ci/release.json` declares | fails with the missing file named |

The ladder is the runner hierarchy `lint < build < test < full` (ci-workflows #1234): a request for `test` runs
`lint`, `build` and `test` as stages, one after the other in ONE job (`dotnet / stages`). A failed `lint` is a warning
(reported, never fails a `build`/`test`/`full` request); a failed `build`, `test` or `full` stops the later stages (reported
`skipped`) and fails the request. There is no `ui-test` (the product's Playwright setup installs browser system packages as
root). A script must be a
tracked regular file with mode `100755`; anything else fails closed. The script is executed as `./.ci/<name>.sh` without arguments
(`CI_HOST_OS=linux`) with the usual `CI_HOST_OS`, `CI_OPERATION`, `CI_INPUTS_JSON`, `CI_LOG_DIR`, `CI_ARTIFACT_DIR`, `CI_PROGRESS_FILE`, `CI_HOST_CLASS`
(`docs/repository-ci.md`). Product scripts that already include the lower stages (a `test-full.sh` that calls `build.sh` and
`test.sh`) repeat that work unless the repository avoids it (see "Product scripts and repeated work").

## Operation `release`

`release` (ci-workflows #1302) runs the whole ladder `lint`, `build`, `test` and `full` in `dotnet / stages` (the top for the
decision is `full`: a failed lint is only a warning; a missing `.ci/test-full.sh` fails the request, so a release is never
published without the full gate) and then, only when that job succeeded, the same Central image+Helm release stage as
`ci-node.yml` and `ci-python.yml` (`ci-oci-release-stage.yml`, `actions/ci-release`, `scripts/ci/ci_release.py`; job `release / release`).
It is accepted **from an immutable tag only** (`is_tag true`; `plan` rejects a branch request) and the tag must equal the tracked
root `VERSION` (plain SemVer, `feature-specs/release.md`). The repository declares what to publish in the tracked
`.ci/release.json` (`schemaVersion` 1, one to four artifacts of exactly `image`, `chart`, `chart_path`, `dockerfile`, `context`;
see `docs/ci-conventions/node.md`). The stage builds each image and chart without the registry write credential, then publishes
`git.faruqi.dev/mimranfaruqi/<image>:<VERSION>` and `oci://git.faruqi.dev/mimranfaruqi/helm-charts/<chart>:<VERSION>`
immutably (an existing version fails the run), reads the result back authenticated and writes `release-evidence.json`. The
repository's own `.ci/release.sh`, if any, is not used by this route. The image build is a Docker build of the declared
Dockerfile on the runner, not inside the fixed toolchain container.

## The fixed toolchain profile

`scripts/ci/dotnet-container/Dockerfile` is the only profile. It is not a repository input (no image, script path, command,
environment map or runner selector can be supplied by a caller or a repository):

- base image `mcr.microsoft.com/dotnet/sdk@sha256:aff8e56307cc...` (.NET 10 SDK on Ubuntu 24.04, pinned by digest),
- Node 22.23.2 with `corepack enable` (tarball SHA-256 verified), Helm 3.18.6 (SHA-256 verified), `python3`, `jq`, `git`,
- `linux/amd64` only. Product package managers (pnpm) are pinned by the product (`packageManager`) and fetched by corepack.

The job gets the image from the toolchain-image cache (below) or, on a miss, builds it once per run (`docker build`, no registry push)
and runs each stage with
`docker run --rm --network host --user <runner uid:gid> --group-add <docker socket gid> --security-opt no-new-privileges`.
Bumping a pin is a reviewed Central change to the Dockerfile and this page.

## Docker for Testcontainers

The INT harnesses (PostgreSQL via Testcontainers) need a Docker daemon. The stage container mounts the **host Docker socket**
(`/var/run/docker.sock`) and uses host networking, so Testcontainers starts sibling containers on the runner's daemon and reaches
their mapped ports on `localhost`. The source tree, stage log directories and the ephemeral home are mounted at their host
paths so bind mounts handed to the daemon resolve. The runner VM is ephemeral and the socket is root-equivalent on it, which is
acceptable only because the scripts are the reviewed repository's own; a self-hosted label must therefore be a disposable or
dedicated Linux runner with Docker (the existing `ubuntu-latest` and `ubuntu-latest-xl` labels).

## What the container sees

The child environment of `ci_run_stage.py` (no `CI_SECRET_*`, no Actions runtime tokens), the ephemeral home with the
registry/Git credential files the other Central workflows already give product scripts (as in Node, Gradle), the source tree, the
`CI_LOG_DIR`/`CI_ARTIFACT_DIR`/`CI_PROGRESS_FILE` paths and the Docker socket. Fixed tool settings (`DOTNET_CLI_HOME`,
`COREPACK_HOME`, telemetry off) live in the ephemeral home; `NUGET_PACKAGES` and the pnpm store (`pnpm_config_store_dir`, plus `npm_config_store_dir` for older pnpm) point at the
persistent cache directories below, mounted at their host path under `<runner temp>/ci-work/cache/`.

## Caches (owner decision 10 Dec 2026: cache the .NET route, keep the shared 10 GB budget safe)

The GitHub Actions cache of `StreamScapeTV/ci-workflows` is shared by every Central route (all runs are `workflow_dispatch` on `main`),
10 GB in total and already mostly used by Gradle, Android and Apple. The .NET route therefore adds **at most ~1.2 GB** and follows
rules that make an entry unable to churn the others (`actions/ci-cache`, `scripts/ci/ci_cache.py`, kinds `dotnet-*`):

| Kind | Key (pure content hash: no day, slot, commit or branch) | Contents | Hard cap enforced before a save | Expected stored size |
| --- | --- | --- | --- | --- |
| `dotnet-image` | `ci-dotnet-image-v1-<os>-<arch>-<sha256 of scripts/ci/dotnet-container/Dockerfile>` (shared by all .NET repositories) | `docker save` of the toolchain image, zstd | 500 MB file | ~480 MB (SDK base layers 359 MB compressed + Node, Helm, apt) |
| `dotnet-nuget` | `ci-dotnet-nuget-v1-<os>-<arch>-<repo hash>-<sha256 of the repository's Directory.Packages.props, packages.lock.json, nuget.config, global.json>` (project files when there is no props/lock file) | NuGet global packages | 600 MB uncompressed | ~150-300 MB |
| `dotnet-pnpm` | `ci-dotnet-pnpm-v1-<os>-<arch>-<repo hash>-<sha256 of every pnpm-lock.yaml>` | pnpm content-addressed store | 700 MB uncompressed | ~150-250 MB |

- **Save rule**: only a run on the repository's integration branch (not a tag, not a pull request or agent branch) saves, only when the
  request succeeded, and only when the exact key does not exist yet (`lookup-only` check). There is never a `-partial` entry (`save_partial: "false"`).
  So there is at most one entry per key, and a lockfile or Dockerfile change on the integration branch creates exactly one new entry.
- **Restore rule**: every run restores the exact key. A non-integration run (agent branch, tag) additionally falls back to the repository
  prefix of the package caches (the newest entry of the repository) and never saves; the integration-branch run restores the exact key
  only, so an entry never accumulates the packages of earlier lockfiles. The image has no prefix fallback (a different Dockerfile is a
  different toolchain).
- **Guard**: a save is skipped, with a warning in the stage log, when the directory has a symlink, a configured credential value or more
  bytes than its cap. A repository without NuGet/pnpm lock inputs simply has no such cache. A cache problem never fails a request
  (a missing archive is a rebuild; a missing package cache is a download).
- **Image**: `ci_run_container_job.py` loads `image/central-ci-dotnet-fixed.tar.zst` (`zstd -dc | docker load`) when restored and builds
  the Dockerfile only on a miss; only the run that may save (`--image-cache-write`) archives the fresh image.
- **Not cached**: Docker layers of the repository's own images, the Testcontainers images (pulled by the runner's daemon), the .NET HTTP cache, corepack's pnpm binary,
  build outputs (`bin/`, `obj/`, `.next`).
- Superseded entries are not pruned by this route (nothing here deletes caches); GitHub evicts entries unused for 7 days.

## Product scripts and repeated work

All stages run in one job on the same mounted source tree, so a higher `.ci` script that calls the lower ones repeats their work.
The repository decides how to avoid it; the reference approach (IncomeTax `.ci/lib.sh`) is a gitignored same-tree marker: a stage that
passed records a fingerprint of the exact tree (commit, tracked diff, untracked files), and a later stage reuses its output only
while the fingerprint matches, so a standalone local run still does everything.

## Profile entry

`runner_config.ci.remote = {"workflow": "ci-dotnet.yml", "operations": {"build": {"options": {}}, "test": {"options": {}}, "full": {"options": {}}, "release": {"options": {}}}}`
(lint only when the repository has `.ci/lint.sh`; `release` only for a repository with `.ci/release.json`). Options are the reviewed semantic fields of
`contracts/repository-ci-v1.json` (`build_configuration`, `test_selectors`, `product_target`).

## Where the output goes

As the Node and Python workflows: the stage output goes only to the Loki stage log (labels `project`, `request_id`, `stage`) and never to
the Actions log; the Actions step shows status lines (`== stage <name> started ==`, `== stage <name> finished result=... ==`) and the
job carries the static steps `stage <op> requested|passed|failed|skipped` that ci-broker reads.
