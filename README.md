# CI Workflows

`ci-workflows` provides reusable GitHub Actions execution and infrastructure for projects in the [StreamScapeTV](https://github.com/StreamScapeTV) organization. The repository's GitHub address is [`StreamScapeTV/ci-workflows`](https://github.com/StreamScapeTV/ci-workflows); its Agent State project key is `ci-workflows`.

The goal is a **small, predictable, product-neutral CI layer**. Each consuming repository owns its build commands and tests. Central CI handles trusted request admission, host selection, source checkout, permitted infrastructure credentials, bounded evidence, and cleanup.

> **Availability:** The source is MIT-licensed, but some execution paths depend on organization-operated Agent State, private GitHub/registry permissions, macOS devices, or other owner-configured services. The repository is not a plug-and-play hosted CI service. Contributors do not need access to those services to propose source or documentation changes.

## How CI runs

CI runs only when an agent requests it. The agent runner (via ci-broker) dispatches one of two kinds of workflow, chosen by Agent State from the project's `ci_kind` (flutter, xcode, swiftpm, gradle, node, python, dotnet):

- [`ci-pipeline.yml`](.github/workflows/ci-pipeline.yml), the generic pipeline: every `lint`, `build`, `test` and `release`, the stages of a job (`lint` alone, or one or several of the others) in one run and one workspace, with the `kind` and the `stages` as inputs.
- `<kind>-quality.yml` and `<kind>-ui-test.yml` (flutter, xcode, gradle): the two single operations outside a pipeline, thin callers of [`ci-kind-stage.yml`](.github/workflows/ci-kind-stage.yml).

A release without a tag is prepared by [`prepare-release.yml`](.github/workflows/prepare-release.yml) first.

A project checks in executable entrypoints under its own `.ci/` directory (`.ci/lint.sh`, `.ci/build.sh`, `.ci/test.sh`, `.ci/test-ui.sh`, `.ci/release.sh`); without one, the kind's own script under `scripts/ci/<kind>/` runs. The conventions, the cache budget and the stage list of each kind are in [docs/convention-ci.md](docs/convention-ci.md). Product repositories do not choose runner labels, secret names, raw shell commands, or credential mappings. The per-ecosystem entry workflows (`ci-gradle`, `ci-xcode`, `ci-node`, `ci-python`, `ci-dotnet`) and the repository route behind them (`central-ci-dispatch`, `repository-plan`, `repository`, `android`, `apple`, `apple-swiftpm`, `maven`, `library-package-release`) are retired (owner, 23 Dec 2026, ASS#837).

Separately governed paths that remain have a genuinely different trust, platform, or release boundary:

- **Specialized evidence:** Apple screenshot review and other currently authorized native/device-validation exceptions, until live consumers migrate safely. Android screenshots use the product-owned generic repository UI route.
- **Release/publication:** tag-controlled image, chart, library, and app distribution paths, with publication-specific permissions and readback.
- **Infrastructure:** branch maintenance and approved inspection.
- **Repository self-validation:** workflow tests and runner-image checks, independent of a product's `.ci/` scripts.

These paths are not a reason to keep legacy *ordinary* product build/test profiles. Those were already pruned as repositories adopted `.ci/`. Further simplification—including reducing visible dispatch complexity and retiring unused specialist routes—is tracked in [#1076](https://github.com/StreamScapeTV/ci-workflows/issues/1076), with existing consumer and dependency gates. Do not remove a workflow purely because its job appears in the Actions graph.

The authoritative **path inventory** is [`INVENTORY.yaml`](INVENTORY.yaml). We intentionally do not maintain another list of workflow filenames in this README.

## Repository layout

| Location | Responsibility |
| --- | --- |
| `.github/workflows/` | GitHub-required dispatcher, callable workflows, and distinct event/permission boundaries |
| `actions/` | Reusable Central actions where repeated mechanics justify them |
| `scripts/ci/` | Source validation, bounded CI helpers, private evidence and lifecycle mechanics |
| `tests/` | Source, workflow, security and regression checks |
| `docs/` | Consumer guidance and capability audits |
| `feature-specs/` | Rules for the owner-controlled feature specifications, which are in Agent State (`agent-client work feature list`, `work feature show KEY`) |
| `AGENTS.md` | Repository-specific engineering and authority rules |

## Developing and contributing

You can inspect workflows and run focused checks without connecting to private StreamScapeTV services. For example, with the Python in `.python-version` (the script installs `requirements-test.txt` into its own venv):

```bash
python3 scripts/ci/run_tests.py tests.test_ci_pipeline tests.test_kind_stage_workflows
```

GitHub's [CI workflows self-check](.github/workflows/self-check.yml) runs the broader source and contract suite. A passing source check does **not** prove a real device, registry publication, private-network path, or deployed application.

Please read [CONTRIBUTING.md](CONTRIBUTING.md) before proposing a change. For help, see [SUPPORT.md](SUPPORT.md); report security concerns through [SECURITY.md](SECURITY.md). Participants follow our [Code of Conduct](CODE_OF_CONDUCT.md).

## License

Released under the [MIT License](LICENSE). The existing copyright and license terms remain unchanged.

The trusted `integration_test_fixtures` capability gives authorized Repository CI
`test` and `ui-test` entrypoints the existing fixed test-account/source
bundle through `CI_TEST_FIXTURE_FILE`, a private temporary JSON file. Product
`.ci` scripts own provider validation, capture and packaging. Missing grants expose
no file; Central always removes it during cleanup. This does not migrate or
retire the existing screenshot routes by itself.
