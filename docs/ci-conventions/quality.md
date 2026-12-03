# Convention: generic quality entry (Swift and Kotlin)

`scripts/ci/quality_report.py` is the one quality entry per language family (owner, 2 Dec 2026: no per-repository
quality script). It runs the same way on a developer or agent machine and inside a CI job:

```
python3 scripts/ci/quality_report.py run --family swift|kotlin --source <repository> --out <dir> \
  [--project <key>] [--request-id <id>] [--branch <b>] [--commit <sha>]
```

| Family | Analyzers (pinned in `PINNED`) | Raw output in `--out` |
| --- | --- | --- |
| `kotlin` | Detekt 1.23.8 (SARIF), PMD CPD 7.9.0 | `detekt.sarif`, `cpd.xml` |
| `swift` | SwiftLint 0.58.2 (JSON), PMD CPD 7.9.0, Periphery 3.0.1 (JSON, only when the binary is installed) | `swiftlint.json`, `cpd.xml`, `periphery.json` |

Excluded from every analyzer (`EXCLUDES`): build and derived-data output, dependency checkouts, generated, vendor and
third-party code, fixtures, snapshots and test sources. A repository's own `.swiftlint.yml` or `detekt.yml` is used when
tracked and is part of the config hash.

## Report (contract v1, `schemaVersion` 1)

`report.json` holds: `family`, `project`, `repository`, `branch`, `commit` (exact), `requestId`, `scope`, `configHash`,
`tools[]` (`name`, `version`, `status` `complete|partial|error`, `findingCount`, `note`), `complete`, `counts`
(`total`, `bySeverity`, `byTool`) and `findings[]` (`tool`, `rule`, `severity`, `message`, `path`, `line`, `endLine`,
`locations[]` (several for a clone group), `fingerprint`). A fingerprint ignores line numbers and numbers in messages,
so it survives code moving inside a file.

## Report-only

* Findings never fail the run. A tool that could not run (`error`, e.g. unreadable output or a missing analyzer) exits 1. A partial scan (a file a tool could not parse) is reported as `partial`, not as a failure.
* `run` writes `--out/report.json`. `upload --report <file>` (ci-workflows #1291) maps it to the Agent State quality report
  contract and calls `agent_api.upload_quality_report` with the Agent State access the CI already has
  (`AGENT_STATE_SUPABASE_URL`, `AGENT_STATE_SUPABASE_SECRET_KEY` in its environment); there is no
  quality-specific token or secret. A failed upload exits 1 (findings never do). The workflow runs it in the separate
  `upload_quality` job of `repository.yml`, after the `execute` job (which hands `report.json` over as a GitHub
  artifact) has ended, because Agent State accepts a report only for a terminal request; a `ci_mismatch` answer is
  retried for a bounded time (30 tries, 20 s apart). The access is set only on that one upload command, never on the analyzers.
* Raw XML, JSON and SARIF are the files in `--out`; the workflow stores them in S3 next to the request log.

Tests: `tests/test_quality_report.py` (fixture output of each analyzer: clone group with several locations, rule
findings, tool error, empty scan, partial scan, and exit-code behaviour).
