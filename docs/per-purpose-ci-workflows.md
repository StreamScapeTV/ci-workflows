# Per-ecosystem Central CI workflows (OpenProject 7160)

Status: Node and Python run as described here. **Gradle and Xcode are superseded (AS#1225, owner decisions 149
and 157):** `ci-gradle.yml` and `ci-xcode.yml` keep their names and inputs (ci-broker's allow-list is unchanged) but
have one job, `dispatch`, which calls the restored pre-20 Nov `central-ci-dispatch.yml` (`workflow_call`,
`secrets: inherit`). There, `scripts/ci/central_ci_request.py` derives the request: lint, test, build and
ui-test go to `validation.repository` (`repository-plan.yml` -> `repository.yml`, the repository's `.ci` script, host OS
Linux for Gradle and macOS for Xcode). A tag release goes to the repository's release route: `android.yml` (Play),
`apple.yml` (TestFlight), `library-package-release.yml` (streamscape-media Swift PM and Maven) or `repository.yml`.
The runner is `options.runner_label` from the agent runner (ci-workflows #1226; section Execution class), and logs go
to `logs/<project>/<request_id>/`.
No Agent State lifecycle. The Gradle and Xcode stage, release-stage and execution-class sections below describe
`ci-gradle-stage.yml`, `ci-xcode-stage.yml`, `ci-gradle-release-stage.yml` and `ci-xcode-release-stage.yml`, which
nothing calls any more; they stay until AS#1227 proves the restored routes and removes them. The agent runner
dispatches through ci-broker and finds the run by the request id in `run-name`.

## Contract for the agent runner (`ci` module, backend `github-actions`)

Dispatch `.github/workflows/ci-<ecosystem>.yml` on `main` with exactly these inputs (an undeclared
input is rejected by GitHub):

| Input | Meaning |
| --- | --- |
| `request_id` | UUID/id chosen by the runner; appears in `run-name` (`CI gradle <request_id>`) so the run can be found |
| `repository` | `StreamScapeTV/<name>` (anything else fails in the `plan` job before a credential is used) |
| `ref`, `is_tag` | branch or tag name, `true`/`false` |
| `operation` | the TOP operation: `lint`, `test`, `build` or `release`. Operations form a hierarchy lint < build < test < release (ui-test in later workflows); the workflow runs every operation below the requested one too, as stages of the same run and the same job, so a build or release never depends on another run |
| `options` | JSON object of reviewed semantic options (default `{}`) |

Options are validated against the semantic fields of `contracts/repository-ci-v1.json`
(`product_target`, `build_configuration`, `test_selectors`, `ui_mode`, `release_kind`, ...) plus `scheme` for Xcode.
`build_identity` is never an option: a Gradle or Xcode release derives it from the tag (section Native release).
No commands, environment maps or secret names are representable; the one runner selector is `runner_label`, checked against the reviewed labels (ci-workflows #1226).
Status, logs and cancel are plain GitHub run operations done by the runner backend.

## Layers

1. **Composite actions** (`actions/`): `ci-setup` (read-only GitHub App token, exact checkout,
   Tailscale, ephemeral Git/registry auth), `ci-cache` (restore/save with the integration-branch
   rule), `setup-tailscale` (thin wrapper over `actions/private-git`, the one place to change the
   mechanism). Helpers in `scripts/ci/`: `ci_validate_inputs.py`, `ci_stage.py` (command
   resolution and the Xcode/Node/Python plans), `ci_run_gradle_job.py`, `ci_run_xcode_job.py` and
   `ci_run_job.py` (Node and Python): each runs every requested stage of its ecosystem in one job and
   writes one scrubbed log file per stage; `ci_run_stage.py` is their shared library (log file, status
   lines, child environment); `ci_cache.py`, `ci_registry_auth.py`, `ci_scrub_log.py`.
2. **Reusable stage workflows**: `ci-gradle-stage.yml`, `ci-xcode-stage.yml`, `ci-node-stage.yml`,
   `ci-python-stage.yml`, `ci-dotnet-stage.yml` (`workflow_call`, explicit secrets only, never `secrets: inherit`); each holds ONE
   job named `stages`. Release stages: `ci-oci-release-stage.yml` (Node, Python, .NET), `ci-xcode-release-stage.yml`
   and `ci-gradle-release-stage.yml` (one job named `release` each).
3. **Entry workflows**: `ci-node.yml`, `ci-python.yml`, `ci-dotnet.yml` (the repository's `.ci` scripts in the fixed container of `scripts/ci/dotnet-container`, run by `ci_run_container_job.py`; `docs/ci-conventions/dotnet.md`; operation `release` after `test`, tag only) (`workflow_dispatch`; `ci-gradle.yml` and `ci-xcode.yml` hand off to
   `central-ci-dispatch.yml` instead, see Status): job `plan`
   (validate), then ONE job named after the ecosystem (`gradle`, `xcode`, `node`, `python`; GitHub shows `<ecosystem> / stages`) that runs every requested stage; every ecosystem adds a `release` job after it (operation `release` only). There is no `lint -> test -> build` job chain; the stage states are static steps of that job (below). Small tests are expected locally by default; the remote workflows are mainly for build/ui-test/release.
   Concurrency: none at workflow level (ci-workflows #1231). The agent runner decides what runs per project and branch and cancels by request id, and no workflow cancels another request (the central-ci-dispatch.yml validation lane is per request); a GitHub concurrency group would keep only one pending run, so a second queued request on the same branch would cancel the first before any job starts. All ecosystems: all requested stages run in ONE job (`<ecosystem> / stages`): Gradle in one Gradle invocation (compilation, daemon and build cache shared), Xcode with `build-for-testing` once, `test-without-building` and SwiftLint alongside on one macOS runner, Node and Python with one install and then parallel processes (Node starts lint after the build when both are requested); each stage has its own Loki log stream and the job carries the stage states as static steps (`stage <op> requested`, `stage <op> passed|failed`, plus `skipped` for Xcode, Node and Python) that ci-broker reads. A failed lint is a warning and never fails a build/test request; it fails the request only when lint is the requested top operation.
   There is **no global macOS or device cap**.

## Execution class (macOS runner), Central only

Superseded for requests (AS#1225): it describes `ci-xcode-stage.yml`, which nothing calls until AS#1227 removes it. The
restored workflows (`repository.yml`, and `maven.yml` for the library-package aggregate) and the Node and Python plan
jobs take the runner label from the request (ci-workflows #1226; owner decision: GitHub workflows never call Agent State
or the CI mirror for it). The agent runner reads `get_ci_runner_label(repository, os)` from Agent State and sends the label in
the existing `options` input as `options.runner_label` (a string); `central-ci-dispatch.yml` passes the options on as
`request_options`. `ci_execution_class.py runner-label --repository <owner/name> --host-os linux|macos --options
<json>` checks it against the reviewed labels (`ubuntu-latest` -> `linux-hosted`, `ubuntu-latest-xl` ->
`linux-high-capacity`, `macos-latest` -> `macos-hosted`, `macos-latest-xl` -> `macos-high-capacity`, exposed as
`CI_HOST_CLASS`) and the job runs on it; an unknown label fails the run. The label is required (ci-workflows #1238): an absent label fails the run with `options.runner_label is required`.
A known label of the other OS (the same options reach every leg of a multi-OS matrix, such as the library-package
readiness on macOS and Linux) makes that leg use its OS default label (`ubuntu-latest` or `macos-latest`), with one log
line; no repository decides a runner. `ci_validate_inputs.py` drops `runner_label` from the
options the stages see. Node and Python pass the plan job's label to `ci-<ecosystem>-stage.yml` and
`ci-oci-release-stage.yml` as `runner_label`.

The release routes take the label too (ci-workflows #1240): `android.yml` (the Play `ci` job, Linux), `apple.yml` (the
TestFlight `execute` job, macOS), `apple-swiftpm.yml` and `apple-binary.yml` (macOS) each declare `request_options` and
have a hosted `resolve_host` job that runs `ci_execution_class.py runner-label` for the route's OS, as `repository.yml`
does; the release job runs on its `runs_on` output. `central-ci-dispatch.yml` passes `inputs.options` to `apple.yml` and
`android.yml`, and `library-package-release.yml` passes its `request_options` to `apple-swiftpm.yml`. The rules are the
same: an absent or unknown label fails, a known label of the other OS uses this OS's default, and a label Agent State sends
is used as sent. Not reached by the label: the Android `physical_performance` job (owner-
attached device on the owner's Mac; no caller starts it) keeps `macos-latest-xl`.

**Apple TestFlight and the Media package** (ci-workflows #1227). iptv-apple has resolved the Streamscape Media package
remotely since 18 Sep 2026 (`.github/dependencies/streamscape-media.json`, policy `.github/scripts/streamscape_media_dependency.py`,
`scripts/ci/run-apple-testflight.sh`) and ships no `scripts/bootstrap-streamscape-media-binary.sh`. `apple.yml` therefore
runs the step "Materialize fixed Streamscape Media Apple dependency" only for a source that still has that helper
(`hashFiles(...) != ''`); a TestFlight run no longer forces it or fails for a missing helper. The remote package needs the
private network (the existing "Connect to private Git service" step) and credentials given to native git per job (Xcode and SwiftPM fetch git dependencies through system git, which reads
`$HOME/.netrc`; ci-workflows #1241 replaced that shared file with per-job git environment variables): the step "Prepare private package credentials for native Xcode package resolution" (the only one that holds the secrets in
its environment) writes the job's GitHub App source token (github.com) and the fixed registry read credential
(git.faruqi.dev) to the isolated `central-registry-auth` netrc, "Expose private package credentials to native Xcode
package resolution" runs `repository_macos_netrc.py install`, which writes a per-job git config and credential helper
(mode 0700) under `central-registry-auth` and exports `GIT_CONFIG_GLOBAL`, `GIT_CONFIG_NOSYSTEM`, `GIT_TERMINAL_PROMPT`,
`GIT_ASKPASS` and `GIT_CONFIG_COUNT` (an empty `credential.helper` first, then the helper) through `GITHUB_ENV`;
nothing is written to `~/.netrc` and `HOME` is unchanged (keychain, codesign and altool keep working), so a release and a CI job on
one runner user never collide. Never use `-scmProvider xcode` (it ignores this). And "Clean TestFlight credential and release
state" removes it (`always()`; the directory is removed even when the helper fails, then the job exits with the helper's
status), as `repository.yml` does for every macOS child. Both credential steps run only when the source has no bootstrap
helper, so an older tag that still ships it keeps the helper step and never gets both.

The Xcode `plan` job resolves the **Central execution class** from the repository being built
(`scripts/ci/ci_execution_class.py`, a reviewed allow-list) and passes it as `execution_class` to
`ci-xcode-stage.yml` and `ci-xcode-release-stage.yml`, which map it to fixed `runs-on` labels:

| Repository | Class | `runs-on` |
|---|---|---|
| `streamscape-media` (organization repository) | `macos-high-capacity` (the owner's persistent high-performance self-hosted Mac) | `[self-hosted, macOS, ARM64, macos-latest-xl]` |
| every other repository | `macos-hosted` | `macos-latest` (GitHub-hosted) |

The complete Streamscape Media library workload (lint, test, build, release preparation and
publication, Apple and Android) runs on `macos-high-capacity` (owner rule, codex-skills
`cards/media/product.md`). No workflow input (options, target, ref) can choose a class or a label;
raw labels exist only in the stage workflows' `runs-on` expression and in `RUNS_ON` of that script
(a test keeps them equal). Each stage job re-checks the class against the allow-list, requires a
`macos-high-capacity` job to be called from this repository and to run self-hosted on macOS, and
exposes the class to the stage process as `CI_HOST_CLASS`. When the Mac is offline the job queues; it
never falls back to a hosted runner. Node and Python run on the request's runner label (above).

Persistent-host hygiene in both Xcode stage jobs (harmless on a hosted runner): the job starts from an
empty `GITHUB_WORKSPACE`; `TMPDIR` is a private per-run directory under `RUNNER_TEMP`; the user keychain
search list and default keychain are recorded before the source setup in a per-runner state file in the
native home (`~/Library/Application Support/central-ci/keychain-state-<runner>.json`, it must outlive
`RUNNER_TEMP`) and restored in the `always()` cleanup (`scripts/ci/macos_keychain_guard.py`): every keychain
the job added to the search list or made the default is deleted, wherever it lives; a keychain that was there
before the job never is. If a job is killed before its cleanup, the next job's snapshot on the same runner
finds the state file, restores that saved context and deletes the killed job's keychains first. Git
credentials are per job under `RUNNER_TEMP` and removed by the `always()` cleanup; nothing is written to the native `~/.netrc`. The private network adds no state on a self-hosted runner: `actions/setup-tailscale` (via
`actions/private-git`) and the S3 actions connect Tailscale only on GitHub-hosted runners; on the persistent
Mac they only probe reachability, so there is no login, route, DNS change or daemon to tear down. Persistent
toolchain caches in the native home (SwiftPM, the compilation cache) stay, as the owner rule requires;
DerivedData stays under the per-run `RUNNER_TEMP/ci-work`.

(Superseded with the stage workflows, AS#1225: the restored route keeps the pre-20 Nov boundary. The App Store Connect
credentials reach `apple.yml` (iptv-apple TestFlight) and every macOS `repository.yml` child, through
`central-ci-dispatch.yml` jobs `repository` and `repository_release` and `repository-plan.yml`: that is every Xcode
validation and every macOS repository release, including streamscape-media validation on the persistent
`macos-latest-xl` Mac. Only `library-package-release.yml` receives none. Narrowing this is not part of AS#1225.)
The App Store Connect credentials (`APPLE_TEAM_ID`, `APP_STORE_CONNECT_*`) reach the Xcode release job only
for `macos-hosted`: `ci-xcode.yml` passes them only when the plan resolved `macos-hosted`, and the release
stage hands them to `.ci/release.sh` only on that class. A `macos-high-capacity` release (streamscape-media,
prepare-only) never receives them, so no store key reaches the persistent host whose caches test code can write.

Only the last job of an entry workflow calls Agent State (below). Nothing calls a mirror, Cloudflare Access or Google Drive. **No workflow has a push, tag, pull_request or schedule trigger** (owner decision, 20 Nov 2026): CI runs only when an agent requests it through the runner (`workflow_dispatch`); the stage workflows are `workflow_call` only. Cache writes therefore happen only in explicitly requested runs on the integration branch (non-tag), and the cache-warm entry per toolchain is likewise an explicit request.

## The run reports its own end (#1301)

The last job of each entry workflow (`report`, `ci-report-end.yml`) runs always and sends the run's end to Agent
State with `report_runner_ci_run`: passed, failed or cancelled, with the stage conclusions in ci-broker's shape. It
uses the Agent State access of the quality upload and the run's `GITHUB_TOKEN` to read its own jobs once, and finds
its project key in the list of open remote requests. ci-broker's
report stays the fallback: the first end stored holds. The job never fails the run, and it reports nothing when a job
never got a hosted runner, which ci-broker runs again on the same request.

## Convention over per-project scripts

A project that follows the ecosystem standard needs no `.ci` directory. See
[`ci-conventions/gradle.md`](ci-conventions/gradle.md), [`ci-conventions/xcode.md`](ci-conventions/xcode.md), [`ci-conventions/node.md`](ci-conventions/node.md) and [`ci-conventions/python.md`](ci-conventions/python.md).
Transition: a tracked executable `.ci/<stage>.sh` is used instead of the convention until the
project conforms (iptv-android, iptv-apple), then deleted. The workflows fail with a message that
names what the project must provide.

## Logs (Loki)

`ci_run_stage.py` appends the scrubbed output of a stage to one growing file. The shared
`actions/loki-log-stream` action is started before the stage and stopped with `if: always()` after it:
it pushes the file line by line every 2 s to Loki on the private network (`loki_url`, default
`https://loki.faruqi.dev`) with the labels `project` (repository name), `request_id`, `stage`, `source=github`,
`service_name=ci` and `os` (the runner OS), and the per-line Loki structured metadata `level` (`error`, `warn` or
`info`) and `step` (the last `== <step>`, `## stage <name>` or `##[group]<name>` marker line; log format v1, the same
classifier as the agent-runner's), so the lines and their fields are visible in Grafana while the job runs
(`{request_id="<id>"} | level="error"` lists the errors). No log object is written to S3 and Loki takes no
credential. The stage runner redacts every `CI_SECRET_*` value before it writes the log. A cancelled run
still flushes: the stop step runs with `if: always()`. The reachability check tries 4 times (8 s connect timeout,
3 s pause), because a joined private network does not prove its route is ready yet. A failed push, or a Loki that
stays unreachable, fails
the job with a `Loki log push failed` message (logs never go to the Actions log).

## DECISION FOR THE OWNER: capabilities fixed per workflow

Each workflow hard-wires the credentials its purpose needs; nothing is resolved from project state.

| Workflow | Secrets (names only) | Tailscale | Not available |
| --- | --- | --- | --- |
| `ci-gradle`, `ci-node`, `ci-python` (all stages) | `SOURCE_APP_ID`, `SOURCE_APP_PRIVATE_KEY`, `TS_OAUTH_CLIENT_ID`, `TS_OAUTH_SECRET`, `FORGEJO_REGISTRY_USERNAME`, `CIW_MAVEN_PACKAGE_READ_TOKEN`, `S3_GITHUB_TRANSPORT_ACCESS_KEY`, `S3_GITHUB_TRANSPORT_SECRET_KEY` | yes (checkout of private deps, Forgejo Maven, S3) | github.com Git credential, Docker Hub, fixtures, signing, registry write, backup S3, protected conformance |
| `ci-xcode` (all stages) | same names as Gradle plus `STREAMSCAPE_*` / `XTREAM_*` fixtures, materialized **only when the test stage runs** and visible to the test stage only (`CI_TEST_FIXTURE_FILE`) | yes (Forgejo SwiftPM, S3) | Apple signing/App Store Connect, Docker Hub, registry write |
| `ci-xcode` `release` job only | the Gradle names plus `APPLE_TEAM_ID`, `APP_STORE_CONNECT_KEY_ID`, `APP_STORE_CONNECT_ISSUER_ID`, `APP_STORE_CONNECT_API_KEY_P8_BASE64` (to `.ci/release.sh` as `CI_APPLE_TEAM_ID`, `CI_APP_STORE_CONNECT_*`) | yes | fixtures, Play, Docker Hub, registry write |
| `ci-gradle` `release` job only | the Gradle names plus `GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64`, `ANDROID_PLAY_UPLOAD_KEYSTORE_BASE64` (written as 0600 files, paths in `CI_ANDROID_PLAY_SERVICE_ACCOUNT_PATH` / `CI_ANDROID_PLAY_UPLOAD_KEYSTORE_PATH`), `ANDROID_PLAY_UPLOAD_KEYSTORE_PASSWORD`, `ANDROID_PLAY_UPLOAD_KEY_ALIAS`, `ANDROID_PLAY_UPLOAD_KEY_PASSWORD` (as `CI_ANDROID_PLAY_*`) | yes | fixtures, Apple, Docker Hub, registry write |

Git/netrc access to github.com is enabled for Xcode (SwiftPM private packages) and not for Gradle;
Gradle gets the private-Maven properties. Assumptions to confirm: Android needs no github.com Git
credential; Xcode `build`/`test` need no signing (the convention passes `CODE_SIGNING_ALLOWED=NO`).

## Caching (`ci_cache.py`, `actions/ci-cache`)

Old route, what was wrong: Gradle cached only `caches/modules-2`, Linux only and only with a grant;
key == restore key over every build script, so any edit was a cold miss with no fallback; no
`wrapper/dists` (the Gradle distribution downloaded every run) and no `build-cache-1` (the product
sets `org.gradle.caching=true`). Apple cached only SwiftPM binary artifacts, exact key, no
fallback; repositories and DerivedData never. The save gate `github.ref == default_branch` of
ci-workflows is always true (every run executes on Central `main`), so any product branch or tag
could write caches. No action was pinned by SHA.

New rules (owner v2/v3): Gradle (wrapper, dependencies, build cache) and SwiftPM only for now;
Xcode DerivedData and Maven follow in their PRs; no image layer cache. **Only the integration
branch writes**: `develop`, or `main` for a repository without `develop` (checked with
`gh api repos/<r>/git/ref/heads/develop`: only an HTTP 404 means "no develop"; any other error fails closed, restore only); other branches, pull
requests and tags restore only. Keys are narrow for the shared 10 GB budget: repository hash +
OS/arch + Gradle version + dependency fingerprint + day, one entry per such tuple (a per-run key would multiply writes against the 10 GB budget; the daily key refreshes the build cache once a day);
`restore-keys` fall back to the same fingerprint of an older day, then to the same
repository/toolchain. A save needs a successful stage, an exact-key miss (`lookup-only`) and a guard
pass (no symlinks, < 4 GiB / 200000 files, no credential value).

Expected effect (reasoned, nothing was run): no Gradle wrapper download, a dependency bump
downloads only the delta, unchanged modules come from the build cache; SwiftPM clones/binaries
restored on a hit. Metric for the first real runs: the `== gradle-cache: exact_hit=... ==` /
`== swiftpm-cache: ... ==` line at the top of each stage log and Gradle's `N actionable tasks: X
from cache`, compared with the same repository's legacy run time.
A cache-warm entry per toolchain (runs a stage on `develop` to seed the keys) is a follow-up PR.

### Proposal (not applied): DerivedData reuse in iptv-apple

`.ci/lib.sh` refuses a pre-existing derived path, so DerivedData cannot be restored. Proposed diff
(`iptv-apple/.ci/lib.sh`, `ci_prepare_output`):

```diff
 ci_prepare_output() {
   local path="$1"
+  # Central restores a keyed DerivedData cache into CI_DERIVED_DATA_PATH and sets CI_DERIVED_DATA_REUSE=1.
+  if [[ "${CI_DERIVED_DATA_REUSE:-}" == 1 && -n "${CI_DERIVED_DATA_PATH:-}" &&
+        "$path" == "$CI_DERIVED_DATA_PATH" && -d "$path" && ! -L "$path" ]]; then
+    return 0
+  fi
   if [[ -e "$path" || -L "$path" ]]; then
```

The conventional `xcodebuild` path already uses `-derivedDataPath <work>/derived-<stage>`, so the
Xcode DerivedData cache can key on it directly.

## Not in this PR

Parity table (legacy `(workflow_key, test_profile)` pair -> new ecosystem workflow, with a test that
fails on an unmapped pair), python, node, maven, swiftpm/binary workflows, shared Docker image and
Helm building blocks and their conventions pages, releases, cache-warm entries, DerivedData and
Maven caches, `INVENTORY.yaml` and secret-catalog updates, pinning
`tailscale/github-action` inside `actions/private-git`, the artifact (`.xcresult`) package of the
old executor.

## Validation

`python3 -m unittest tests.test_ci_per_purpose_workflows` (input validation, stage resolution for
Gradle and Xcode conventions and transition scripts, cache keys/fallbacks/integration-branch rule/
guard, scrub, auth files, an end-to-end run of the stage runner proving the secret never reaches the
product process or the log and the exit code is kept; Loki log stream start/stop placement; workflow shape: inputs, `run-name`, lanes, SHA pinning, secret scoping, no Agent State).
`actionlint` is not installed on the authoring Mac and was not run. No workflow was dispatched.

## What the owner must provide

No new secret is invented by these workflows; they use names that already exist in the repository.

| Item | Needed by | Note |
| --- | --- | --- |
| `S3_GITHUB_TRANSPORT_ACCESS_KEY` / `S3_GITHUB_TRANSPORT_SECRET_KEY` | artifact uploads | No longer used for logs (they go to Loki, `actions/loki-log-stream`); only artifact uploads use it. |
| `S3_ENDPOINT` / `S3_BUCKET` | artifact uploads, legacy uploads | GitHub Actions secrets, mapped explicitly; also scrubbed from logs. A repository variable of the same name is only a fallback. |
| `SOURCE_APP_ID` / `SOURCE_APP_PRIVATE_KEY` | every workflow | Token is scoped to the one source repository. |
| `TS_OAUTH_CLIENT_ID` / `TS_OAUTH_SECRET` | every workflow | Private network for the registry and S3 endpoint. |
| `FORGEJO_REGISTRY_USERNAME` / `FORGEJO_REGISTRY_TOKEN` | node, python and dotnet `release` operation only | Registry write; exists only in the publish step (`ci-oci-release-stage.yml`). Optional `DOCKERHUB_USERNAME` / `DOCKERHUB_READ_TOKEN` for authenticated base image pulls. |
| `FORGEJO_REGISTRY_USERNAME` / `CIW_MAVEN_PACKAGE_READ_TOKEN` | gradle, xcode, python, node | Private registry read access. |
| `STREAMSCAPE_*`, `XTREAM_*` fixture secrets | xcode `test` job only | Already used by the legacy path. |
| Project setting: ecosystem workflow | runner/OpenProject | The project names `gradle`, `xcode` or `python`; nothing is auto-detected. |

## Input contract with the runner and stage identifiers

The inputs below hold for all four entry workflows. The stage identifiers and the hierarchy hold for `ci-node` and
`ci-python`; for `ci-gradle` and `ci-xcode` the caller job is `dispatch` (named after the operation) and the restored
workflows run that operation's `.ci` script (AS#1225).

Every entry workflow (`ci-gradle.yml`, `ci-xcode.yml`, `ci-node.yml`, `ci-python.yml`) is dispatched with exactly these
inputs: `request_id`, `repository`, `ref`, `is_tag`, `operation` (required: the top requested operation),
`target` (optional, accepted and ignored) and `options` (JSON, default `{}`). Any other input makes GitHub
answer 422, so the runner must not send more. `operation` today is `lint`, `test`, `build` or `release`; `ui-test`
is rejected by `plan` until its workflow exists.

Hierarchy: operation X runs every stage below it in the same run and the same job
(`lint` < `build` < `test`): `lint` runs lint; `build` runs lint and build; `test` runs lint, build and test. The
stages do not wait for lint (the build starts first or together; Node starts lint after its build). A failed
`lint` is a warning and never fails a `test` or `build` request; `test` and `build` decide the request; a
request whose top operation is `lint` fails when lint fails.

Stage identifier: the stage id is `lint`, `test` or `build`. It is the `<stage>` segment of the S3 path
`logs/<project>/<request_id>/<stage>/<seq>.log` (and `final.log`). The GitHub API names the jobs of a
reusable workflow `<caller job> / <called job>`: one job per ecosystem, here `gradle / stages`, `xcode / stages`,
`node / stages`, `python / stages` (the `release / ...` job of Node and Python). The per-stage state is carried by static steps of that
job (`stage <op> requested`, `stage <op> passed|failed|skipped`, conclusion `success` when that step ran), which ci-broker
reads (stage conclusion `warning` = lint failed in a request that does not depend on lint). Older shapes with one job
per stage (`lint / lint`) are still read by the broker.

## Release (images and charts)

`ci-node.yml` and `ci-python.yml` accept operation `release` (lint, build, test, then release; lint never gates it); `ci-dotnet.yml` accepts it too (lint, build, test, then release, from a tag only; `docs/ci-conventions/dotnet.md`). The release stage is the reusable
`ci-oci-release-stage.yml` with the building block `actions/ci-release` (`scripts/ci/ci_release.py`). See `docs/ci-conventions/node.md` for the `.ci/release.json` declaration, the
version authority (tag equal to the root `VERSION`, or `main`), the immutable publication and read-back.

## Native release (Xcode and Gradle, AS ci-workflows#1220)

Superseded (AS#1225): a Gradle or Xcode tag release now takes the restored release route of its repository
(`android.yml`, `apple.yml`, `library-package-release.yml` or `repository.yml`) with the restored tag-identity checks.
The release-stage workflows described here stay until AS#1227 removes them.

`ci-xcode.yml` and `ci-gradle.yml` accept operation `release` as well: lint, test and build run in the
`<ecosystem> / stages` job as for `build`, then (only when that job succeeded; a failed lint never gates it) the
`release` job (`release / release`, stage `release`) runs the repository's tracked executable `.ci/release.sh`
(there is no release convention) through `ci_run_stage.py`, with its own Loki log stream
`logs/<project>/<request_id>/release/`. A tag (`is_tag=true`) is required; a branch is refused in `plan`.

- `CI_OPERATION=release`, `CI_HOST_OS` `macos` (Xcode, the Central execution class: `macos-latest`, or the
  self-hosted `macos-high-capacity` Mac for streamscape-media) or `linux` (Gradle, `ubuntu-latest`, JDK 25),
  `CI_HOST_CLASS`, `CI_LOG_DIR`, `CI_ARTIFACT_DIR`, `CI_PROGRESS_FILE` as for every stage.
- `CI_INPUTS_JSON` = `{"schemaVersion":1,"inputs":{"release_kind":...,"build_identity":...}}`, exactly these two.
  Every other option of the release request (`product_target`, `build_configuration`, `scheme`) selects the lower
  stages only: lint, test and build get the request options projected per stage, as for a `build` request. A
  project whose `.ci/test.sh` / `.ci/build.sh` need `product_target` therefore puts it in its release profile next to
  `release_kind` (iptv-apple: `{"release_kind":"publish","product_target":"ios"}`). `release_kind` (`prepare` or `publish`) comes from the request options, i.e. the
  project's CI profile, and is required. `build_identity` comes from the tag only (a request that supplies it is
  refused): Xcode passes the tag itself (an app's `<marketing-version>_<build>`, a library's `VERSION`);
  Gradle passes the build number of its `<marketing-version>_<build>` tag (the Android versionCode); any other Gradle
  tag is refused in `plan`. The Gradle release also gets `CI_ANDROID_PLAY_SOURCE_IS_TAG=true` and
  `CI_ANDROID_PLAY_RELEASE_VERSION=<marketing-version>`, so the Play script checks the tag against `versionName`.
- The store credentials (table above) exist only in this job and reach only the release process; their values are
  redacted from the stage log. The lint/test/build job never receives them. Cache: restore only (a tag never saves).
- A tag request from ci-broker (`requested_by` `tag push`) carries the profile's `release` options, so the profile's
  `remote.operations.release.options` must hold `release_kind`.
