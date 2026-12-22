# Convention-based CI (design, 22 Dec 2026)

Status: accepted by the owner (22 Dec 2026). This design replaces the earlier Python runner (`ci_run.py`, `ci_kind.py`; removed).

**Goal:** a standard project (Flutter, Xcode, SwiftPM, Gradle, Node, Python, .NET) is linted, built, tested and released
**without a `.ci/` directory**, and no stage repeats work another stage did.

## Shape

- **One workflow per kind and stage:** `.github/workflows/<kind>-<stage>.yml`, dispatchable and reusable:

  | kind | lint | build | test | ui-test | release |
  | --- | --- | --- | --- | --- | --- |
  | flutter | ✓ | ✓ | ✓ | ✓ | ✓ store build + TestFlight/Play |
  | xcode | ✓ | ✓ | ✓ | ✓ | ✓ archive + TestFlight |
  | swiftpm | ✓ | ✓ | ✓ | – | – (stays on `library-package-release.yml`) |
  | gradle | ✓ | ✓ | ✓ | ✓ | ✓ bundle + Play |
  | node, python, dotnet | ✓ | ✓ | ✓ | – | ✓ image + Helm chart (`ci-oci-release-stage.yml`) |

  Inputs are the same as the existing entries: `request_id`, `repository`, `ref`, `is_tag`, `operation`, `options`.
  `run-name` carries the request id. The called job has the `stage <op> requested|passed|failed|skipped` steps that
  ci-broker reads.
- **Each workflow is a thin wrapper around ONE short shell script**, `scripts/ci/<kind>/<stage>.sh`. A script holds the
  tool commands only, for example `flutter pub get` + `flutter test`. Options reach it as environment variables
  (`CI_PRODUCT_TARGET`, `CI_SCHEME`, `CI_DESTINATION`, `CI_TEST_PLAN`, `CI_TEST_SELECTORS`, `CI_VERSION`,
  `CI_BUILD_NUMBER`, `CI_OUT`). Exit 78 reports a stage skipped. Everything shared stays in YAML and the composite
  actions: source and private network (`ci-setup`), toolchains (`setup-flutter`, setup-java, setup-node), the Loki log
  stream, and running the script with its log (`ci-run-script`). The two reusable workflows are `ci-kind-stage.yml`
  (lint/build/test/ui-test) and `ci-kind-release.yml`.
- **Override:** a project's tracked executable `.ci/<stage>.sh` replaces the standard script of that stage.
- **Scripts ref:** `scripts/ci` is checked out at `options.ci_scripts_ref` when it is given, else at the workflow's own commit.

## The project carries its configuration (owner, 22 Dec 2026)

A stage script is only the standard tool commands (`flutter pub get`, `flutter test`, `flutter build appbundle`, `xcodebuild ...`,
`./gradlew test`, `npm test`), at most about 10 lines. Everything project-specific lives in the project's own tool configuration:
`pubspec.yaml` and `analysis_options.yaml`, the shared Xcode scheme and `ExportOptions.plist`, the Gradle build files, the
`package.json` scripts, `pyproject.toml`, the `.csproj`. A project that needs more than the standard commands fixes its own
configuration; a `.ci/<stage>.sh` override is the exception for a genuinely different stage, never a place to grow a build system.

## No redundant work

- Each stage builds only what it needs, in one job. xcode-test runs `build-for-testing` and then `test-without-building`
  in the same job. flutter-test is `flutter test` (Dart VM, no app build). gradle-test runs the test tasks only. swiftpm
  and dotnet tests let the tool build what the tests need.
- **A release never runs lint, test or ui-test.** Agent State requests it only after those passed. `<kind>-release`
  builds the signed artifact **once**. For apps, a separate publish job in the same workflow gets that file through
  upload-artifact/download-artifact and uploads it (`scripts/ci/publish/testflight.sh`, `play.sh`). It never builds again.
- **Never publish twice.** The version is `options.version`. `scripts/ci/publish/check-unpublished.sh` runs before the
  build and again before the upload. It refuses the version when its GitHub release exists, or when a tag of that name
  exists other than the tag the release is built from. The store scripts also refuse a build that App Store Connect or
  Play already has. For OCI releases, the registry refuses an existing image or chart version.

## Opt-in and what stays

Projects opt in through the Agent State setting `ci_kind`. The existing entries (`ci-gradle`, `ci-xcode`, `ci-node`,
`ci-python`, `ci-dotnet`, `central-ci-dispatch` → `repository.yml`) stay unchanged for every project without `ci_kind`,
and always for iptv-apple, iptv-android and streamscape-media.

## Other repositories

- **Agent State:** the workflow name is `ci_kind + '-' + operation` (for example `flutter-test`). `remote_run` sends
  `options.runner_label`, `ci_scripts_ref` and, for a release, `version` and `build_number`.
- **ci-broker:** add the `<kind>-<stage>` names to its workflow allow-list.
- **agent-client:** when a project has no `.ci/<stage>.sh`, it runs `scripts/ci/<kind>/<stage>.sh` from its
  ci-workflows cache at `ci_scripts_ref`, with the same environment variables.
