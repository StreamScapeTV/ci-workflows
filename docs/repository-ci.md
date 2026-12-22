# Repository-owned CI v1

> AS#1225 (owner decisions 149 and 157): the pre-20 Nov workflows `central-ci-dispatch`, `repository-plan`, `repository`, `android`, `apple`, `apple-swiftpm`, `maven` and `library-package-release` are restored, without Agent State. The agent runner (via ci-broker) still dispatches only the four entry workflows. `ci-gradle` and `ci-xcode` hand every request to `central-ci-dispatch.yml` (a `workflow_call`); `scripts/ci/central_ci_request.py` derives the route from the request (lint, test, build, ui-test and quality go to `validation.repository`; a tag release goes to the repository's release route). The runner is `options.runner_label`, the label the agent runner reads from Agent State (`get_ci_runner_label`) and sends in the dispatch's `options`; `scripts/ci/ci_execution_class.py runner-label` requires the label and rejects an absent or unknown one (ci-workflows #1226, #1238). No workflow calls Agent State or the CI mirror, except the quality stage of `repository.yml`, which uploads its report to Agent State (below; ci-workflows #1291). There is no Agent State claim, lifecycle, project-state capability grant or progress relay: private access is the source GitHub app plus Tailscale, and sections below that mention Agent State admission or grants are historical. `ci-node` and `ci-python` check the same `options.runner_label` (Linux) in their `plan` job and run their stage and OCI release jobs on it (an `ubuntu-latest-xl` job asserts it landed on a self-hosted Linux runner); the release routes `android`, `apple`, `apple-swiftpm` and `apple-binary` run on the same `options.runner_label` (ci-workflows #1240); see [per-purpose-ci-workflows.md](per-purpose-ci-workflows.md).

Central CI executes fixed tracked repository scripts and owns shared infrastructure. Repositories own toolchain and product commands.

## Fixed operations

| Operation | Repository entrypoint |
| --- | --- |
| `build` | `.ci/build.sh` |
| `test` | `.ci/test.sh` |
| `ui-test` | `.ci/test-ui.sh` |
| `quality` | `central:quality_report` (no repository script: Central's `scripts/ci/quality_report.py`, see [ci-conventions/quality.md](ci-conventions/quality.md)) |
| `release` | `.ci/release.sh` |

`quality` is an independent report-only, non-tag operation with no product semantic inputs. It runs only Central's generic quality entry (`quality_report.py`, ci-workflows #1286) for the language family of the checkout (`quality_family.py`: swift or kotlin; both or neither fails), not the build/test ladder and no repository `.ci/quality.sh`. The normalized `report.json` and the raw analyzer output are stored in S3 in the evidence archive (`artifacts/quality/`). The `execute` job hands `report.json` to the later `upload_quality` job (a GitHub artifact), which uploads it straight to Agent State (`quality_report.py upload` → `agent_api.upload_quality_report`) with the Agent State URL and secret key the CI already has, exposed only to that one command and never to the `execute` job; no quality-specific secret exists (ci-workflows #1291, owner 3 Dec 2026). Agent State accepts a report only for a terminal request, which is why the upload is a job after `execute` and not part of the stage; a `ci_mismatch` answer is retried for a bounded time (30 tries, 20 s apart). A failed upload fails the run. Findings never fail the run; a scanner or tool failure remains a failed operation. Quality receives neither the Apple signing/App Store Connect bundle nor integration-test fixtures or release capabilities.

Each supported entrypoint must be tracked, executable, and regular. Unsupported operations must fail closed in the repository rather than inventing another Central profile.

## Ordinary branch validation concurrency

Ordinary validation of a repository branch (`lint`, `build`, `test`, `ui-test`, `quality`) gets one
job-level concurrency lane per request (ci-workflows #1231) and never cancels another request: the
agent runner decides what runs per project and branch and cancels by request id. A shared lane would
cancel a running `test` when a `ui-test` arrives, and GitHub keeps only one pending job per group, so a
third request would be cancelled before it starts. A multi-OS execution plan remains one parent
request, so its Linux and macOS children can execute concurrently.

Immutable tags, releases, physical-device work, cluster inspections and source maintenance keep
non-cancelling serialization per repository, ref, workflow and profile; two physical runs on one
branch must not overlap on one device. GitHub concurrency itself does not guarantee strict ordering
by original Agent State request creation time; Agent State and Central retain admission and
terminal-settlement authority; the dispatch workflow only claims and runs requests. A cancelled job
is not a successful product test.


## Tracked multi-OS execution plan

A repository that needs one semantic operation to execute on more than one reviewed operating system may add the tracked non-executable regular file `.ci/execution-plan.json` (mode `100644`). The v1 shape is finite and declarative:

```json
{
  "schemaVersion": 1,
  "operations": {
    "build": ["linux", "macos"],
    "test": ["linux", "macos"],
    "ui-test": ["linux", "macos"],
    "release": ["linux", "macos"]
  }
}
```

Only the fixed operation names and reviewed OS identifiers `linux` and `macos` are accepted in v1. Each operation selects one or two unique OS values. Unknown fields, duplicate OS values, unknown OS values, unsupported operations, untracked/symlinked plans, and oversized or ambiguous JSON fail closed. The plan never contains runner labels, commands, arguments, environment maps, secret names, timeouts, or product targets.

When the plan is present, repository source is authoritative for the OS set. The legacy `host_os` request remains only a backwards-compatible single-child fallback for repositories that have not adopted the plan. Central starts one Agent State parent lifecycle, records one exact observed source SHA, runs each selected child concurrently with `fail-fast` disabled, and settles the parent only after every child is terminal. Each child reuses the same fixed operation entrypoint, receives its own `CI_HOST_OS`/`CI_HOST_CLASS`, capability setup, private log/evidence objects, and cleanup lifecycle.

Central resolves each planned child through the CI-service-only Agent State child-OS host resolver. The resolver remains bound to the exact parent project/repository/CI run/operation and freezes a replay-safe decision per child OS. Ordinary callers still cannot supply a host-class array or raw runner matrix.

## Generic host classes

Host selection is trusted Central infrastructure policy. Repository scripts and ordinary callers never select GitHub runner labels, runner groups, machine names, label arrays, or `runs-on` expressions.

The reviewed v1 catalog is:

- `linux-hosted` — ordinary hosted Linux execution.
- `linux-high-capacity` — reviewed higher-capacity self-hosted Linux execution for workloads whose current fleet evidence requires that class.
- `macos-hosted` — ordinary hosted macOS execution.
- `macos-high-capacity` — reviewed higher-capacity macOS execution for workloads whose current fleet evidence requires that class.

Concrete runner labels and machines are Central implementation details and are not part of the repository contract. A new class requires a reviewed reusable Central change; a repository cannot create a class by configuration.

Central chooses the execution class from the reviewed workflow (hosted Linux or macOS); a repository cannot select runner labels or machines.

The library-package aggregate uses the tagged repository's tracked `.ci/execution-plan.json` for its `test` readiness OS set when that plan exists; repositories without a tracked plan retain the aggregate's reviewed two-OS compatibility readiness. Every generic readiness/preparation child then resolves its execution class through the same trusted OS-aware repository policy as planned Repository CI. The aggregate caller still cannot provide a host class, runner label, or machine identity. Its fixed Maven publication child also reuses that trusted parent to resolve the repository's reviewed macOS `release` class, while the standalone Maven publication route keeps its existing hosted-Linux default. Apple SwiftPM remains on the reviewed self-hosted `macos-latest-xl` lane, so a repository whose release policy selects `macos-high-capacity` can serialize both package publishers on one approved Mac without widening the public workflow API.

## Trusted Agent State policy

Project-specific bindings live only in private Agent State `repository_ci` configuration. For mixed-platform repositories, schema v3 selects policy by the already-admitted operating system before applying an optional operation override. Public examples use non-identifying repositories:

```json
{
  "schemaVersion": 3,
  "repository": "organization/example-native-library",
  "capabilities": ["private_network"],
  "hostPolicy": {
    "operatingSystems": {
      "linux": {
        "default": "linux-hosted",
        "operations": {}
      },
      "macos": {
        "default": "macos-hosted",
        "operations": {
          "ui-test": "macos-high-capacity"
        }
      }
    }
  }
}
```

Schema v1 keeps ordinary hosted selection from the admitted operating system. Schema v2 remains accepted for compatibility with already-reviewed policy, but its project-global host policy is not the mixed-platform model. Schema v3 keeps Linux and macOS policy independent; a missing OS block falls back only to the ordinary hosted class for that admitted OS.

Operation overrides are limited to `build`, `test`, `ui-test`, and `release`. Unknown classes, cross-OS assignments, repository mismatches, stale CI identities, or conflicting replays fail closed in trusted Agent State resolution. Central capability admission accepts the reviewed repository/capability fields for schemas 1-3 but does not interpret `hostPolicy` into runner labels. New projects request a reviewed generic class by updating private Agent State project configuration; they do not edit `.ci/*` scripts to select runners.

## Script environment

Central sets these host values before invoking the repository entrypoint:

- `CI_HOST_OS` — resolved execution OS (`linux` or `macos`).
- `CI_HOST_CLASS` — resolved reviewed generic host class.
- `CI_OPERATION` — fixed operation name.
- `CI_INPUTS_JSON` — validated versioned semantic inputs.
- `CI_LOG_DIR`, `CI_ARTIFACT_DIR`, `CI_PROGRESS_FILE` — Central-owned writable evidence locations.

`CI_HOST_CLASS` and `CI_HOST_OS` are informational. Repository scripts must not branch into runner-selection logic or attempt to acquire runner credentials.

## Capability lifetime

Shared capability authorization is resolved by Central before `.ci/*` execution. Long-lived operation capabilities such as `private_network`, `github_git`, `registry_netrc`, `gradle_maven`, `registry_oci_publish`, and exact-run `backup_s3_read` are established for the reviewed execution lifetime. `protected_deployed_conformance` is different by design: the ordinary tracked `test` entrypoint sees only its informational enablement bit; Central materializes the protected bundle only after that entrypoint succeeds, then executes the separately bound certifier and deterministic reset before cleanup. Product scripts never acquire Central infrastructure credentials.

## What host-class proof establishes

A successful host-class run proves trusted class resolution, Central runner selection, exact source checkout, capability lifetime, repository entrypoint execution, and normal evidence/cleanup on that class. Product/toolchain correctness still requires the repository's own representative operation; a host-class proof is not a substitute for device, signing, publication, or other separately governed acceptance.


## Central execution envelope

For every admitted repository operation, Central owns the reusable execution envelope:

1. claim and validate one Agent State parent request;
2. check out the exact source/ref, record the observed SHA once, and validate the optional tracked execution plan;
3. derive one or more reviewed child OS executions from the plan (or one legacy `host_os` compatibility child when the plan is absent);
4. resolve the trusted generic host class independently for every child OS;
5. establish the same authorized shared capabilities independently for each child lifetime;
6. invoke exactly one fixed tracked repository entrypoint per child, concurrently when more than one OS is selected;
7. capture/scrub private text evidence and package bounded artifacts independently per child;
8. upload OS-distinct private log/evidence objects through the shared S3 upload action (`actions/s3-upload`);
9. remove each child's ephemeral credentials, network state and evidence staging; and
10. settle the single parent Agent State CI run only after all required children settle.

Repository scripts do not implement this lifecycle and do not call Agent State or S3 directly.

The current-fleet non-host capability classification and publication migration plan are recorded in
[`repository-ci-capability-audit.md`](repository-ci-capability-audit.md).

## Stage ladder

A `repository-plan` request on Linux (hosted Gradle) runs the stages below its operation
first, in the agent runner's order: `lint < build < test < ui-test` (ci-workflows
#1234, owner 1 Dec 2026: build first, and test and ui-test reuse its output in the
same job; nothing is built twice and no output moves between stages through the GitHub
cache). For a `test`, `build` or `ui-test` request the plan runs two jobs: lane `lint`
runs only `.ci/lint.sh`, in parallel on its own runner, with its log in the `lint/`
folder of the request (`agent-runner ci logs <id> --stage lint`; a lint failure is
reported there and never fails the request); lane `main` runs `build < test < ui-test`
in one job. A `lint`
request and every non-Linux child run all their stages in one job (lane `all`).
Only lane `main` (or `all`, not for a `lint` request) saves the target-branch Gradle caches; the lint job gets no test
fixtures.
Each stage runs its own fixed `.ci` entrypoint with `CI_OPERATION` set to that stage;
only the requested operation receives the request's semantic inputs. The first red
stage fails the request with its status, except `lint` below the requested operation,
which is reported (`# lint exited N`) and does not block, as in the agent runner. A
lower stage whose entrypoint the repository does not track is skipped and named. Each
stage's exit status and duration go to the CI log (`===== stage-results =====`) and
the job summary. Release and device-test run their single entrypoint.

## Shared capability catalog

The frozen v1 non-host capability catalog is:

- `private_network` — Central establishes the reviewed private network before product execution and keeps it available through the repository operation and cleanup lifecycle.
- `github_git` — Central configures ephemeral Git HTTPS authentication for ordinary Git operations.
- `registry_netrc` — Central configures ephemeral HTTPS package-registry read authentication through the operation's tool defaults.
- `gradle_maven` — Central configures ephemeral Gradle private-Maven read properties.

For generic Linux `lint`, `build`, `test`, `ui-test` and `quality` operations with that
capability, Central restores a warm Gradle user home (AS#1229, owner decision 429):
`caches/modules-2`, `caches/build-cache-1`, `caches/transforms-*`, `caches/jars-*`,
the Gradle-version directories `caches/<version>/` (transforms, Kotlin DSL and generated
jars) and `wrapper/dists`, plus JDK 25 from `actions/setup-java`. A request whose
stage ladder reaches `ui-test` also restores the Android SDK `cmdline-tools`, `emulator`
and `system-images` the repository's `.ci` installs.

- **The target branch writes, every ref restores** (ci-workflows #1219, owner decision 131). The cache target
  branch is the source repository's default branch, read in step `Resolve the cache target branch`: `develop`
  for iptv-apple and iptv-android, `main` for streamscape-media. Only a non-tag run of that branch saves; feature
  branches, pull requests, tags, a lint request and the lint lane only restore. Every production dispatch runs on
  ci-workflows `main`, so the workflow's own ref says nothing about the source. A run of this workflow on any
  other ci-workflows ref (a feature branch or pull request that tries a change with a develop build) only
  restores and saves none: GitHub scopes a cache to the ref of the run, runs on `main` cannot read it, and it counts
  against the 10 GB limit (owner, 4 Dec 2026: the issue-1219 test branch had left about 2 GiB). An unreadable
  default branch saves nothing. No cache key carries a date.
- **Dependency caches** are keyed by a fingerprint of the dependency files alone and saved only when that key
  does not exist yet: Gradle `repository-gradle-v3-<OS>-<arch>-<owner>-<repo>-<target>-deps-<fingerprint>`
  (modules, transforms, jars, the Gradle-version directories and `wrapper/dists`; saved by a successful run;
  restore falls back to the newest dependency cache of the repository), the Android SDK packages (fingerprint of
  `.ci`) and the native Apple binary artifacts (SwiftPM fingerprint).
- **Build-output caches** grow with every commit, so they are keyed by the target-branch commit, saved after
  each successful target-branch run and restored by prefix so the newest entry wins: the Gradle build
  cache `...-<target>-outputs-<fingerprint>-<commit>` (falls back to the newest entry of the same fingerprint,
  then of the repository) and, on GitHub-hosted macOS, the Xcode compilation cache
  `apple-compilation-v1-<OS>-<arch>-<owner>-<repo>-<target>-<commit>`, passed to the repository's `.ci` as
  `CI_COMPILATION_CACHE_DIR` (not saved above 4 GiB).
  Credentials stay outside the cached paths and a Gradle save is refused when a
  cached file holds a configured credential value. The CI log records each restore (hit, matched key) and each
  save's file count and size (`gradle-cache-save`, `apple-compilation-cache-save`).
- **Flutter SDK cache** (ci-workflows #1297, owner 7 Dec 2026). The pinned Flutter SDK is the same for every
  Flutter project, so it is one cache entry per SDK version, runner OS and architecture, shared by every repository:
  `flutter-sdk-v1-<OS>-<arch>-<version>`, no repository or target branch in the key. The version is the `flutter`
  pin of the source's `.fvmrc` (an exact `x.y.z`; no pin or a channel name gets no cache). It applies to GitHub-hosted
  `lint`, `build`, `test`, `ui-test` and `quality` runs. Central restores the cache to
  `$RUNNER_TEMP/streamscape-ci-flutter-sdk/<version>` and passes that directory to the repository's `.ci` as
  `CI_FLUTTER_SDK_DIR`; the `.ci` provisions the pinned SDK there (a clone of the tag) when `bin/flutter` is not in
  it, and uses it. Only a successful non-lint run of the target branch saves, only on an exact miss, and only a clean
  checkout of the pinned tag (not above 2 GiB); the CI log records `flutter-sdk-cache` and `flutter-sdk-cache-save`.
  The pub cache and build output are not cached (measured 7 Dec 2026, Flutter 3.47.3, macOS arm64: SDK 894 MiB on
  disk, 349 MiB compressed; the directus-front pub cache 424 MiB, specific to its lockfile and growing with every
  Flutter project). The entry is not pruned (a version another repository still pins must stay); GitHub evicts
  unused versions by least recent use.
- **Warm-up after a merge.** `gradle-develop-warmup.yml` checks, every 15 minutes, the
  develop head of each repository that has a develop Gradle cache (or the repository a
  manual dispatch names) and requests one hosted `build` of a new develop commit through
  `ci-gradle.yml` (request id `warmup-<repo>-<sha12>`), which saves that commit's build-output cache.
  Caches belong to the repository whose workflow saves them, so the warm-up runs in
  ci-workflows. A repository's first develop run creates its first develop cache.
- **One entry per cache kind, repository and target branch** (ci-workflows #1235, owner decision 705). GitHub
  evicts the least recently used entries once ci-workflows' caches pass 10 GB, so the per-commit build-output
  saves would in time push the stable dependency and SDK caches out. After a successful run that saved a
  cache, job `prune_cache` of `repository.yml` (`scripts/ci/ci_cache_prune.py`) deletes, for each saved key,
  every older entry with the same kind, repository and target-branch prefix and key shape on the same cache
  ref, and the repository's pre-#1219 full Gradle entries
  (`repository-gradle-v3-<OS>-<arch>-<owner>-<repo>-develop-<fingerprint>-<commit>`, restored by no key now).
  The native Apple binary artifacts keep one entry per repository and machine (owner 22 Dec 2026): a new SwiftPM
  fingerprint replaces the older entry, whichever workflow saved it, and a run that does not save restores the
  repository's newest entry as a fallback. Workflow `ci-cache-budget.yml` sweeps the whole pool daily the same way;
  see the cache budget in `docs/convention-ci.md`.
  It keeps the key just saved and any newer entry of a concurrent run, never touches another repository's,
  kind's or target's entry, and prunes nothing for a kind whose saved key it cannot list. It logs each deleted
  key and size and `GET /actions/cache/usage` before and after. The execute job passes the saved keys as job
  output `saved_cache_keys`; a feature branch, tag, pull request or failed run saves nothing or does not
  qualify, so nothing is pruned. The job checks out only `scripts/ci`, never the source repository; it is the
  only job with `actions: write` (the calling jobs of `ci-gradle.yml`, `ci-xcode.yml`,
  `central-ci-dispatch.yml`, `repository-plan.yml` and `library-package-release.yml` grant it because a
  called workflow gets at most its caller's permissions). The job and its prune step are `continue-on-error`: a prune error, checkout failure or runner outage is a
  warning and never fails the run.

Steady-state cache budget (sizes measured 1 Dec 2026 for iptv-android and iptv-apple, `develop`):

| Entry | Kept | Size |
| --- | --- | --- |
| Android SDK packages (`repository-android-sdk-v1-...`) | 1 per repository and target | 2,497 MB |
| Gradle dependencies (`...-deps-<fingerprint>`) | 1 per repository and target | 1,288 MB |
| Gradle build outputs (`...-outputs-<fingerprint>-<commit>`) | 1 per repository and target | 257 MB |
| Swift compilation (`apple-compilation-v1-...`) | 1 per repository and target | 424 MB |
| Apple binary artifacts (`apple-binary-artifacts-v1-...`) | 1 per repository and machine | 188 MB (kubepilot about 1 GB) |
| Flutter SDK (`flutter-sdk-v1-...`, not pruned) | 1 per version and OS | about 350 MB |
| Tailscale (not pruned here) | 1 | 68 MB |
| Pre-#1219 Gradle full caches | 0 (deleted) | 0 |
| **Total** | | **about 4.7 GB of 10 GB** |

A repository whose target branch also saves Gradle caches (streamscape-media `main`) adds its own deps and outputs
entries; a new Gradle or SDK fingerprint replaces its entry instead of adding one.

GitHub cache retention/eviction still applies; a cache miss falls back to normal
authenticated registry resolution. Apple continues to use its separate native SwiftPM
artifact cache.

- `registry_oci_publish` — for an authorized Linux repository `release`, Central creates isolated Buildah/Skopeo and Helm registry authentication using the reviewed private registry write credential. Repository code receives authenticated tool defaults plus the fixed registry host, never the raw write token; image/chart namespaces and publication coordinates remain repository-owned.
- `backup_s3_read` — authorized repository `release` only. Central requires a separate private descriptor bound to the exact project, Agent State CI run, repository, tag/ref, observed source SHA, and release operation, then exposes one fixed read-only S3-compatible backup connection bundle only to `.ci/release.sh`. Backup selection, Barman/CloudNativePG restore, PostgreSQL topology, migrations, health/smoke checks, restored-data handling, and cleanup remain repository-owned. Periodic raw-log checkpointing is disabled while this capability is active; final text/artifact evidence is still secret-scrubbed before S3 upload.
- `protected_deployed_conformance` — Linux `test` validation only, and only when the same trusted grant also includes `private_network`. Central resolves a separate private `protected_deployed_conformance` Agent State descriptor bound to the exact repository/run, writes the approved HTTP/WSS scenario documents as mode-0600 files, projects a finite protected bundle into repository-owned environment names, executes one tracked no-argv Python certifier after the ordinary `.ci/test.sh` succeeds, stores only bounded private diagnostics/evidence, performs the descriptor's same-origin reset/readback, then deletes the private bundle. Public callers cannot select the target, scenario, credential, entrypoint, environment names, reset target, expected protocol statuses, or pass/defer semantics.

Capability authorization is private Agent State policy. Repository source cannot enable a capability,
choose a secret, select a private host, or provide an environment map.

For Central-managed Swift binary publication, a reviewed Central allow-list decides the consumer-side
registry read policy per repository; callers cannot select it. A listed repository has an owner-approved
credential-free read policy: the artifact control and the fresh consumers receive no registry credential, run
on the lane's required private network/TLS path and pass only when the exact artifact digest and size match.
Every other repository keeps strict authenticated reads. Publication and its own readback are always
authenticated, and consumers never receive publication credentials.

When an authentication capability is active, Central may materialize an ephemeral `HOME`, Git
configuration, `.netrc`, or Gradle properties for the duration of the operation. These are
implementation details, not additional repository-CI API variables. Repository code uses normal
Git/package-manager behavior and never reads the underlying credential values.

## Complete script environment reference

The supported repository-script interface is finite:

| Variable | Availability | Repository use |
| --- | --- | --- |
| `CI_HOST_OS` | Always | Read-only resolved host OS: `linux` or `macos`. |
| `CI_HOST_CLASS` | Always | Read-only reviewed generic class: `linux-hosted`, `linux-high-capacity`, `macos-hosted`, or `macos-high-capacity`. |
| `CI_OPERATION` | Always | Read-only fixed operation: `build`, `test`, `ui-test`, or authorized `release`. |
| `CI_INPUTS_JSON` | Always | Read-only canonical versioned semantic-input document. |
| `CI_LOG_DIR` | Always | Writable Central-owned directory for optional text diagnostics. |
| `CI_ARTIFACT_DIR` | Always | Writable Central-owned directory for bounded artifacts. |
| `CI_PROGRESS_FILE` | Always | Writable Central-owned text file for progress/heartbeat information. |

### Bounded live progress

`CI_PROGRESS_FILE` remains a private repository-owned diagnostic surface. Existing free-form lines are retained only in the private evidence/log path and are never copied into Agent State. A repository may additionally emit the reviewed structured subset by prefixing one compact JSON object with `CI_PROGRESS_V1 `:

```text
CI_PROGRESS_V1 {"kind":"plan","steps":["dependencies","build","tests"]}
CI_PROGRESS_V1 {"kind":"step","step":"dependencies","status":"running"}
CI_PROGRESS_V1 {"kind":"step","step":"dependencies","status":"succeeded"}
CI_PROGRESS_V1 {"kind":"step","step":"build","status":"running"}
```

The V1 plan is ordered and contains 1 through 32 unique product step IDs matching `[a-z][a-z0-9._-]{0,47}`. Step events contain only the planned step ID and one of `pending`, `running`, `succeeded`, `failed`, or `skipped`. No labels, timestamps, URLs, paths, selectors, logs, credentials, device identity, environment maps, topology, or arbitrary metadata are accepted. Invalid structured lines fail closed for public progress projection but do not change the product CI result.

Central combines the last safe structured product state with its fixed wrapper phases (`source-admission`, `private-capabilities`, `repository-entrypoint`, `evidence`, `cleanup-settlement`) and relays only that bounded current projection to the exact Agent State CI run. Repository scripts never receive Agent State mutation credentials and never call Agent State directly. Detailed child progress is relayed to an aggregate parent only when the tracked execution plan selects exactly one OS child; concurrent multi-OS children do not race one ordered Agent State progress row.

| `CI_OCI_REGISTRY` | `registry_oci_publish` Linux release only | Read-only fixed private OCI registry host. |
| `CI_BACKUP_S3_ENDPOINT` | `backup_s3_read` authorized release only | Fixed private S3-compatible backup endpoint. |
| `CI_BACKUP_S3_BUCKET` | `backup_s3_read` authorized release only | Fixed private production-backup bucket. |
| `CI_BACKUP_S3_REGION` | `backup_s3_read` authorized release only | Optional fixed region; empty when not required by the provider. |
| `CI_BACKUP_S3_ACCESS_KEY_ID` | `backup_s3_read` authorized release only | Read-only backup-store access-key identifier. |
| `CI_BACKUP_S3_SECRET_ACCESS_KEY` | `backup_s3_read` authorized release only | Read-only backup-store secret key. |
| `CI_PROTECTED_DEPLOYED_CONFORMANCE` | `protected_deployed_conformance` Linux test only | Informational `true`/`false`; protected targets, scenarios, credentials and identity values are passed only to the separately executed protected certifier, not through `CI_INPUTS_JSON`. |
| `CI_APPLE_TEAM_ID` | macOS `build`, `test`, `ui-test`, `device-test`, and authorized `release` | Existing Apple signing team identifier supplied by Central. Credential presence does not grant release authority. |
| `CI_APP_STORE_CONNECT_KEY_ID` | macOS `build`, `test`, `ui-test`, `device-test`, and authorized `release` | Existing App Store Connect API key identifier supplied by Central. Credential presence does not grant release authority. |
| `CI_APP_STORE_CONNECT_ISSUER_ID` | macOS `build`, `test`, `ui-test`, `device-test`, and authorized `release` | Existing App Store Connect issuer identifier supplied by Central. Credential presence does not grant release authority. |
| `CI_APP_STORE_CONNECT_API_KEY_P8_BASE64` | macOS `build`, `test`, `ui-test`, `device-test`, and authorized `release` | Existing App Store Connect API key material supplied by Central. Credential presence does not grant release authority. |

Repository stdout/stderr is captured automatically by Central. The primary Central log path
(`CI_LOG`), `RUNNER_TEMP`, credential files, runner labels, secrets and S3 object keys are internal
implementation details and are not supported repository-script inputs.

### Structured semantics

`CI_INPUTS_JSON` is a JSON object with `schemaVersion: 1` and an `inputs` object. Fields are
validated by Central against the operation schema before the repository script runs. The repository
then maps those semantic values to product-owned commands. It must not treat the JSON as arbitrary
argv or shell text.

For ordinary validation, the optional `build_configuration` semantic is deliberately finite:
`debug` or `release`. It is admitted only for `build` and `test`. This is a
configuration intent, not an Xcode/Gradle argument: the repository translates the value into its
own toolchain terminology. Absence means the repository's reviewed default. The value does not
authorize signing, provisioning, TestFlight/App Store publication, or the generic `release`
operation.

For `test` and `ui-test`, `test_selectors` is the same bounded semantic string-list: at most 64
items, each at most 240 characters from the reviewed selector alphabet, with leading-dash values
rejected. Central never translates selectors into tool arguments. The tracked repository entrypoint
validates its own selector namespace and maps the semantic packet to its fixed product test graph.
`ui-test` may continue to use the finite `ui_mode` values (`smoke` or `full-ordinary`) when no
custom selector packet is needed.

A minimal parser can be as small as:

```sh
python3 - <<'PY'
import json
import os

document = json.loads(os.environ["CI_INPUTS_JSON"])
assert document["schemaVersion"] == 1
inputs = document["inputs"]
target = inputs.get("product_target")
configuration = inputs.get("build_configuration", "debug")
print(target or "default", configuration)
PY
```

## Repository responsibilities

A repository owns only product/toolchain behavior. It must:

- provide the fixed `.ci/*` files needed by its admitted operations;
- when an operation needs more than one OS, provide tracked `.ci/execution-plan.json` with only the reviewed finite OS set;
- keep every supported entrypoint tracked, regular, non-symlinked and executable;
- make unsupported operations fail closed explicitly;
- parse `CI_INPUTS_JSON` and translate reviewed semantics into product-owned target/test/release choices;
- own Xcode, Gradle, Android SDK, Node, Python, Flutter, Maven and other toolchain commands;
- own product-local simulator/emulator/test-environment lifecycle where required;
- write optional diagnostics only to `CI_LOG_DIR`, `CI_ARTIFACT_DIR` and `CI_PROGRESS_FILE`; and
- avoid credential acquisition, runner selection, S3 upload, Agent State mutation and private-network setup.

### Minimal Linux build/test

```sh
#!/usr/bin/env bash
set -Eeuo pipefail
test "${CI_HOST_OS}" = linux
npm ci
npm test
npm run build
printf 'linux build complete\n' > "${CI_PROGRESS_FILE}"
```

### Minimal macOS build/test

```sh
#!/usr/bin/env bash
set -Eeuo pipefail
test "${CI_HOST_OS}" = macos
swift package resolve
swift test
printf 'macOS tests complete\n' > "${CI_PROGRESS_FILE}"
```

### Optional evidence

```sh
mkdir -p "${CI_LOG_DIR}" "${CI_ARTIFACT_DIR}"
printf 'phase=tests-complete\n' > "${CI_LOG_DIR}/summary.txt"
cp build/report.json "${CI_ARTIFACT_DIR}/report.json"
printf 'report-ready\n' > "${CI_PROGRESS_FILE}"
```

Central validates, scrubs and packages these locations under its fixed evidence bounds. Product
scripts must not upload them directly.

## Private Agent State configuration

A generic configuration example is:

```json
{
  "schemaVersion": 3,
  "repository": "organization/example-service",
  "capabilities": ["private_network", "registry_netrc"],
  "hostPolicy": {
    "operatingSystems": {
      "linux": {
        "default": "linux-hosted",
        "operations": {}
      }
    }
  }
}
```

This policy is private. Public Central source and documentation do not contain the concrete migration
ledger or consumer-to-capability/host bindings.

### Backup S3 read descriptor

When `backup_s3_read` is present in `repository_ci.capabilities`, the same private project state must carry `repository_ci_backup_s3_read_v1`. Its schema is deliberately identity-only: `schemaVersion`, `projectKey`, `ciRunId`, `repository`, `ref`, `sourceIsTag`, `sourceSha`, and `operation`. Every field must match the exact claimed Agent State release run and exact observed source, and `operation` must be `release`; otherwise capability admission fails closed. No endpoint, bucket, region, credential, backup selector, object prefix, command, or environment-map value is stored in Agent State.

The fixed endpoint/bucket/optional-region/read-only credentials remain Central secrets. They are projected only into the single tracked `.ci/release.sh` process through the five `CI_BACKUP_S3_*` variables. Central disables periodic raw-log checkpoints while the capability is active, then performs the normal configured-secret scrub and artifact quarantine before any final private S3 evidence upload. Repository code owns backup selection and all recovery/database/migration/application/smoke/cleanup behavior.

### Protected deployed-conformance descriptor

The generic capability authorization remains in `repository_ci.capabilities`. When `protected_deployed_conformance` is granted, the same private project state must also carry a separate `protected_deployed_conformance` descriptor. It is not a public workflow input. Schema version 2 binds exactly one repository, the `test` operation, one tracked `scripts/*.py` or `tools/*.py` no-argv entrypoint, a finite environment projection, the canonical SemVer release version, and a bounded same-origin reset/readback plan. The confidential target URLs, compressed scenario JSON and setup credential remain fixed Central secrets and are never stored in Agent State.

The environment projection maps only the finite bundle fields (`httpsTarget`, `wssTarget`, the two mode-0600 scenario paths, `setupCredential`, canonical `releaseVersion`, run id and a fixed live flag) to repository-owned variable names. Git SHAs, image/chart digests, deployed digests and environment hashes are not part of this release-identity projection. Central rejects duplicate names and Central-owned prefixes such as `CI_`, `GITHUB_`, `RUNNER_`, `AGENT_STATE_`, registry, S3, Cloudflare Access or runner credential variables. The protected certifier is executed only after the normal tracked `test` entrypoint succeeds. Its stdout must be one bounded JSON object; protected targets, scenario paths and setup credentials are rejected from the retained evidence.

The reset descriptor is lifecycle-only: it cannot change conformance expectations or pass/defer decisions. It may perform one same-origin authenticated POST/PATCH/DELETE with a subject selected from a protected scenario, followed by one same-origin GET readback whose exact scalar JSON-pointer value is checked. Redirects, transport errors, missing selectors, non-200 statuses, failed readback or incomplete private-file cleanup fail the Repository CI operation.

## Release authorization boundary

Release preparation is a plain job ([Preparing an Agent State release](../feature-specs/release.md#preparing-an-agent-state-release)).
Agent State queues it and ci-broker dispatches `prepare-release.yml` with `operation=prepare`, the integration branch
as `ref` and `options` `{version, tag, build_number?, kind?, runner_label?}`. In one job it checks out the branch with
a read-only token, refuses an existing tag, runs `scripts/ci/set-version.sh` (the project's own `.ci/set-version.sh
--version X.Y.Z [--build-number N]` wins; otherwise the standard version field of the kind) before the write token
exists, commits `Prepare release <tag>` if anything changed and pushes the branch and the new tag in one non-forced
atomic push. When the job passes, Agent State records the tag (the release version it asked for); the release job then
checks out that tag. The entry workflows no longer
take a `preparation` input.

`.ci/release.sh` is still the only generic product release entrypoint, but execution is separately
authorized by Central and requires an admitted immutable tag. The repository owns release commands,
targets, package coordinates, store metadata and product semantics.

Provider publication/signing credentials are not caller-selected capability names. Central supplies the
existing Apple signing/App Store Connect material only through the four fixed `CI_APPLE_*` variables
documented above for macOS Repository CI and includes those same values in its redaction surface.
Linux executions receive none of that secret material. Standalone `quality` receives none of that secret material on either host. Credential presence during macOS validation
does not grant release or publication authority: `.ci/release.sh` remains separately authorized by
Central and requires an admitted immutable tag. The repository-owned `.ci/release.sh` owns signing,
archive/export, validation, upload, and product release semantics; Central accepts no caller-selected
secret names, arbitrary environment maps, or product release commands. The direct immutable-tag `release.repository` semantic is
`release_kind=publish`; `release_kind=prepare` remains only for the existing aggregate library-package
preparation path while that compatibility flow is live.

An authorized Linux `release.repository` may additionally receive the privately granted `registry_oci_publish` capability. Central establishes isolated Buildah/Skopeo and Helm authentication and exposes only standard tool configuration plus `CI_OCI_REGISTRY`; the raw write token never enters the repository process. The repository owns image/chart names, namespaces, build/package commands, immutability checks, push/read-back behavior, and release decisions.

An authorized `release.repository` may also receive `backup_s3_read` only when its separate exact-run descriptor matches the current project, Agent State CI run, immutable source ref/SHA, repository, and release operation. Central exposes the fixed read-only S3 connection variables only to `.ci/release.sh`; it does not select backups or run Barman, CloudNativePG, PostgreSQL, migrations, application health checks, smoke assertions, or cleanup.

## Private evidence, retention and cleanup

Central captures repository stdout/stderr into a bounded private rolling log, retaining startup
context plus a terminal tail while continuously draining product output. The rolling capture stays
below the reviewed text-evidence limit, preserves enough overlap for configured-secret values that
cross a rollover boundary to remain detectable, and never changes the product exit status. Central
then scrubs configured secrets, packages bounded eligible evidence, and uses the shared private S3
transport. Stable-log replacement, retention and follow behavior are Central policy and are not
controlled by the repository.

Cleanup runs independently of product success. Ephemeral authentication files, private-network state
owned by the Central capability, log/evidence staging and other run-owned temporary state are removed
before lifecycle settlement. S3 availability does not widen repository execution authority.

## Migration checklist

A repository is migrated only when:

1. required fixed `.ci/*` files exist, are tracked and executable;
2. any multi-OS requirement is declared only through tracked `.ci/execution-plan.json`;
3. unsupported operations and invalid execution plans fail closed;
4. required private capabilities and OS-aware host policy are configured in trusted Agent State;
5. product/toolchain semantics live in repository scripts and consume only the documented interface;
6. required operations run through the generic executor on exact observed source, including concurrent Linux/macOS children where declared;
7. child-private logs/evidence, failure handling and cleanup behave correctly and the parent settles only after all children;
8. required representative live proof is recorded in the private migration ledger; and
9. only after the ledger has no remaining live caller for a compatibility lane may that lane be retired.

Release migration additionally requires the write-side publication plan above; migration must never be
declared merely because a validation entrypoint exists.

### Owner-approved Central Apple credential preflight (no device)

When Apple Development signing credentials require diagnosis, use **Actions →
Central Apple Credential Preflight → Run workflow** on protected `main`, after its
source has passed the normal Central PR review and merge. This manual,
Central-only workflow has no input fields or caller integration. It runs on a
GitHub-hosted `macos-latest` runner, so the proof does not depend on the
self-hosted physical-device Mac; ordinary PRs, schedules, device-test, release
workflows and product repositories cannot trigger it. Its GitHub Actions job
grants only `contents: read` and checks its protected source identity and hosted
runner class.

The step consumes the existing Central repository's Apple Development P12,
P12 password, Developer Team ID, App Store Connect P8 key, key ID and issuer ID
as **step-scoped secrets**. They are never forwarded to a product `.ci` script,
job output or external build. It imports the P12 into a transient isolated
keychain, selects the imported public leaf by the private-key-backed identity's
fingerprint, and validates the certificate's signed subject OU and trust. The
display-name suffix does not determine the Developer Team ID, and the P12 is not
decrypted a second time to read its public certificate. It signs and verifies a
throwaway Mach-O, and sends only an authenticated **GET** to Apple's fixed
App Store Connect certificates endpoint. Where the P12 public leaf serial is
available, the API check compares it internally against read-only certificates;
`403` is not evidence of a Team ID mismatch and issuer UUID is not Team ID.

The only console evidence is fixed stage/result categories (`P12_IMPORT`,
`PRIVATE_KEY_PRESENT`, `CERTIFICATE_READ`, `CERT_TEAM_MATCH`,
`CERT_TRUST_VALID`, `CERT_TRUST_DIAGNOSTIC`, `CODESIGN`, `CODESIGN_VERIFY`, `API_AUTH`,
`API_CERT_ACCESS`, `API_CERT_ACCOUNT_MATCH`, `CLEANUP`). No raw Security/OpenSSL/API output,
private certificate names, team identifiers, fingerprints, serials, private
paths, tokens or response bodies are printed. When Security reports
`CERT_TRUST_VALID=NO_VALID_IDENTITY`, the **optional, non-authorizing**
`CERT_TRUST_DIAGNOSTIC` classifies only the already imported public leaf's
validity dates and whether its known WWDR G3 issuer is present *in the
managed keychain*. It reports a fixed category such as `LEAF_EXPIRED`,
`LEAF_NOT_YET_VALID`, `VALID_LEAF_G3_ISSUER_NOT_IN_KEYCHAIN`,
`VALID_LEAF_G3_ISSUER_IN_KEYCHAIN`, `VALID_LEAF_OTHER_ISSUER` or
`UNDETERMINED`. Absence in the isolated keychain does not prove absence in
macOS trust stores. Only when that fixed diagnosis is
`VALID_LEAF_G3_ISSUER_NOT_IN_KEYCHAIN`, Central imports an Apple-published,
SHA-256-pinned WWDR G3 intermediate into that disposable managed keychain and
re-runs Security validation. It never changes system keychains, trust settings
or trust anchors. `WWDR_G3_PINNED_INTERMEDIATE_IMPORTED` means only that this
bounded repair was attempted successfully; the repeated Security `-v` result
and actual noninteractive signature remain mandatory proof. These diagnostics
do not otherwise relax certificate policy.
Failure does not authorize a certificate/profile mutation or a further physical-device test. The job and
its `always()` cleanup purge the transient P12/P8, probe and public certificate
before attempting keychain deletion. The managed keychain is only ever addressed
by its path (`docs/apple-signing-keychain.md`): no default keychain or search
list is read, changed or restored. The separate cleanup stage
preserves the credential results. After successful payload purge, a deletion
failure retains any undeleted managed keychain for a retry;
a filesystem purge failure remains a failed cleanup and must be resolved before
reuse. Treat **only actual terminal run
evidence**, not a green source self-check, as credential proof. Resolve a failed
stage at its demonstrated boundary: a public-certificate read or cleanup failure
does not establish invalid credentials. Resolve actual credential or trust
configuration privately before rechecking; the separate Media-owned iPhone
certification comes later.


## Read-only Kubernetes inspector: independently rotatable bearer token

The separately authorized fixed `inspection.cluster` operation uses the trusted
Central CI GitHub Actions repository secrets. It is not part of an
ordinary product `validation.repository` operation.

- `CLUSTER_INSPECTOR_KUBECONFIG_B64`: the **existing** base64-encoded read-only
  inspector kubeconfig with its original cluster address, CA, context and single
  inline `users[].user.token` scalar. **The owner does not need to edit or
  repack this secret** to rotate the token. For already migrated configurations,
  the selected user's `tokenFile: __CLUSTER_INSPECTOR_TOKEN_FILE__` placeholder
  remains supported. Alternate client keys/certificates, exec/auth-provider,
  username/password or a caller-selected tokenFile path are rejected.
- `CLUSTER_INSPECTOR_BEARER_TOKEN`: the raw, unencoded Kubernetes bearer token
  for that same limited read-only service account. Rotate this secret alone when
  it expires; do not repack the kubeconfig unless cluster connection details change.

Central rejects a missing secret or alternate embedded authentication. It
replaces the existing inline bearer token **only in the ephemeral rendered
kubeconfig**, writes the new bearer token to a mode-0600 file under the job's
`RUNNER_TEMP`, references *only its absolute path* using Kubernetes `tokenFile`,
and removes **both files** unconditionally after the attempted inspection. Neither
bearer-token bytes nor private kubeconfig content is CI output; scrubbed private
logs remain protected. The configured kubeconfig RBAC may not read Kubernetes
Secrets or mutate resources. A valid token does not by itself prove Tailscale
subnet reachability, API/firewall access, or a successful read-only inspection.

## Default Docker Hub read authentication

Central configures isolated Docker Hub read credentials before Linux repository
execution, the fixed Python profile, native image/chart publication, and OCI
reproducibility pulls. This is shared infrastructure setup: agents and product
CI requests do not request a capability or select a registry. The fixed
`DOCKERHUB_USERNAME` and `DOCKERHUB_READ_TOKEN` secrets authenticate reads using
Docker or containers/image tooling. Missing or rejected credentials fail setup
rather than falling back to anonymous pulls.

Credentials use private per-job files, remain separate from publication
authority, and are removed during unconditional cleanup. Private evidence
scrubbing covers the raw credentials and their derived authentication value.
Existing private-registry publication checks and permissions still apply.

### Private log, screenshot and release-archive storage

Central writes private text logs, bounded evidence archives, screenshots and kept
release archives to one bucket of the owner's S3 API, reached
over Tailscale. The endpoint and bucket are not in this public repository: the GitHub Actions secrets
`S3_ENDPOINT` (https URL) and `S3_BUCKET` are mapped explicitly through every workflow (never `secrets: inherit`);
a repository variable of the same name is only a fallback when the secret is empty. The helper has no default and
fails closed without either.
The credentials are the GitHub secrets `S3_GITHUB_TRANSPORT_ACCESS_KEY` and
`S3_GITHUB_TRANSPORT_SECRET_KEY`. The shared `actions/s3-upload` action (script
`scripts/ci/s3_put.py`, standard library SigV4) is the only writer and accepts only
these key layouts:

- `logs/<project>/<request_id>/<stage>/<file>` one-object logs of the restored workflows behind ci-xcode and
  ci-gradle (`repository.yml`, `android.yml`, `apple.yml`, `apple-swiftpm.yml`, `maven.yml`).
  `<stage>` is the broker operation the entry workflow's `dispatch` job is named after (`lint`, `test`, `build`,
  `ui-test`, `release`), so `agent-runner ci logs <id> --stage <operation>` finds it. The text log is
  `final.log` when its job is the only log producer of the stage (a single-OS repository plan, the Android Play and
  Apple TestFlight release); otherwise each job keeps an OS- or workflow-distinct `.txt` name in the same folder.
  The seed, the live checkpoint and the final upload of one job share that one key.
- `screenshots/<project>/<id>/<file>`
- `releases/<project>/<release version>/<file>` (plain version, no hashes)

Stage logs are not written to S3: `actions/loki-log-stream` (`phase: start` before the stage, `phase: stop`
with `if: always()` after it) ships the growing log to Loki with stock Grafana Alloy (pinned release, sha256 checked;
`scripts/ci/loki_stream.py` only fetches, configures and supervises it), line by line with the labels `project`,
`request_id`, `stage`, `source=github`, `service_name=ci` and `os`. The redaction covers every `CI_SECRET_*`
environment value (also `\n`-escaped, JSON-escaped, URL-quoted and base64) in one `stage.replace`; its configuration
holds the values, so it is written 0600 and deleted as soon as Alloy is ready. At the stop the supervisor waits until
Alloy has sent every line it read (the Alloy release is cached with `actions/cache` per version and runner image, and kept in
`~/.cache/loki-alloy` on a machine that runs many jobs; it is downloaded and checked only on a cache miss); a line Loki refuses or drops, or that is not sent within 60 s, fails the job. The
level of a line is not computed anywhere: the repository writes `[ERROR]`, `[WARNING]`, logfmt `level=` or JSON and
Loki's own detection reads it (`detected_level`).

`repository.yml` streams while the entrypoint runs (ci-workflows #1289): `Connect Loki for the live CI log stream`
(`phase: connect`: joins the private network when needed and requires Loki) runs before the entrypoint, the
entrypoint step launches the Alloy supervisor on `central-repository-ci.log` before it unsets the `CI_SECRET_*` values (it is
the one process besides the checkpoint helper that holds them, to scrub each line), and `Stop the live CI log stream
to Loki` (`phase: stop`, `always()`) flushes the rest before the final scrub. A log compacted into a new file by the
bounded capture is followed from the end of the new file. `device-test` keeps the end-of-run push
(`Start pushing the scrubbed private repository CI log to Loki`); `apple.yml` and `android.yml` also still push at
the end of the run.

When the endpoint is not yet reachable on a GitHub-hosted runner, the action connects
the reviewed Tailscale capability first. Log text is scrubbed of configured secrets
before upload exactly as before. Older workflows keep their Agent State calls; Android's finish records the log's object key as `diagnostic_key`. Retention is a bucket lifecycle rule set by
the owner on the bucket, not a Central workflow. A failed upload is a failed run; there is
no issue-comment fallback.

### Native test selector lists

`test_selectors` is a JSON list of literal native selectors. It can mix whole
classes with several methods from the same or different classes:

```json
{"test_selectors":["example.WholeSuite","example.SharedSuite#firstMethod","example.SharedSuite#secondMethod","example.OtherSuite#thirdMethod"]}
```

Central preserves the list and its order in `CI_INPUTS_JSON`; the repository's
fixed `.ci/test.sh` selects the native CLI arguments. Central does not parse
framework-specific class/method relationships or create one job per selector.
The native runner controls execution parallelism. Existing bounds remain:
64 entries, 240 characters per entry, and 2048 bytes for semantic inputs.

### Hosted Xcode 27 image

The reviewed runner label `xcode-27` maps to the existing `macos-hosted` class.
It is GitHub's arm64 Xcode 27 image, selected through the existing Agent State
per-project macOS runner setting. It does not change other projects' defaults.
The class only names the host; the job's `runs-on` is the admitted label itself
(ci-workflows #1299).
A multi-OS request carrying this macOS label still resolves its Linux leg to
`ubuntu-latest`. No repository script or new workflow input selects a host.

A hosted macOS job that ends `cancelled` with no runner and no steps was ended by
GitHub, not by a workflow, ci-broker or the agent runner: its check-run annotation
reads `The job was not acquired by Runner of type hosted even after multiple
attempts`. It means GitHub assigned no runner of that label. Request it again.
