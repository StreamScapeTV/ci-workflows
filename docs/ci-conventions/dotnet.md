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
| `ui-test` | `.ci/test-ui.sh` (outside the ladder, below) | fails with the missing file named |
| `release` | none: publishes what `.ci/release.json` declares, after the optional `.ci/production-backup-rehearsal.sh` gate | fails with the missing file named |

The ladder is the runner hierarchy `lint < build < test < full` (ci-workflows #1234): a request for `test` runs
`lint`, `build` and `test` as stages, one after the other in ONE job (`dotnet / stages`). A failed `lint` is a warning
(reported, never fails a `build`/`test`/`full` request); a failed `build`, `test` or `full` stops the later stages (reported
`skipped`) and fails the request. A script must be a
tracked regular file with mode `100755`; anything else fails closed. The script is executed as `./.ci/<name>.sh` without arguments
(`CI_HOST_OS=linux`) with the usual `CI_HOST_OS`, `CI_OPERATION`, `CI_INPUTS_JSON`, `CI_LOG_DIR`, `CI_ARTIFACT_DIR`, `CI_PROGRESS_FILE`, `CI_HOST_CLASS`
(`docs/repository-ci.md`). Product scripts that already include the lower stages (a `test-full.sh` that calls `build.sh` and
`test.sh`) repeat that work unless the repository avoids it (see "Product scripts and repeated work").

## Operation `ui-test` (ci-workflows #1303)

`ui-test` is its own operation outside the ladder, as in the other ecosystems: it runs **only** the tracked `.ci/test-ui.sh` as the one
stage `ui-test` (never `lint`, `build`, `test` or `full` before it, and never as part of `release`; a request mixing it with ladder
stages is refused). It needs no earlier stage because the product's browser suite starts its own API and web servers (a Playwright
`webServer` that runs `dotnet run`/`next dev`). It runs in the same fixed container as the ladder (Node 22, corepack/pnpm, Docker
socket for Testcontainers/PostgreSQL, runner uid, `no-new-privileges`), with the same NuGet and pnpm caches (no new cache entry) and
the same Loki stage log (`stage=ui-test`); the job carries the static steps `stage ui-test requested|passed|failed|skipped`. A missing
`.ci/test-ui.sh` fails the request. Accepted options are the reviewed `ui-test` fields of the contract (`product_target`, `ui_mode`,
`test_selectors`). Nothing is uploaded: Playwright output written to `CI_ARTIFACT_DIR` is discarded with the job; the stage log is the evidence.

Playwright needs the Chromium system libraries and the browser binary. The fixed image installs the **system libraries** as root at
build time (`playwright install-deps chromium`, Playwright pinned by `ARG PLAYWRIGHT_VERSION`, which must equal the product's
`@playwright/test`; currently 1.63.0). The **Chromium binary** is downloaded at run time by the repository's own script
(`playwright install chromium`, into the ephemeral home); no browser is baked into the image. A stage runs as the runner uid without
sudo, so a script must not call `playwright install --with-deps` on this route (it needs root); it runs `playwright install chromium`
there (`--with-deps` stays for a local run as root or with sudo; the product chooses, for example from `/.dockerenv`).

## Operation `release`

`release` (ci-workflows #1302) never includes `ui-test`; it runs the whole ladder `lint`, `build`, `test` and `full` in `dotnet / stages` (the top for the
decision is `full`: a failed lint is only a warning; a missing `.ci/test-full.sh` fails the request, so a release is never
published without the full gate) and then, only when that job succeeded, the production-backup rehearsal gate (below) and then the same Central image+Helm release stage as
`ci-node.yml` and `ci-python.yml` (`ci-oci-release-stage.yml`, `actions/ci-release`, `scripts/ci/ci_release.py`; job `release / release`).
It is accepted **from an immutable tag only** (`is_tag true`; `plan` rejects a branch request) and the tag must equal the tracked
root `VERSION` (plain SemVer, `feature-specs/release.md`). The repository declares what to publish in the tracked
`.ci/release.json` (`schemaVersion` 1, one to four artifacts of exactly `image`, `chart`, `chart_path`, `dockerfile`, `context`;
see `docs/ci-conventions/node.md`). The stage builds each image and chart without the registry write credential, then publishes
`git.faruqi.dev/mimranfaruqi/<image>:<VERSION>` and `oci://git.faruqi.dev/mimranfaruqi/helm-charts/<chart>:<VERSION>`
immutably (an existing version fails the run), reads the result back authenticated and writes `release-evidence.json`. The
repository's own `.ci/release.sh`, if any, is not used by this route (the rehearsal gate is a separate Central job, not a hook of `release.sh`). The image build is a Docker build of the declared
Dockerfile on the runner, not inside the fixed toolchain container.

## Production-backup rehearsal gate (before publication)

Job `rehearsal` (`ci-dotnet-rehearsal-stage.yml`, `scripts/ci/ci_run_dotnet_rehearsal.py`) runs only for operation `release`, after the
whole ladder passed and before the image+Helm stage; the `release` job `needs` it and starts only when it succeeded, so a failing
rehearsal publishes nothing.

- **Opt-in per repository**: it executes only when the tagged source tracks `.ci/production-backup-rehearsal.sh`. Without it the job
  reports `rehearsal skipped`, succeeds and the release proceeds as before. A tracked file that is not a regular `100755` file fails closed.
- **Execution**: the same fixed container as the stages (`docker_run_argv`: host network, host Docker socket for a throwaway PostgreSQL,
  runner uid, `no-new-privileges`), `./.ci/production-backup-rehearsal.sh` without arguments, `CI_OPERATION=release`. Repository code owns
  backup selection, restore, migrations, application health and cleanup; the host needs the repository's own tools (it may fetch checksummed
  tools itself). The Docker image build of the release stage is a separate later job.
- **Interface to the script**: exit `0` passes; any other exit code fails the gate and the release.
- **Credential**: read-only backup-store access, from the Central secrets `BACKUP_S3_ENDPOINT`, `BACKUP_S3_BUCKET`,
  `BACKUP_S3_ACCESS_KEY_ID`, `BACKUP_S3_SECRET_ACCESS_KEY` (all four required once the script exists; the gate fails closed and names
  the missing variables, never a value) and `BACKUP_S3_REGION` (optional). They are the same secrets as the `backup_s3_read` capability of
  `repository.yml` (`docs/repository-ci.md`) and must be read-only; a write-capable credential must not be stored under these names. They
  reach exactly one step, `Run the rehearsal ...`, as `CI_SECRET_BACKUP_S3_*` (so every value is redacted from the log) and are handed to the
  script as `CI_BACKUP_S3_ENDPOINT`, `CI_BACKUP_S3_BUCKET`, `CI_BACKUP_S3_REGION`, `CI_BACKUP_S3_ACCESS_KEY_ID` and
  `CI_BACKUP_S3_SECRET_ACCESS_KEY` through the environment of the `docker run` client (named without value on its command line). The ladder
  stages, the `release` job and `ci-dotnet-stage.yml` never receive them.
- **Logs**: Loki stream `stage=rehearsal`; the Actions log shows status lines and the static steps `rehearsal passed|failed|skipped`.
- **Not changed**: the ci-broker workflow allow-list (the new file is a reusable workflow called by `ci-dotnet.yml`) and the cache rules (the
  gate job saves and restores no cache; its toolchain image is built once more).

## The fixed toolchain profile

`scripts/ci/dotnet-container/Dockerfile` is the only profile. It is not a repository input (no image, script path, command,
environment map or runner selector can be supplied by a caller or a repository):

- base image `mcr.microsoft.com/dotnet/sdk@sha256:aff8e56307cc...` (.NET 10 SDK on Ubuntu 24.04, pinned by digest),
- Node 22.23.2 with `corepack enable` (tarball SHA-256 verified), Helm 3.18.6 (SHA-256 verified), the Docker CLI 29.10.1 (static client binary only, SHA-256 verified; it uses the runner's daemon through the mounted socket for `docker run` of test containers), `python3`, `jq`, `git`,
- the Chromium system libraries for Playwright 1.63.0 (`install-deps chromium`, for `ui-test`; about +150-250 MB uncompressed image, every run builds the image so the build takes correspondingly longer),
- `linux/amd64` only. Product package managers (pnpm) are pinned by the product (`packageManager`) and fetched by corepack.

The job builds the image once per run (`docker build`, no registry push; a toolchain-image cache of ~440 MB showed no measurable
gain in the income-tax proof runs and was dropped to save shared cache space, owner 10 Dec 2026)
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
10 GB in total and already mostly used by Gradle, Android and Apple. The .NET route therefore adds only the NuGet and pnpm caches (**about 0.35 GB** for income-tax; the toolchain-image cache was dropped) and follows
rules that make an entry unable to churn the others (`actions/ci-cache`, `scripts/ci/ci_cache.py`, kinds `dotnet-*`):

| Kind | Key (pure content hash: no day, slot, commit or branch) | Contents | Hard cap enforced before a save | Expected stored size |
| --- | --- | --- | --- | --- |
| `dotnet-nuget` | `ci-dotnet-nuget-v1-<os>-<arch>-<repo hash>-<sha256 of the repository's Directory.Packages.props, packages.lock.json, nuget.config, global.json>` (project files when there is no props/lock file) | NuGet global packages | 600 MB uncompressed | ~150-300 MB |
| `dotnet-pnpm` | `ci-dotnet-pnpm-v1-<os>-<arch>-<repo hash>-<sha256 of every pnpm-lock.yaml>` | pnpm content-addressed store | 700 MB uncompressed | ~150-250 MB |

- **Save rule**: only a run on the repository's integration branch (not a tag, not a pull request or agent branch) saves, only when the
  request succeeded, and only when the exact key does not exist yet (`lookup-only` check). There is never a `-partial` entry (`save_partial: "false"`).
  So there is at most one entry per key, and a lockfile change on the integration branch creates exactly one new entry.
- **Restore rule**: every run restores the exact key. A non-integration run (agent branch, tag) additionally falls back to the repository
  prefix of the package caches (the newest entry of the repository) and never saves; the integration-branch run restores the exact key
  only, so an entry never accumulates the packages of earlier lockfiles.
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

`runner_config.ci.remote = {"workflow": "ci-dotnet.yml", "operations": {"build": {"options": {}}, "test": {"options": {}}, "full": {"options": {}}, "ui-test": {"options": {}}, "release": {"options": {}}}}`
(lint only when the repository has `.ci/lint.sh`; `ui-test` only when it has `.ci/test-ui.sh`; `release` only for a repository with `.ci/release.json`). Options are the reviewed semantic fields of
`contracts/repository-ci-v1.json` (`build_configuration`, `test_selectors`, `product_target`).

## Where the output goes

As the Node and Python workflows: the stage output goes only to the Loki stage log (labels `project`, `request_id`, `stage`) and never to
the Actions log; the Actions step shows status lines (`== stage <name> started ==`, `== stage <name> finished result=... ==`) and the
job carries the static steps `stage <op> requested|passed|failed|skipped` that ci-broker reads.
