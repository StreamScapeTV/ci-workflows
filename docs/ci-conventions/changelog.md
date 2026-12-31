# Convention: CHANGELOG.md and release notes

Central understands one optional file, `CHANGELOG.md` at the repository root, in the [Keep a Changelog](https://keepachangelog.com)
shape. Projects add nothing to their CI: the release preparation job (`prepare-release.yml`, the common path of every kind)
does the rest. Code: `scripts/ci/changelog.py`; tests: `tests/test_changelog.py`, `tests/test_prepare_release.py`.

```markdown
# Changelog

## [Unreleased]

### Added

- Opens clusters from a kubeconfig file

## [1.0.0] - 2026-12-01

### Fixed

- The list updates without a refresh
```

## What happens at release

`prepare-release.yml` stamps the version (`scripts/ci/set-version.sh`), then runs `changelog.py promote --version X.Y.Z`
in the same checkout, before any write token exists:

1. `## [Unreleased]` (also `## Unreleased`) becomes `## [X.Y.Z] - YYYY-MM-DD` (UTC date of the preparation); a new, empty
   `## [Unreleased]` is left above it. Link references at the end of the file are not touched.
2. The body of that section is the **release notes**. They are the body of the annotated tag message
   (`git tag -l --format='%(contents)' <tag>`), after the line `Release <tag>`. The promotion is part of the release commit
   that the tag selects, so the release job builds the tag with the promoted file.

The notes of a prepared release can be read again with `changelog.py notes --version X.Y.Z` (for consumers such as a store
"What's New" step).

## It never fails a release

The step is `continue-on-error`, always exits 0 and prints one `changelog: ... nothing to do` line (no text of the file) when:

- there is no `CHANGELOG.md` (or it is a symlink, not UTF-8 text, or over 1 MB),
- it has no `## [Unreleased]` section, or more than one (not a format it understands; `##` lines inside code fences do not count),
- the Unreleased section is empty (blank lines, `###` headings and comments only), which is also the case when the release was promoted already,
- a section for the version already exists.

Nothing is changed and no notes are written in those cases. The release goes on with the plain `Release <tag>` tag message.

## TestFlight "What to Test" (CW#1339, owner 31 Dec 2026)

After an upload to TestFlight (flutter and xcode, on GitHub and on a Mac) `scripts/ci/publish/testflight_notes.py` fills the
build's "What to Test" and reads it back. A project configures nothing. The text is, in this order:

1. `fastlane/metadata/<locale>/release_notes.txt` in `ios/`, `macos/` or the folder of the xcode project, one per language;
2. the section of the released version in `CHANGELOG.md`, in the app's primary language.

It waits up to 30 minutes for App Store Connect to list the build and never fails a release. Without a text, without the
App Store Connect key or when Apple refuses, the log has one line that starts with `WARNING: What to Test is not set`.
