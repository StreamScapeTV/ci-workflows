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

The ladder is the runner hierarchy `lint < build < test < full` (ci-workflows #1234): a request for `test` runs
`lint`, `build` and `test` as stages, one after the other in ONE job (`dotnet / stages`). A failed `lint` is a warning
(reported, never fails a `build`/`test`/`full` request); a failed `build`, `test` or `full` stops the later stages (reported
`skipped`) and fails the request. There is no `ui-test` (the product's Playwright setup installs browser system packages as
root) and no `release` (a release is the reviewed Central image+Helm route, `feature-specs/release.md`). A script must be a
tracked regular file with mode `100755`; anything else fails closed. The script is executed as `./.ci/<name>.sh` without arguments
(`CI_HOST_OS=linux`) with the usual `CI_HOST_OS`, `CI_OPERATION`, `CI_INPUTS_JSON`, `CI_LOG_DIR`, `CI_ARTIFACT_DIR`, `CI_PROGRESS_FILE`, `CI_HOST_CLASS`
(`docs/repository-ci.md`). Product scripts that already include the lower stages (a `test-full.sh` that calls `build.sh` and
`test.sh`) simply repeat that work; the repository decides whether to slim the higher script.

## The fixed toolchain profile

`scripts/ci/dotnet-container/Dockerfile` is the only profile. It is not a repository input (no image, script path, command,
environment map or runner selector can be supplied by a caller or a repository):

- base image `mcr.microsoft.com/dotnet/sdk@sha256:aff8e56307cc...` (.NET 10 SDK on Ubuntu 24.04, pinned by digest),
- Node 22.23.2 with `corepack enable` (tarball SHA-256 verified), Helm 3.18.6 (SHA-256 verified), `python3`, `jq`, `git`,
- `linux/amd64` only. Product package managers (pnpm) are pinned by the product (`packageManager`) and fetched by corepack.

The job builds the image once per run (`docker build`, no registry push, no cache kept) and runs each stage with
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
`NUGET_PACKAGES`, `COREPACK_HOME`, telemetry off) live in the ephemeral home. No cache is kept (owner decision: only Gradle, Xcode
DerivedData, SwiftPM and Maven are cached).

## Profile entry

`runner_config.ci.remote = {"workflow": "ci-dotnet.yml", "operations": {"build": {"options": {}}, "test": {"options": {}}, "full": {"options": {}}}}`
(lint only when the repository has `.ci/lint.sh`). Options are the reviewed semantic fields of
`contracts/repository-ci-v1.json` (`build_configuration`, `test_selectors`, `product_target`).

## Where the output goes

As the Node and Python workflows: the stage output goes only to the Loki stage log (labels `project`, `request_id`, `stage`) and never to
the Actions log; the Actions step shows status lines (`== stage <name> started ==`, `== stage <name> finished result=... ==`) and the
job carries the static steps `stage <op> requested|passed|failed|skipped` that ci-broker reads.
