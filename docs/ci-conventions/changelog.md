# Convention: CHANGELOG.md and TestFlight "What to Test"

Every project that releases through Central keeps a `CHANGELOG.md` at the repository root. Central reads it, promotes it
when a release is prepared and writes the TestFlight "What to Test" notes from it, so no project has its own parser.
Code: `scripts/ci/changelog_notes.py` (parse, check, promote, store text) and `scripts/ci/testflight_whats_to_test.py`
(App Store Connect, called by the TestFlight lane in `apple.yml`).

## Format (Keep a Changelog, reduced)

```markdown
# Changelog

## Unreleased

### Added

- Opens clusters from a kubeconfig file

### Fixed

- Fixed: the list did not update without a refresh

## 1.0.0 (80)

### Added

- ...
```

- One section per release: `## <version> (<build>)` or `## <version>` (any build of that version), and one `## Unreleased` on top.
  `## [1.0.0] - 2026-12-20` is accepted too. Text above the first section and `<!-- comments -->` are ignored.
- A section holds only the groups `### Added`, `### Changed`, `### Fixed` and `- ` bullets under them; an indented line continues the bullet above.
- Notes go out as plain text (group name, then `• ` lines), at most **4000 characters** (the App Store Connect limit); a longer
  text is cut at a whole line and the log says so.

## Who writes entries, and what they say

- **The implementer of each issue writes the entry in the same PR**, before pushing for review, under `## Unreleased`, when a
  user would notice the change. Otherwise the PR says `no changelog entry: <reason>`. A reviewer treats a user-visible change
  without an entry, and an entry that breaks these rules, as not ready.
- Entries are for people, not issue titles or internal tracking: what changed in the product that they would notice (a new
  capability, fixed behaviour, a fixed crash or data problem, performance). A real product bug found internally may be listed
  ("Fixed: list did not update without refresh"). Positive wording: what the app has or does now.
- Never list: documentation or notes fixes, store-copy or website changes, review-notes changes, test, CI or build-tooling
  changes, refactors, issue or PR numbers, screenshots, release process. No prices, no code names.
- `changelog_notes.py` **fails** (exit 1, naming the section, group and entry number, never quoting the text) an entry that has an issue
  or PR number (`#123`), a type prefix (`docs:`, `ci:`, `test:`, `chore:` ...), a price or currency amount, or the words documentation,
  readme, changelog, store copy/listing, website, review notes, test(s)/testing, CI, lint, refactor, screenshot, release process,
  build script, tooling. Reword the entry in terms of what users notice.
- `python3 <ci-workflows>/scripts/ci/changelog_notes.py check` validates the whole file locally.

## What Central does

1. **Prepare release** (`prepare_release.py version`, after the project's `.ci/set-version.sh`): when a `CHANGELOG.md` exists,
   `## Unreleased` is promoted: its entries move under `## <version> (<build>)` (`## <version>` when the release has no build),
   a new empty `## Unreleased` is left on top, and the change is part of the release commit that the tag selects. No entries, or
   an entry that breaks the rules, stops the release before any commit or tag ("a release with nothing a user would notice does
   not ship"). Running it again is a no-op. Manual command: `changelog_notes.py promote --version V --build B`.
2. **TestFlight lane** (`apple.yml`): the step *Validate TestFlight What to Test notes* runs before the build and fails the run
   when the section of this release is missing, empty or breaks the rules. The step *Set TestFlight What to Test* runs after the
   upload: it reads bundle id, version, build and platform from every `*.xcarchive` the product's release script left in
   `CI_APPLE_TESTFLIGHT_TEMP_DIR`, waits until App Store Connect has processed the build (up to 45 minutes), then sets
   `whatsNew` of the `en-US` beta build localization (iOS and macOS alike) with the lane's own API key and reads it back. The Beta App
   Description and feedback email are never touched. If this step fails the build number is still advanced and the run ends red.
   A manual (untagged) TestFlight build has no release version and takes the `## Unreleased` notes.
3. **Store What's New**: `changelog_notes.py whats-new --version V` prints the text of every section of that version (limit 4000).

Opt-out: a project that has no changelog yet sets `options.testflight_notes` to `"skip"` in its request options; the default
(`"required"`) fails a release without notes.

Verification: `tests/test_changelog_notes.py`, `tests/test_testflight_whats_to_test.py` (App Store Connect faked at the HTTP boundary),
`tests/test_prepare_release.py`. The real API call is proven only by a real TestFlight release.
