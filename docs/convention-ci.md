# Convention-based CI (design, 22 Dec 2026)

Status: accepted (owner, 22 Dec 2026). Steps 2 (`ci_kind.py`, `ci_run.py`) and 3 (`ci.yml`) are implemented. The five entry
names call `ci-ecosystem.yml` directly, beside `ci.yml` (same one job, one nesting level less than calling `ci.yml`).
Dotnet keeps its toolchain-container job until income-tax sets `ci_kind` and moves to the convention.
Step 7 is implemented: `ci_publish.py` publishes the file the release stage built (`OUT/dist/release.json`), the release
version is `options.version` (else `VERSION` / `pubspec.yaml`), and a version whose tag or GitHub release already exists is
refused before anything is built. On `ci-gradle`/`ci-xcode` release stays on `central-ci-dispatch`; a project gets the
convention release when Agent State names the `ci` workflow for it (step 8).

**Goal (owner, 22 Dec 2026):** a standard project (Flutter, Xcode, SwiftPM, Gradle, Node, Python, .NET) is linted, built,
tested and released **without a `.ci/` directory**. Each artifact is built **once**: test and release reuse the build and
never run it again. Agent State decides where a job runs: a machine's agent-client, or GitHub through ci-broker. Both
run **the same shared scripts** from this repository. The executors stay thin.

## 1. Project kinds and their default commands

`OUT` is the build output directory of the request (section 4). `P` is `options.product_target`
(`android`, `ios`, `tvos`, `macos`). `C` is `options.build_configuration` (`debug` or `release`).

| Kind | lint | build (once) | test (reuses build) | ui-test (reuses build) | release |
| --- | --- | --- | --- | --- | --- |
| `flutter` | `dart format --set-exit-if-changed .`, `flutter analyze` | `flutter pub get` once; then per `P`: `flutter build apk --debug` or `flutter build ios --simulator --debug` | `flutter test` (Dart VM, needs no platform build) | `flutter drive --use-application-binary <OUT app>` on the platform built | `flutter build ipa --export-options-plist` or `flutter build appbundle --release`, then the shared upload (TestFlight / Play) |
| `xcode` | `swiftlint lint --strict` if `.swiftlint.yml` | `xcodebuild build-for-testing -derivedDataPath OUT/dd` | `xcodebuild test-without-building -xctestrun OUT/dd/…xctestrun` | same as test, with the UI test plan | `xcodebuild archive` + `-exportArchive` (machine signing, NS-45.2), then the shared TestFlight upload |
| `swiftpm` | as xcode | `swift build --build-tests -c C --scratch-path OUT/spm` | `swift test --skip-build --scratch-path OUT/spm` | – | the shared package/binary release (today `apple-swiftpm.yml`) |
| `gradle` | `lintDebug` (Android) or `check -x test` | `assembleDebug compileDebugUnitTestKotlin` (Android), else `assemble testClasses` | `testDebugUnitTest` / `test` in the **same Gradle invocation directory**, so it is up to date | `connectedDebugAndroidTest` (device hosts only) | `bundleRelease`, then the shared Play upload, or `publish` for a library |
| `node` | `npm run lint`/`typecheck` | `npm ci` once, then `npm run build` | `npm test` | `npm run test:ui` if present | OCI image + Helm chart (`ci_release.py`), or `npm publish` |
| `python` | `ruff check .` if configured | venv + dependencies once, then `python -m build` if `pyproject.toml` | `pytest` / `unittest` in the same venv | – | OCI image + Helm chart, or a package publish |
| `dotnet` | `dotnet format --verify-no-changes` | `dotnet restore --locked-mode`, `dotnet build -c Release` | `dotnet test --no-build -c Release` | – | OCI image + Helm chart |

A stage the kind does not cover is **skipped** and the log says why. A skipped stage never fails the request. The
Node and Python rows already exist (`scripts/ci/ci_stage.py` `node_parts`/`python_parts`, run by `ci_run_job.py`).
The Gradle, Xcode and SwiftPM rows partly exist as dead code: `ci_stage.py` `gradle()`, `xcode()` and `xcode_chain()`
(build-for-testing / test-without-building) are called by no workflow today. `ci-gradle.yml` and `ci-xcode.yml` hand
every request to `central-ci-dispatch.yml`, then to `repository.yml`, which requires `.ci/<op>.sh`
(`repository.yml:314-341`). Flutter has no convention at all.

**The release target is data, not a script.** For OCI, `Dockerfile`/`Containerfile` at the root and
`charts/<repo>/Chart.yaml` give the defaults; `.ci/release.json` is needed only when they differ. For apps, Agent State's
`release_workflow.options.release_kind` (`testflight`, `play`, `package`) gives the target. The version comes from the
root `VERSION`, or from `pubspec.yaml` for Flutter. The build number comes from Agent State (`release_build_numbers`, NS-30.2).

## 2. Where the kind comes from, and how a project overrides one operation

1. **Agent State project setting `ci_kind`** (optional enum: the kinds above). If it is set, it decides.
2. **Otherwise auto-detect** with `scripts/ci/ci_kind.py detect <dir>` on tracked root files, first match wins:
   `pubspec.yaml` → flutter; one root `*.xcworkspace`/`*.xcodeproj` → xcode; `Package.swift` → swiftpm;
   `gradlew` + `build.gradle(.kts)` → gradle; `*.sln`/`*.csproj` → dotnet; `package.json` + lockfile → node;
   `pyproject.toml`/`requirements*.txt` → python. If two kinds of the same priority match (income-tax: dotnet and pnpm),
   the request fails with "set ci_kind".
3. **Override of one operation:** a tracked executable `.ci/<op>.sh` replaces that operation only. This is the
   transition rule `ci_stage.py` already applies. An override can run the standard step and then its own extra steps,
   with `ci std <op>` (the shared runner, section 3). For example, directus-front's `test.sh` becomes
   `ci std test && tool/run_directus_smoke.sh`.

Options that are not commands (scheme, `product_target`, `build_configuration`) stay where they are today: the
per-operation default options of `ci_offload_operations` (NS-27.9) and the options of the job.

## 3. One shared script set for GitHub and agent-client

`scripts/ci/ci_run.py <op> --source DIR --out OUT [--kind K] [--options JSON] [--skip build,test]` is the only entry:

- It resolves the kind (section 2). It runs the **ladder** below the operation (build < test < ui-test < release) in one
  process, minus the stages in `--skip`. It writes each stage's log, and `OUT/result.json` with one result per stage.
- It is the existing `ci_stage.py` resolver plus `ci_run_job.py`, extended with Flutter, the Xcode/SwiftPM chain and
  .NET. It has no knowledge of GitHub: secrets come in as environment variables from either executor.

**GitHub:** one generic entry workflow `ci.yml`. It extends the `ci-ecosystem.yml` that the open unify-entry work adds
for node/python/dotnet, and runs `ci_run.py` on the hosted image chosen by `runner_label`. During the transition,
`ci-gradle`, `ci-xcode`, `ci-node`, `ci-python` and `ci-dotnet` remain one-line callers of it.
**Locally:** agent-client runs the same `ci_run.py`, from a checkout of this repository **at a pinned commit**.

What this needs:

- **Agent State:** a global setting `ci_scripts_ref` (a full commit SHA of ci-workflows `main`). `remote_run` sends it in
  `options` and the workflow checks out `scripts/ci` at that SHA. `get_machine_config` returns it to the client. A
  project setting `ci_kind`. `remote_run` adds `ci_kind` and the `skip` list of section 4.
- **agent-client:** a read-only cache `~/.local/state/agent-client/ci-workflows/<sha>` (fetch, check out the SHA,
  verify `HEAD`; gc removes old SHAs). Change `lib/jobs/operations.mjs` `resolveOperation`: when no
  `<operations_dir>/<op>.<ext>` exists, run `python3 <cache>/scripts/ci/ci_run.py <op> --source <cwd> --out <OUT>` and
  do **not** refuse. Pass the job's options and the vault secrets of NS-45.3 as they are.
- **ci-broker:** add `ci` to `WORKFLOWS` (`app.py:37`). Nothing else: it already dispatches the workflow that Agent State names.

## 4. Build once: how outputs flow, and what is redundant today

- **Within a request:** build, test and ui-test run in **one job / one process** and share `OUT`: DerivedData or
  `.xctestrun`, the SwiftPM scratch path, the Gradle project and daemon, the venv, `node_modules`, `bin/Release`.
  Nothing is uploaded between them. The Linux ladder in `repository.yml` (`:461-500`) already works this way. macOS
  and Flutter get the same treatment, and the ladder's `host_os == "linux"` limit (`repository.yml:478`) goes away.
- **Across requests of the same commit:** Agent State already knows which stages passed for `(project, SHA, options)`.
  `remote_run` and the local job send `skip=[stages that already passed]`. A `test` request after a passed `build`
  rebuilds only what the test needs (Gradle and Xcode caches make that cheap). A **release never runs lint, test or
  build again** when the SHA already passed them.
- **Release** builds the signed artifact (ipa, aab, image) **once**, in the release job, and uploads that same file.
  A debug test build is not a store artifact, so the only reuse that is correct is "do not re-run the gates". On
  GitHub, where publishing is a separate job (its secrets stay isolated), the build job does `upload-artifact` of
  `OUT/dist` and the publish job does `download-artifact`. It never rebuilds.
- **Locally:** each job gets a fresh `job-<id>` checkout (`agent-client/lib/resources/checkout.mjs`), so the ladder in
  one job is the unit. `OUT` lives at `~/.cache/agent-client/ci-out/<project>/<sha>/<kind>-<P>-<C>`, so a later job of
  the same commit finds the DerivedData / `.xctestrun`. gc removes it with the commit's worktrees.

Redundant work today:

| Where | What runs twice |
| --- | --- |
| `ci-node.yml` header and `docs/ci-conventions/node.md` "Operation release" | release re-runs lint, test and build in the same run, even after the SHA passed them |
| `repository.yml:478` | the build-once ladder is for Linux only, so a macOS `test` request builds again in `.ci/test.sh` (iptv-apple `.ci/test.sh:135-146` falls back to build+test) |
| agent-state-dashboard `.ci/release.sh:28-32` | `npm ci` and `npm run validate` (= test, typecheck, build) again |
| ci-broker `.ci/test.sh:11`, `.ci/release.sh:23` | `self-check` from build; release runs the whole `test.sh` again |
| crypto-manager `.ci/release.sh:194` (`lib.sh:447-455`) | all build checks, unit tests, postgres and helm again |
| income-tax `.ci/release.sh`; `scripts/ci/test.sh:22-27` | release runs `test.sh` again; test rebuilds when build's output is missing |
| agent-state-supabase `scripts/run_release_gates.sh` | test runs `run_source_checks.sh` (the build) again |
| directus-front `.ci/release.sh:309,441` | `pub get` again; `flutter build` through fastlane (the signed build is legitimately separate) |
| finance-hub `fastlane/Fastfile:64,71,116` and `publish/*.sh` | its own build path beside the CI build |

## 5. Migration: numbered PRs

1. **ci-workflows:** this document.
2. **ci-workflows:** `ci_kind.py` and `ci_run.py`, built from `ci_stage.py` and `ci_run_job.py`, adding Flutter, the
   Xcode/SwiftPM chain, .NET and `--skip`. Unit tests only. No workflow changes yet.
3. **ci-workflows:** `ci.yml`, built on the unify-entry `ci-ecosystem.yml`. The five entry names become thin callers of
   it. Xcode and Gradle lint/build/test/ui-test leave `central-ci-dispatch` → `repository.yml`; the release routes of
   iptv-* stay there for now.
4. **Agent State** (one forward migration): `ci_kind`, `ci_scripts_ref`, the `workflow` value `ci` accepted, and
   `remote_run` sending `ci_kind`, `ci_scripts_ref` and `skip`. A few behavior tests; the contract is regenerated.
5. **ci-broker:** `ci` in `WORKFLOWS`.
6. **agent-client:** the ci-workflows cache at `ci_scripts_ref`, the `resolveOperation` fallback to `ci_run.py`, `OUT`
   per commit, gc of both.
7. **ci-workflows:** shared release steps that take the built file: `release_testflight` (App Store Connect API key
   from the vault or GitHub secret), `release_play`, and the existing `ci_release.py` OCI path with the release.json defaults.
8. **Projects, one PR each, in this order** (standard first; each PR deletes the scripts the convention covers):
   finance-hub (flutter: set `ci_kind`, drop `scripts/ci/local.sh` from CI) → disposable-test-mcp-project →
   mcp-server → agent-state-dashboard (`.ci` keeps only `release.json`, if needed) → ci-broker → directus-front
   (keeps `.ci/test.sh` = `ci std test` + Directus smoke) → iptv-android (gradle) → iptv-apple (xcode; release off
   `-allowProvisioningUpdates`, NS-45.2) → streamscape-media (swiftpm + library, last).
   **They keep genuine overrides:** agent-state-supabase `test` (Supabase stack), crypto-manager `test` (postgres)
   and deployed smoke, income-tax `test`/`release` (backup rehearsal; and `ci_kind`, because it is mixed), flux and
   organization-rules (repository-specific checks).
9. **ci-workflows:** delete `central-ci-dispatch.yml`, `repository-plan.yml`, `repository.yml`, `android.yml`,
   `apple.yml` and the `.ci`-only paths once no project routes there; update `INVENTORY.yaml`, README and
   `docs/repository-ci.md`.

Open questions for the owner: (a) whether `ci_kind` should be required (no auto-detect), which is simpler to reason
about; (b) whether Flutter iOS validation `build` should also run the simulator smoke that directus-front runs today, or
leave it to `ui-test`.
