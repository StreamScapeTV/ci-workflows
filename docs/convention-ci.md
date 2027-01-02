# Convention-based CI (design, 22 Dec 2026)

Status: accepted by the owner (22 Dec 2026). This design replaces the earlier Python runner (`ci_run.py`, `ci_kind.py`; removed).

**Goal:** a standard project (Flutter, Xcode, SwiftPM, Gradle, Node, Python, .NET) is linted, built, tested and released
**without a `.ci/` directory**, and no stage repeats work another stage did.

## Shape

- **One pipeline workflow for every kind:** `.github/workflows/ci-pipeline.yml` runs `lint`, `build`, `test` and `release`,
  one stage or several (see "One pipeline job"). `quality` and `screenshots` are the single operations outside it,
  each a workflow per kind, `.github/workflows/<kind>-quality.yml` and `<kind>-screenshots.yml`,
  dispatchable and reusable:

  | kind | lint | build | test | release | quality | screenshots |
  | --- | --- | --- | --- | --- | --- | --- |
  | flutter | ✓ | ✓ | ✓ | ✓ per target: Play, App Store Connect, package registry, Cloudflare | ✓ | ✓ |
  | xcode | ✓ | ✓ | ✓ | ✓ archive + TestFlight | ✓ | ✓ |
  | swiftpm | ✓ | ✓ | ✓ | – (no release stage) | ✓ | – |
  | gradle | ✓ | ✓ | ✓ | ✓ bundle + Play | ✓ | ✓ |
  | node, python, dotnet | ✓ | ✓ | ✓ | ✓ image + Helm chart (`actions/ci-release`) | ✓ | – |

  Inputs are the same as the existing entries: `request_id`, `repository`, `ref`, `is_tag`, `operation`, `options`.
  `run-name` carries the request id. The called job has the `stage <op> requested|passed|failed|skipped` steps that
  ci-broker reads.
- **Each stage is ONE short shell script**, `scripts/ci/<kind>/<stage>.sh`. A script holds the
  tool commands only, for example `flutter pub get` + `flutter test`. Options reach it as environment variables
  (`CI_PRODUCT_TARGET`, `CI_SCHEME`, `CI_DESTINATION`, `CI_TEST_SELECTORS`, `CI_VERSION`,
  `CI_BUILD_NUMBER`, `CI_OUT`). Exit 78 reports a stage skipped. Everything shared stays in YAML and the composite
  actions: source and private network (`ci-setup`), toolchains (`setup-flutter`, setup-java, setup-node, setup-python), the Loki log
  stream, and running the script with its log. `<kind>-quality` and `<kind>-screenshots` call the reusable `ci-kind-stage.yml`.
- **Test selectors:** `options.test_selectors` reaches `test.sh` as `CI_TEST_SELECTORS`, split at spaces; empty runs the
  whole suite. A selector is a test file or folder (flutter), a file or node id (pytest), an argument of the project's
  `npm test` script (node; its runner must accept it and fail on no match), part of a fully qualified test name (dotnet,
  VSTest), a `--tests` pattern (gradle), a `--filter` pattern (swiftpm) or an `-only-testing` id (xcode). On a
  GitHub-hosted runner the Flutter stage runs as many test files at once as there are cores, unless `dart_test.yaml`
  sets `concurrency`.
- **Override:** a project's tracked executable `.ci/<stage>.sh` replaces the standard script of that stage.
- **Scripts ref:** `scripts/ci` is checked out at `options.ci_scripts_ref` when it is given, else at the workflow's own commit.
- **Java of Gradle:** `options.java_version`, else 25, on a GitHub runner and on a machine of our own (`scripts/ci/java.sh`).
  A machine without it says so in the log and uses its own Java.

## Report lines (Agent State NS-37.6 to 37.8)

The failed tests, errors and warnings of a step come from the report of the tool that found them.
`scripts/ci/report_lines.py` is the one program that reads reports and writes the lines (logfmt: `level`, `test` or `rule`,
`file`, `line`, `msg`, and a last `level=info report=...` line with the numbers); its formats are in
`report_readers.py`. The lines go to the file `CI_REPORT_FILE`, else to the step's output. In `ci-pipeline.yml` (lint,
build, test) and the screenshots of `ci-kind-stage.yml` that file is shipped as a Loki stream of its own with
`step="report"`. A stage script takes the variable out of the environment of its tool, keeps the tool's exit code, and a
tool that writes only its report leaves no text of its own.

| kind | lint | build | test |
| --- | --- | --- | --- |
| flutter | `dart format`, `dart analyze --fatal-infos` | - | `flutter test` |
| node | ESLint | - | `node --test`, Jest, Vitest |
| python | ruff | - | pytest |
| xcode | SwiftLint | result bundle | result bundles |
| swiftpm | SwiftLint | - | Swift Testing only: XCTest writes its file only with `--parallel` |
| gradle | Android lint (with `app/`) | - | JUnit files |
| dotnet | `dotnet format` | C# compiler SARIF | TRX |

A node script has a report only when it is one command that begins with `eslint`, `jest`, `vitest` or `node --test`.
A project's own `.ci/<step>.sh` gets `CI_REPORT_FILE` and `CI_REPORT_TOOL` (the program):
`"$CI_REPORT_TOOL" junit build/results.xml`, or `"$CI_REPORT_TOOL" line error --rule r --file f --line 3 "message"`.

## Screenshots stage (Agent State NS-55)

`screenshots` draws every screen of an app and keeps the pictures in the bucket. It runs on demand, never on a push, as one
job per target: `<kind>-screenshots.yml` (flutter, xcode, gradle) with `options.product_target`, and the
routes asked for in `options.test_selectors` (none: every screen). `scripts/ci/screenshots.sh` does the work for all kinds.

**The job** (`scripts/ci/screenshots_job.py`, NS-55.11 to NS-55.13): with `CI_SCREENSHOT_JOB` (the Agent State job id;
on GitHub the request id), `AGENT_STATE_URL` and `AGENT_STATE_KEY` it reads once (`get_capture_inventory`), draws,
uploads and reports once (`report_capture`: the pictures that were uploaded, with their sha256 and size, and what a scan
found). The report, and that of files uploaded from a machine, also carries `stock`: the pictures in the bucket by device
and appearance, counted from the index of each device folder after the upload (NS-55.13); it is left out when an index
cannot be read. With a script that has `list`, the report also carries `screens`, counted from the same index files:
`{commit, at, supports, devices: {<device>: {total, light: {missing}, dark: {missing}}}}`, `total` the screens the app
lists for the device and `missing` those without a picture of their own after this job. It names the devices of this job
alone, so Agent State keeps the numbers of the others. A job of an issue (`screenshot_issue`) and one of a script without
`list` carry none. A refused read or report fails the job with its reason. Without them (an older client) it draws and uploads as
before, and the scope `missing` and `discover` are refused. The client hands the key to a script that names
`AGENT_STATE_KEY`, which each `<kind>/screenshots.sh` does.

**Time limit.** The stage (not on Windows) ends after 150 minutes with exit 124 and a report line that names the last
line of output; everything it started is stopped.

**What is drawn** (`scripts/ci/screenshots_scope.py`) follows `options.scope`, `devices`, `appearances` and
`discover`. A target draws its own devices alone (`ios`: `iphone`, `ipad`; `android`: `android-phone`,
`android-tablet`; `macos`, `windows`, `linux`, `web`: itself); pictures of another device or appearance are not uploaded.

| Scope | Runs of the project's script |
|---|---|
| `full` | one without routes (every screen); with a job then one with the steps that have actions, and those with a state whose picture the first run did not write |
| `routes` | one with the routes asked for (`options.test_selectors`) |
| `steps` (also of an issue or walk) | one with the steps in `SCREENSHOT_STEPS` |
| `missing` | only what has no picture in the index: runs with those routes or steps and those devices and appearances; none when nothing is missing ("nothing to draw"). With `list` the screens are those the app lists and the routes of Agent State that the app does not name; a step without actions whose screen is drawn takes that picture |

A step with a `target` other than the job's is left out of everything, and so is a route with no devices of its own whose
steps are all of other targets (a run of every screen still draws what the project's script draws).
The shared drawing leaves out, with one line `left out:`, a step whose `device` or `target` fits none of the run's devices.

A run of every screen moves pictures that are gone to `screenshots-previous/`; it keeps those of walkers (also of a
passed step) and of an appearance it did not draw.

**The drawing script** is `TARGET OUT_DIR [ROUTE...]`: the shared one for a Flutter project with
`tools/screenshots/app.dart` (below), else the project's tracked executable `tools/screenshots.sh`. It draws with made-up
data and writes `OUT_DIR/<device>/<route>.png`: the device is one of `iphone`, `ipad`, `android-phone`, `android-tablet`,
`macos`, `windows`, `linux`, `web`; the route's parts are folders (`settings/about.png`, `/` is `index.png`, a value is
`[name]`), a state follows `@` and a dark picture ends `@dark.png`. For every screen that fails it prints one line
`FAIL <device>/<route>.png: <why>` and exits non-zero, keeping the other pictures. Without the script the stage is skipped
(exit 78). `TARGET` is `options.product_target`, else `android` (flutter, gradle) or `ios` (xcode). It gets no key.

- `--supports`: the script prints, separated by spaces or lines, what it can do of `missing`, `routes`, `steps`,
  `devices`, `appearances`, `discover`, `list`, and exits 0 without drawing. A script whose text does not contain `--supports` is
  not asked and counts as `routes steps`. A job that needs a word the script does not print is refused before anything is
  drawn: `missing` (the script draws exactly the routes or steps, devices and appearances it is given), `devices` (the
  job's devices are fewer than the target's), `appearances` (anything but `light` alone), `discover`, `routes` and `steps`.
- `--list TARGET` (a script that names `list` in `--supports`): prints to stdout nothing but the app's own screens of the
  target as JSON, and draws nothing:
  `[{"route": "/plants", "state": null, "devices": ["iphone", "ipad"]}, {"route": "/plants/[id]", "state": "empty",
  "devices": ["ipad"]}]`. `route` is as in the pictures' paths with a leading slash (`/` for `index`), `state` what
  follows `@` (several joined by `@`), never `dark`. The job asks such a script once, without any key, before it draws; a
  list that fails or cannot be read fails the job.
- `SCREENSHOT_DEVICES`, `SCREENSHOT_APPEARANCES`: space-separated; unset when the job names none.
- `SCREENSHOT_STEPS`: a JSON file of `{step, route, actions, state, device, control, target}`; the script then does those
  steps instead of the tour and writes `<device>/<route>@<step>-<shot>.png` (a step without actions: `<device>/<route>.png`,
  its state as `@<state>`). `do` of an action is `tap`, `long_press`, `type`, `scroll`, `swipe`, `back`, `wait` or `shot`
  (NS-55.8). An action that finds nothing fails its step and is named in the `FAIL` line.
- `SCREENSHOT_DISCOVERY` (set for a scan, NS-55.12): the script writes this file, `{"devices": {"<device>": {"complete":
  true, "cut", "why", "routes": [{"route", "title", "controls": [{"control", "state", "kind"}], "unreached": [{"control", "why"}], "unnamed"}]}}}`.
  `unnamed` is a whole number of 0 or more: the controls of the route, over all its states, that have no accessibility
  id to list; 0 when left out. The report carries it only when the script gave it, and a route that several runs scan
  counts once, with the larger number.
  A control is its accessibility id (`A-Z a-z 0-9 _ . -`, at most 128), `kind` `ui` or `feature`, `why` one of `hidden`,
  `disabled`, `needs_permission`, `not_safe`, `not_reached`. The script taps only controls it marks as safe (navigation,
  tabs, open and close), never one that deletes, sends, pays or signs out, nor one it does not know; it lists such a
  control in `controls` and in `unreached` as `not_safe`. The side navigation is listed at `/` alone. `complete` is true
  when every screen of the device was scanned.
  `cut` is a whole number of 0 or more (0 when left out): the screens with a list longer than the script scrolls; what was
  read is kept, and `complete` stays. `why`, only when `complete` is false, is a text of at most 300 characters and may
  name routes; runs of one job are merged with the larger `cut` and the joined texts. A scan job with a device that is not
  complete, or that no run reported, still uploads and reports, and then fails with one line per device that names the
  device and the number of screens, never a route.

**The shared drawing of a Flutter project** (NS-55.2, `scripts/ci/flutter/screenshots/`). The project has only
`tools/screenshots/app.dart` in its root package, which does not import the engine:

```dart
/// Routes as Agent State writes them: /things/[id], a state after @.
/// The screens of this device; a run of every screen draws them all. An app
/// that asks what the device is declares it so, and needs no list of its own:
/// screens(String device, {Size? size, TargetPlatform? platform}), where size
/// is the window in logical pixels.
List<String> screens(String device);

/// Pumps a fresh app with made-up data and brings it to [screen], loaded.
Future<void> open(WidgetTester tester, String screen);

/// After the pictures. Throws if the screen was wrong or still loading. failed: discard the data.
Future<void> close(WidgetTester tester, {required bool failed});
```

**Fonts.** `flutter test` draws a box for what the fonts of a text do not have, and uses no loaded font by itself. A
screen with a family nobody loaded, or a character no font of its style has, fails and names them. For Chinese, Japanese
and Korean text the app names `Noto Sans CJK` in its `fontFamilyFallback`; the drawing fetches that font (pinned in
`quality-tools.tsv`, SIL OFL 1.1, cached) only for a project whose Dart code under `lib/` or `packages/` names it. A
device of the app itself passes over a family it does not have.

`draw.py` copies the engine to `.dart_tool/screenshots/`, writes one entry per device, runs `flutter test` on them and
removes the folder. No simulator or emulator, so every target runs on Linux: `android`, `ios`, `macos`, `windows`, `linux`
(not `web`). The engine needs only `flutter` and `flutter_test` (a `dev_dependencies` entry) and Dart 3.10.

- Before `open` the last app is off the screen, and size, safe areas, `debugDefaultTargetPlatformOverride` and
  `platformBrightness` are set (the app follows the system theme for dark); the test text scale and accessibility features
  are cleared. The cursor does not blink, the time zone is UTC and the locale `en_US.UTF-8`. `app.dart`
  sets its own mocks: `flutter_test_config.dart` under `test/` does not reach the entries. Real HTTP requests are answered
  with 400.
- `close(failed: false)` follows the pictures. After a failed `open`, action or `close`, `close(failed: true)` is called, so
  it must also work after a `close` that threw; then the screen gets one more try.
- **Every error of the app fails the screen that is open**, with the first error's text: a layout or paint error, and one
  thrown by work nobody waits for. There is no list of allowed errors. One that comes after its screen was left still
  fails that screen (`FAIL ... (after the screen was left)`), not the next.
- A picture is taken when nothing moves and no image is being decoded, within 20 seconds. A screen that moves for good (a
  progress indicator that is what the screen shows) says so in `open`, and is then taken after 4 seconds:
  `tester.platformDispatcher.accessibilityFeaturesTestValue = const FakeAccessibilityFeatures(disableAnimations: true);`
  An image that is still pending after 5 seconds without any change, while nothing on screen waits blank for it (bad
  data the app shows something else for), is given up with a printed line; one that leaves a blank spot fails the screen. The image cache is emptied after each screen.
- `open`, `close` and each action have their own time (an action 60 seconds beside its own waiting). One that runs out is
  named, and the screen is not tried again.
- `draw.py --list TARGET` runs the same entries with `flutter test`; each only asks `screens` and draws nothing.
- Light alone unless `SCREENSHOT_APPEARANCES` or a route (`@dark`) says otherwise.
- **A scan** (`discover`, NS-55.12; `engine/scan.dart`, `scan.py`). Each screen that was drawn is opened once more, in
  light when it is drawn in both, read from the semantics tree, scrolled (its largest vertical list, at most 100 times; a
  jump, no gesture) and left with `close(failed: true)`. The pictures are those of a run without a scan. Nothing is
  tapped. `app.dart` needs no change.
  - A control is a button, field, link, slider, switch, box or whatever takes a tap or a long press. Its id is its
    `Semantics.identifier` (its own, or that of a wrapper around it alone), else the test key (`Key('...')`) that a
    step's `tap` finds it by: a key of the widget or of a wrapper around that one control. Steps find either. Never its
    text or place; without one it is counted in `unnamed`.
  - `NavigationBar`, `NavigationRail`, `NavigationDrawer`, `BottomNavigationBar`, `CupertinoTabBar`, `Drawer` and ids
    `sidenav.*` are the side navigation, listed at `/` alone. Safe (no `not_safe`) are these, `TabBar`, the framework's
    back, close and drawer buttons and the `sidenav.` ids that open something. A side navigation of the app's own
    widgets is known by its `sidenav.` ids alone, else it is listed on every route.
  - `complete` needs a run of the whole app in which every screen was drawn and read; a list that goes on after the 100
    scrolls counts in `cut` and does not take it away. A screen that cannot be read is a `FAIL <device>/<route>.png: scan:
    why` line. `why` names the screens that failed or says that the run did not finish. A run of steps reads nothing.
- A shot's name is lower-case words with single `_`; `swipe` takes `direction` and optionally `on`.
- A route or step that one device does not have is a `left out:` line. One that no device of the run has fails when the
  job names it (`routes`, `steps`, an issue or walk); in `full` and `missing`, where the inventory names it, it is a
  `not drawn:` line and no failure, as its code may not be merged yet. The job says so with `SCREENSHOT_FROM_INVENTORY`.
  A run of every screen that draws none on one of its devices fails and names the device.
- A step of an unfinished issue (`unfinished` in the read, NS-55.11) that cannot be drawn in `full` or `missing` is a
  `not drawn:` line with its number and no failure, and a whole run does not move its older picture away. The stage does
  this for the shared drawing and for `tools/screenshots.sh` alike: a `FAIL` line must say the step
  (`FAIL [<device>/<file>.png: ]step N: why`) or name its picture (`FAIL <device>/<route>[@<state>][@N-<shot>].png: why`),
  and a script whose failures are all of such steps exits 1. Any other exit code stays a failure. The failure of a screen
  is spared only when every step of it is unfinished and one has no actions. A scan with such a screen is not complete.
- Fonts: the app's own, Roboto for the system families (`Segoe UI` too), and Roboto Mono of the Flutter SDK for
  `monospace`, `Menlo`, `Courier` and the other usual fixed-width names. A screen with a family without a font fails (text a
  `CustomPainter` draws itself is not looked at). **Known limit:** a letter its font lacks is drawn as a box; the SDK has no
  font for Chinese or Japanese.
- The checkout stays as it was: `pub get` runs only when `.dart_tool/package_config.json` is missing, was written by
  another Flutter SDK, or is older than a tracked pubspec, lock, `l10n.yaml` or `.arb` file (it rewrites generated
  localizations then).
- The pictures of an earlier run are removed where this one draws, before anything can fail.
- A job draws no step of a device it does not draw, unless the job lists the step by number; that one fails.

`FLUTTER` (default `flutter`), `SHOT_PARALLEL` (devices at once, default 2) and `SHOT_ACTION_SECONDS` (default 60) are
read from the environment. A branch of
this repository is tried on a project before its merge with `options.ci_scripts_ref`, or on a machine, from the project's
folder: `python3 <ci-workflows>/scripts/ci/flutter/screenshots/draw.py ios <out folder> [ROUTE...]`.

**Only the shared stage** draws: a project's `.ci/screenshots.sh` is not used, because the stage's step has the bucket's
key and the project's code never gets it (NS-55.5). The project's part is `tools/screenshots/app.dart` or
`tools/screenshots.sh` alone.

**Upload** (`scripts/ci/screenshots_upload.py`): `screenshots/<project>/<device>/<name of NS-55.3>`; the picture that was there
is first copied to the same path below `screenshots-previous/`; `index.json` of each device names for every picture the
commit and its time (`commit`, `committed_at`), when it was uploaded (`uploaded`, also `at`), `sha256`, `size`, `route`,
`state`, `step`, `action`, `device`, `appearance` and `source` (`ci` or `walk`; without it `ci`, unless the name ends in
`__walk.png`); an older entry has only `commit` and `at`. A picture that cannot be uploaded is
named on a `FAIL upload` line and fails the stage; the others are uploaded. No picture is downloaded. A run of every screen that drew all of them also moves the pictures of screens that are gone to
`screenshots-previous/`. The picture of a step without actions replaces the one of the same device, route, state and
appearance without a step number, which is moved there too. The project is that of the job (the one read), else `options.project`, else the repository's name. The bucket is the transport
one, which holds logs and releases too: the script writes, copies and deletes only below `screenshots/` and
`screenshots-previous/` and lists nothing. Its values `S3_ENDPOINT`, `S3_BUCKET`, `S3_GITHUB_TRANSPORT_ACCESS_KEY` and
`S3_GITHUB_TRANSPORT_SECRET_KEY` reach the script step of this stage alone (on a machine: the job's environment), never the
project's script, and are never printed. **Jobs at the same time** (NS-55.14, `screenshots_publish.py`): for each picture the later commit wins, without a lock.
`index.json` is written only if it is unchanged since it was read (`If-Match`), a picture only if it is unchanged since its
`HEAD` (`If-Match`, `If-None-Match: *`). A job first notes in `claims` of the index which commit is about to write or remove
a picture, and takes its notes out at the end. The note of a job that died holds back earlier commits only; the next job of
that commit or a later one takes it over. There is no conditional delete: a picture that a run of every screen removes in
the same moment another job writes it is reported and missing again, never named by the index.

**Pictures of walks** (NS-55.3, `screenshots_files.py`): a file with `takes_place: true` (a passed step; Agent State says
which) takes the name of CI and needs a route; any other gets `__walk`. When a passed picture is in place, the `__walk`
ones of its step, state, action and appearance move to `screenshots-previous/`, unless they are of a later commit.
`missing` counts a passed picture like one of CI. The report of such an upload has `source` only for files that sent
`takes_place`.

**Names of NS-55.3** (`screenshots_names.py`, examples in `tests/fixtures/screenshot_names.json`): the upload gives
each picture `<route folders>/<route>__<action>[__state-<state>][__step-<number>][__dark].png`, as Agent State does. The
name of an action (a shot) is lower-case words with single `_`; another one fails the upload. A picture stored under
its name of before stays readable through the index until the same picture is uploaded again, which moves it to
`screenshots-previous/`.

Before anything is drawn, `screenshots_upload.py --check` writes, reads, copies and
deletes one small object of its own, so a key that may not do this fails the stage at once.

A key that may not list is refused (403 `AccessDenied`) where an object is missing: such a refusal of an `index.json` means
"not there yet" when the writes to its folder succeed. A failed request is reported with its operation and S3 error code.

With `options.screenshot_issue` the pictures are those of that issue: they lie below
`screenshots/<project>/issues/<KEY>/<device>/` with their `index.json`, the copy before below `previous/` there, and never
replace those of the integration branch.

## The code behind each screen (Agent State `code-screens`, CW#1357)

Which code each screen uses is read from the code, never written by hand. One adapter per technology writes the same
list; `scripts/ci/screen_code.py OLD NEW` compares two of them. No job runs either yet.

The list, one JSON file:

```json
{"version": 1, "commit": "<sha>",
 "routes": {"<route>": ["<file>#<name>"]},
 "lines": {"<file>#<name>": [12, 40]},
 "functions": {"<route>": [{"control": "<name>", "class": "<class>", "function": "<name>", "file": "<file>"}]}}
```

`<file>` is the path in the repository, `<name>` a top-level class, function or variable, or `Class.member` for a static
member. `lines` covers every declaration of a file some screen uses, without doc comments.

`functions` is what each screen's controls and its opening call (NS-59.7); an adapter that cannot tell leaves it out, and
a reader that does not know it ignores it. A function is `file`, `class` (empty for a top-level one) and `function`, the
same on every screen that uses it. `control` is the name the scan knows (NS-55.12), `*` for a part made at run time,
empty without a name. An entry of the opening has `"open": true`. In place of a function an entry says
`"navigation": true` (the control only shows another screen) or `"unknown": "<file>:<line>"` (it cannot be followed;
empty for a scanned control that the code does not show). A control that only changes what the screen shows has no entry.

The comparison prints `{"routes": {"<route>": [why]}, "removed_routes": [], "unused": []}`. A changed line selects the
innermost declaration that holds it, in the list before for removed lines; a route whose set differs is selected too.
`unused` names changed files and declarations that no screen uses.

### Flutter

`python3 scripts/ci/flutter/screen_code/list.py OUT [--routes FILE] [--target ios] [--controls FILE]`, in the project's folder, reads the
resolved code of the project's own packages with Dart's `analyzer`. The routes are the screen list the screenshots draw
(`--routes`: such a list from a file). A route's page is the builder (a parameter `…builder` or `build`) of the declared `path` that ends it; the pages that
wrap it come with it. Framework and pub packages are left out.

A control is any function given to a parameter named `on…` (`onPressed`, `onTap`, a shared widget's `onPick`), or an
action (it answers `void` or a `Future`) given under any name to a widget or helper of the project. It is
followed through the methods of widgets and `State`s, local functions and helpers that take a `BuildContext`, up to the
first method or function outside them, also one of an extension on a class that is no widget. One that answers at once
with a value is not listed where the value is used (a formatter, a check); where it is thrown away (a statement, what a
`void` callback answers) it is. A dynamic value given to an `on…` parameter is `unknown`. A
class named `…Navigator`, `…Navigation` or `…Router` only navigates. Where a method is given a subclass or a static factory of an
abstract class of the project, the function names it (`start(InviteUsers)`), so work that goes through one method stays
apart. A method that takes a `BuildContext` is a helper, whoever owns it. The opening is `initState`, `didChangeDependencies`, `FutureBuilder.future` and
`StreamBuilder.stream`, with the widget's `final answer = load();` fields that they read.

What is loaded names the opening, not the loader: where a call of the opening is given a source (an object of a class of
the project that holds a function answering a `Future` or a `Stream`), as an argument or as the object whose function is
called (`source.load()`), the entry names that source instead of the call. A source is a top-level or static variable,
function or constructor; one made in place with its load function is named by what that calls. A widget that is given how to load instead (a function answering a `Future` or a `Stream`, that
its opening calls) is named by what that function calls. One held in a field or a parameter is followed to where it is given, through any number of
widgets and methods, and listed on the screens that give it; one that cannot be followed (a value from a map, a
closure's parameter) is `unknown` with its place. A control that calls the loader keeps the loader's name. `--controls` takes the file of a scan (`SCREENSHOT_DISCOVERY`).

Where the code cannot show the link, `tools/screenshots/sources.json` names it; a source is `<file>#<name>` or a file:

```json
{"data": ["lib/lists.dart#everyList"],
 "all": ["lib/main.dart#main"],
 "routes": {"/lists/pots": ["lib/pots.dart#pots"], "/tools/*": []}}
```

- `data`: a registry many screens are made from. It is not followed unless the route's entry names it, and a route that
  meets one needs an entry (it may be empty).
- `all`: code every screen uses.
- `routes`: route or pattern with `*`, and its sources.

A route without a source, a source the code does not have and an entry for a route the app does not have each print a
`FAIL` line; the exit status is 1 and the list is still written.

Not seen, so the project names it:

- a class chosen at run time behind an interface (a device's or a demo's implementation put in at the app's root, a
  module's card on the home page);
- the frame around a route whose path the app joins at run time (`"/m/*": ["<frame>"]`);
- the app's root and theme, when no page uses them itself (`all`).

Also not seen: what a value-answering method does besides (`bool save()`), and an implementation behind an interface is named by the interface.

Files that are not Dart are listed as `unused` by the comparison.

## Quality stage

`quality` reports findings; it never gates a merge or a release. It runs **nightly or on demand** (Agent State or
agent-client dispatches `<kind>-quality`), never on a push. No SonarQube or other server: the results are files, and
Agent State imports them and deduplicates findings by fingerprint. The same script runs on a developer or agent
machine: in the project folder, `<ci-workflows copy>/scripts/ci/<kind>/quality.sh`.

Every `scripts/ci/<kind>/quality.sh` sources `scripts/ci/quality-common.sh`, which runs over the tracked files
(`git ls-files`): **lizard** (function complexity and size), **PMD CPD** (copied code, the kind's languages) and
**osv-scanner** (known vulnerabilities of the dependencies). Nothing scans the source for secrets: Gitleaks was removed
(owner, 25 Dec 2026, CW#1321).
The kind adds its own analyzers, each with the project's own configuration file; an architecture tool runs only when
the project has its configuration:

| kind | analyzers added (analyzer name) | runs only with |
| --- | --- | --- |
| flutter | `dart analyze --format=machine` with `analysis_options.yaml` (`flutter-analyze`), custom_lint (`custom-lint`) | custom_lint: `custom_lint:` in `pubspec.yaml` |
| xcode, swiftpm | SwiftLint `--reporter sarif` (`swiftlint`), Periphery (`periphery`) | Periphery: `.periphery.yml` |
| gradle | detekt `--report sarif:` (`detekt`), with `detekt.yml` or `config/detekt/detekt.yml` when present | – |
| node | the project's ESLint (`eslint`), knip (`knip`), dependency-cruiser (`dependency-cruiser`) | dependency-cruiser: `.dependency-cruiser.{js,cjs,mjs,json}` |
| dotnet | – (the common analyzers; CPD over `cs` and `typescript`; no Roslyn SARIF, as it needs a restore and build) | – |
| python | ruff `--output-format sarif` (`ruff`), vulture (`vulture`), import-linter (`import-linter`) | import-linter: `.importlinter`, or `[tool.importlinter]` / `[importlinter]` in `pyproject.toml` / `setup.cfg` |

Every analyzer reads only the repository's **tracked files**, never agent worktrees under `.worktrees/` or another
git-ignored path, so a run in a project folder that holds agent worktrees reports the project alone.
`quality-common.sh` keeps the one list (`git ls-files`; `quality_run_tracked` passes it): vulture, SwiftLint
(`--force-exclude`), detekt and dependency-cruiser are given the tracked files of their languages, and `dart analyze` the
top-level folders that hold tracked Dart files (so the `analysis_options.yaml` excludes still apply). A tool that walks
the folder skips the git-ignored paths: ESLint by `--ignore-pattern` from the same helper, ruff, knip and osv-scanner
by themselves. A
finding a tool still reports in a project file that is not tracked (custom_lint takes no paths) is dropped when the
SARIF files are written.

**lizard and PMD CPD measure app code alone** (CW#1340): a long list of test cases is no defect, and a picture is no
source. Left out, in every kind, by `QUALITY_TEST_PATHS` of `quality-common.sh`: folders `test`, `tests`,
`integration_test`, `test_driver`, `test_kit`, `fixtures`, `testFixtures`, `__tests__`, `__mocks__`, `*Tests` and
`androidTest` (also `common`, `jvm`, `ios`, `unit`, `instrumented`), and files `test_*.py`, `conftest.py`,
`*_test.{dart,go,py}`, `*.test.*` and `*.spec.*` of JavaScript and TypeScript. lizard reads only source endings. The
compiler and lint checks and osv-scanner go on reading everything. A secret scanner, should one come back, uses the
same list for fixtures.

Node tools come from the project's own `node_modules/.bin` (after `npm ci`); Python tools are installed into `.venv`
as in the lint stage. Konsist (Gradle) runs as the project's tests, so it is not part of this stage.

### Output contract

* Every analyzer that ran writes **one SARIF 2.1.0 file** to `${CI_QUALITY_OUT:-.quality}/<analyzer>.sarif` in the
  project folder. `<analyzer>` is a short stable name: `lizard`, `cpd`, `osv`, `flutter-analyze`,
  `custom-lint`, `swiftlint`, `periphery`, `detekt`, `eslint`, `knip`, `dependency-cruiser`, `ruff`, `vulture`,
  `import-linter`. Tools without SARIF output (lizard, `dart analyze`, custom_lint, CPD XML, the Code Climate JSON of
  knip and Periphery, ESLint JSON, dependency-cruiser JSON, import-linter, vulture) are converted by
  `scripts/ci/quality_sarif.py`; CPD runs once per language and the parts are merged into `cpd.sarif`.
* Every result's paths are relative to the project folder, and every result carries
  `partialFingerprints["qualityFingerprint/v1"]`: a hash of the analyzer, rule, paths and message with numbers
  removed (a repeated equal finding gets an index). It survives a line move and a changed metric, so a nightly run
  does not create duplicates.
* `${CI_QUALITY_OUT:-.quality}/summary.json` (`schemaVersion` 1) lists every analyzer in `analyzers[]`:
  `name`, `ran` (`true|false`), `version` (the tool's own version line, `null` when unknown), `complete` (`true` when
  it covered the whole project without reporting files it could not analyze), `results`, `sarif` (file name, `null`
  when none), `exitCodes` and `note` (for example `lizard is not installed`). `ran`, `skipped` and `failed` list the
  names, and the stage log prints the same line (`quality: ran …; skipped …; failed …`).
* A file an analyzer could not read is never left out silently: the stage log prints
  `quality: <analyzer>: not analyzed: <file>: <why>` for each, the analyzer's `note` in `summary.json` names them,
  `complete` is `false`, and its run in `report.json` is incomplete (`outcome` `failed`), so Agent State does not take
  a finding that is missing there as solved. The findings in the other files are kept, and the stage does not fail.
* PMD CPD's Dart lexer (7.30.0) stops at valid code inside `${…}`, such as `${pair.$1}`, a `{…}` literal or a `'…$'`,
  and would leave the whole file out. So CPD reads a view of the Dart files (`scripts/ci/cpd_dart_view.py`, in a
  temporary folder; the repository is not touched): each string that interpolates is replaced by a string of its hash
  on the same lines. CPD compares a string as one token, so equal strings stay equal and no line number moves.
* A tool that is not installed is skipped with a line saying so; a missing tool never fails the stage.
* lizard and osv-scanner, when missing, are installed by `scripts/ci/quality-tools.sh` on Linux and macOS
  (amd64/arm64), on a developer machine and on a hosted runner (`actions/quality-tools` runs the same installer, with
  PMD): the versions and sha256 checksums are pinned in `scripts/ci/quality-tools.tsv`, the files go to
  `${XDG_CACHE_HOME:-$HOME/.cache}/ci-quality-tools/<tool>-<version>/` (lizard into a venv there) and are reused; no
  sudo, no system package manager. A download that fails or does not match its checksum skips the analyzer with a line
  saying why. PMD needs Java, so a developer machine brings its own PMD.
* The **lint** of `xcode` and `swiftpm` uses the same installer and table (`scripts/ci/swift-lint.sh`, Agent State
  NS-51.12): `swiftlint lint --strict` in one pinned SwiftLint, the same on Linux and macOS; a SwiftLint already on the
  machine is not used. On Linux it is the release's `swiftlint` (never `swiftlint-static`), with
  `LINUX_SOURCEKIT_LIB_PATH` set to the `usr/lib` of the machine's Swift toolchain; that binary needs `libxml2.so.2`,
  which Ubuntu 26.04 no longer has, so Ubuntu 24.04's `libxml2` and `libicu74` are installed with it (`dpkg-deb`). When it cannot be installed or
  started, lint fails.
* The stage **exits 0 when the tools ran, even when they found problems**. It exits non-zero only when a tool crashed
  (an exit code outside that analyzer's "ran" codes, or output that cannot be read). Findings are data, not a failure.
* `${CI_QUALITY_OUT:-.quality}/report.json` is what Agent State records: a list of `{analyzer, run}`, one per
  analyzer that ran, where `run` is exactly the `p_run` document of `report_quality_run` (`id`, `analyzer`, `scope`
  `repository`, `branch`, `head`, `job`, `outcome`, `complete`, `observed_at`, `finished_at`, `metrics` and at most
  5000 `findings`, worst first, each `rule`, `file`, `line`, `severity`, `message`). `scripts/ci/quality_runs.py` is
  the one converter from SARIF to it, and it redacts every message with agent-client's rules (the same patterns), so a run
  sent from GitHub is redacted as one sent from a machine; agent-client sends the file as written and only sets the
  job, branch, head and `complete` after the job's exit. The `id` is `sha256("quality:<job>:<analyzer>:repository")`
  as a UUID, so a resend is a repeat. `CI_QUALITY_JOB`, `CI_QUALITY_BRANCH`, `CI_QUALITY_HEAD` and
  `CI_QUALITY_STARTED_AT` set the job, branch, head and start (default: the folder's branch and head, the start of the
  script). Severity: a `security-severity` score first, else the SARIF level (error high, warning medium, note low,
  none info); ruff marks every rule `error`, so a ruff style rule is medium and only its error classes (E9, F63, F7,
  F82, PLE) stay high.
* On GitHub the quality stage sends report.json itself (`quality_runs.py send`, after the tools): the runner is on the
  private network through `ci-setup` (`setup-tailscale`, `tag:github-ci`), reads its Agent State job (the request id)
  for the project, branch and commit, and posts each run to `${AGENT_STATE_URL}/rpc/report_quality_run` with the
  repository secret `AGENT_STATE_KEY` (the variable `AGENT_STATE_URL` is the client's API URL, ending in `/rest/v1`).
  A refused or unreachable call fails the step; a request id that is no Agent State job reports nothing.
* `ci-kind-stage.yml` uploads `.quality/` (also `raw/`, the tools' own output) as the artifact
  `quality-<request_id>`, also when the stage failed. Add `.quality/` to a project's `.gitignore` for local runs, or set
  `CI_QUALITY_OUT` to a folder outside the project.


## Shared infrastructure steps (composite actions)

Each action does one thing; `ci-pipeline.yml` and `ci-kind-stage.yml` call them. Credentials are the existing org
secrets (`TS_OAUTH_CLIENT_ID`/`TS_OAUTH_SECRET`, `FORGEJO_REGISTRY_USERNAME` + `CIW_MAVEN_PACKAGE_READ_TOKEN` for reads,
`FORGEJO_REGISTRY_TOKEN` for OCI publishing) and are written only into the ephemeral auth home (`HOME` of the stage).

| action | what it does | kinds |
| --- | --- | --- |
| `ci-setup` | source token + exact checkout, Tailscale (`setup-tailscale` → `private-git`), Git netrc/credential helper | all |
| `loki-log-stream` | `start`: live stream of the stage log to Loki (labels project, `request_id`, stage); `stop` (`always()`): flush | all |
| `registry-maven` | `~/.gradle/gradle.properties` for the private Maven registry (Gradle/Android libraries) | gradle, flutter |
| `registry-swift` | SwiftPM registry config + netrc for git.faruqi.dev; private Git packages via `ci-setup` | xcode, swiftpm, flutter |
| `registry-oci` | `~/.docker/config.json` (docker/buildah/podman pull) | node, python, dotnet |
| `registry-helm` | Helm OCI registry config (`helm dependency build`, `helm pull oci://…`) | node, python, dotnet |
| `setup-flutter` / setup-java / setup-node / setup-python | toolchains | flutter / gradle, flutter / node / python |
| `ci-run-script` | runs the one stage script, output to the Loki-streamed log | `ci-kind-stage.yml` (the pipeline uses `ci_pipeline_stage.sh`) |
| `ci-release` | OCI image + Helm chart build/publish (write token) | node, python, dotnet release |

Which registries a stage reads: `options.registries` (for `ci-pipeline.yml` its input `registries` first), else the kind default in
the table (`maven,oci,helm,swift` comma separated, or `none`). No npm or pip private index exists yet (none is configured
in the current setup); add `registry-npm` / `registry-pip` the same way when one does.

## The project carries its configuration (owner, 22 Dec 2026)

A stage script is only the standard tool commands (`flutter pub get`, `flutter test`, `flutter build appbundle`, `xcodebuild ...`,
`./gradlew test`, `npm test`), at most about 10 lines. Everything project-specific lives in the project's own tool configuration:
`pubspec.yaml` and `analysis_options.yaml`, the shared Xcode scheme and `ExportOptions.plist`, the Gradle build files, the
`package.json` scripts, `pyproject.toml`, the `.csproj`. A project that needs more than the standard commands fixes its own
configuration; a `.ci/<stage>.sh` override is the exception for a genuinely different stage, never a place to grow a build system.

## No redundant work

- Each stage builds only what it needs. xcode-test runs `build-for-testing` and then `test-without-building`
  in the same job. flutter-test is `flutter test` (Dart VM, no app build). gradle-test runs the test tasks only. swiftpm
  and dotnet tests let the tool build what the tests need.
- **A release builds once** and publishes that build: see "A release builds once" below.
- **A node, python or dotnet release builds once, tests, then publishes that build (NS-51.8).** In a release that has the
  build step, the image and chart build of `actions/ci-release` is part of the build step in every project: first the
  project's own `.ci/build.sh` where it has one (without one `scripts/ci/<kind>/build.sh` is left out), then the image and
  chart from a clean copy of the checkout, so nothing the script changed or left is in them; the tests run on the checkout
  as the script left it. The Docker Hub read login comes after the script and is removed before the tests. A
  used version, a missing secret or a failed script builds no image and fails the build; a failed build or test pushes nothing. The build keeps the commit, the version, each image id and each chart sha256 in
  `release-plan.json`; the publish phase compares them and pushes nothing when one differs. A release without the build
  step (NS-51.9) builds the image and chart in the release step and then publishes them. Requests that are no release keep their commands.
  **What a project without its own build script has to do:** its tests run without the output of the stage build. A node project whose tests need
  `npm run build` declares it as `pretest` in `package.json`; a python project whose tests need `dist/`, or a dotnet test
  that needs a project no test project references, builds it itself (a tracked `.ci/test.sh`). A release has no report of
  the dotnet compiler (NS-37.6).
- A project's `.ci/release.sh` does not re-run lint or tests the pipeline already ran.
- **On a machine** (not a GitHub runner, `GITHUB_ACTIONS` not `true`) Apple releases use only the account Xcode is signed
  in to, never an `APP_STORE_CONNECT_*` key, even when the job is given one: the archive is signed with
  `-allowProvisioningUpdates` (`xcode/release.sh`, `flutter/archive-apple.sh`) and `publish/testflight.sh` uploads it
  (`-exportArchive`, `destination` `upload`). On GitHub the key is required, as before. The one use of the key on a machine is
  the text of "What to Test" after the upload (`publish/testflight_notes.py`).
- **TestFlight "What to Test"** is the text of the release in Agent State (`notes`, required when a release is requested),
  which reaches the job in `CI_OPTIONS_JSON`. After an upload (flutter and xcode, on GitHub and on a Mac)
  `publish/testflight_notes.py` writes it to the build in the app's primary language and reads it back. It waits up to 30
  minutes for App Store Connect to list the build and never fails a release: without notes, without the App Store Connect key
  or when Apple refuses, the log has one line that starts with `WARNING: What to Test is not set`.
- **An xcode project needs no `.ci/` script for the scheme or the destination** (`scripts/ci/xcode-common.sh`, sourced by
  `build.sh`, `test.sh` and `release.sh`): the scheme is `options.scheme`, else the only shared scheme of the
  `*.xcodeproj` (several: the step fails and names them). Tests run on `options.destination`, else macOS for the macOS
  target, else the first iPhone (Apple TV for tvos) of the newest installed simulator runtime.
- **An xcode project needs no `.ci/release.sh`:** the release runs in `xcode.folder` of ci.yaml, else where
  `ExportOptions.plist` is: the root, else the one folder that has it (`App/`); the scheme is `options.scheme`, else the
  only shared scheme there; `APPLE_TEAM_ID`, when given, is the `DEVELOPMENT_TEAM`.
- **Never publish twice.** The version is `options.version`. `scripts/ci/publish/check-unpublished.sh` runs before the
  build and, for xcode and gradle, again before the upload. It refuses the version when its GitHub release exists, or when a tag of that name
  exists other than the tag the release is built from. For the stores see "A repeated release" below. For OCI releases, the registry refuses an existing image or chart version.

## A release builds once (Agent State NS-51.8, owner 26 Dec 2026, CW#1326)

For flutter, xcode and gradle a release runs lint, build, test, release (lint may be left out). The **build step** makes the file that is published
(signed, archived and exported as its store needs it) and the **release step** publishes exactly that file; no debug or
simulator build beside it (xcode's tests still compile their own `build-for-testing`). A missing secret, a used version, a
wrong signature or a compile error of the release build fails before the tests.

- **Signal:** the build step is a release's when `CI_OPTIONS_JSON.stages` has `release` (a machine's job carries it; the
  workflow adds `inputs.stages`). `build.sh` then runs `release.sh build`; `release.sh` is the release step.
- **Record** (apps; images keep theirs in `release-plan.json`, see "No redundant work"): `scripts/ci/release_artifact.py`
  writes `CI_OUT/release-artifact.json` last: commit, kind, target, version, build
  number, path and SHA-256 (a folder: over its sorted tree; a Mac's archive: of its `Products`). The release step refuses
  and uploads nothing when a fact or the file differs, also after `release.before_upload`.
- **Without a record** (the build step is off, the project has its own `.ci/build.sh`) the release step builds in the same way,
  then publishes. **On the same machine** a repeat finds the record and uploads without a build; on GitHub the workspace is
  gone, so a new run builds again. `release-check` writes a record of its own that no release takes.
  There a record that does not fit (another version, a missing file) is an earlier job's and the step builds again; after a
  build step of the same job it is refused.
- **GitHub only:** an upload whose version check got no token fails; a signing identity that cannot be removed after the
  build step stops the tests and the publishing.
- **Already released** or replaced is asked of Google Play before the build (nothing is built, the job passes) and again at the upload;
  App Store Connect is asked at the upload.
- **Gradle:** the release builds `bundleRelease` and tests `testReleaseUnitTest`, or `testDebugUnitTest` where the project has no
  such task (Android Gradle Plugin 9 makes none by default). A gradle release on a machine uploads to Google Play too.
- **A project's own `.ci/release.sh`** (`.py` on a machine) keeps what it had: its build step is the debug build, and on
  GitHub the upload keystore is prepared after the tests and, for xcode and gradle, the workflow uploads `CI_OUT/dist`.
- **Credentials on GitHub:** the build step of a release holds them (xcode and gradle: without the store's upload
  credential), the tests hold none; the Apple signing identity is set up right before the build and removed right after it.

## What a job's log hides (Agent State NS-37.12)

The literal secret values of the job, in their escaped, URL-quoted and base64 forms, and nothing that only looks like a
secret. `scripts/ci/log_redact.py` holds the rules. On GitHub the log shipper copies each stage log and report file line by
line into `ci-work/sent/` with the values replaced, and Alloy reads only those copies. Its values are the `CI_SECRET_*`
variables of the step that starts the stream (every secret a step of the job gives to a stage or its setup; a new secret is
added there) and the register, the file `CI_LOG_SECRETS_FILE`: one JSON string per line. A script registers a value it makes
before its first use, with `printf '%s' "$value" | python3 …/log_redact.py register` or `log_redact.register(value)`;
without the variable nothing happens. A register that cannot be read fails the job and nothing more is sent.

## ci.yaml: another secret behind a standard name (Agent State NS-45.3, owner 25 Dec 2026, CW#1317)

A project may say which existing secret stands behind a standard secret name, in an optional `ci.yaml` in the root of its
repository ([example](ci.example.yaml), [schema](ci.schema.json)):

```yaml
secrets:
  STANDARD_NAME: EXISTING_SECRET_NAME
```

Names only, never values; any existing secret name, there is no naming rule. Without the file, or for a name it does not
list, nothing changes. It is read at the commit that is built, by one script, `scripts/ci/ci_yaml.py`, for every kind and
for a project's own `.ci` scripts too: GitHub looks the named secret up (one step gives out the names, each step that
takes a secret reads `secrets[<mapped or default name>]`), a machine's job sets the standard variable from the named
vault secret (agent-client runs the stage through `ci_yaml.py exec`).

- **Standard names:** `DIRECTUS_LICENSE_KEY` (test stage) and, of the release stage, `APP_STORE_CONNECT_KEY_ID`,
  `APP_STORE_CONNECT_ISSUER_ID`, `APP_STORE_CONNECT_API_KEY_P8_BASE64`, `APPLE_TEAM_ID`, the six
  `APPLE_{DISTRIBUTION,DEVELOPMENT,INSTALLER}_P12_{BASE64,PASSWORD}` (GitHub only: a Mac signs with its own keychain),
  `GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64`, `ANDROID_PLAY_UPLOAD_KEYSTORE_BASE64`/`_PASSWORD`,
  `ANDROID_PLAY_UPLOAD_KEY_ALIAS`/`_PASSWORD`, `REVENUECAT_IOS_KEY`, `REVENUECAT_ANDROID_KEY`,
  `ANDROID_GOOGLE_SERVICES_JSON_BASE64` (android; below), `SENTRY_AUTH_TOKEN` (optional; below), `REGISTRY_USERNAME`,
  `REGISTRY_WRITE_TOKEN` (the publishing account; on GitHub the setup still reads private dependencies with CI's own read
  account), `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID`, `DOCKERHUB_USERNAME`, `DOCKERHUB_READ_TOKEN`.
- **Keys built into a flutter app:** `REVENUECAT_ANDROID_KEY` (android) and `REVENUECAT_IOS_KEY` (ios, macos) are built
  in by the shared `flutter/release.sh` as `--dart-define=<NAME>=<value>`, only when `ci.yaml` maps the name; unmapped the
  build command is unchanged, so no app gets another app's key. windows, linux and web get none. A project with its own
  `.ci/release.sh` reads the variable from its environment, as before. On a machine whose agent-client does not apply
  `ci.yaml` yet, such a release stops instead of building the standard key in. `ci_yaml.py` (`BUILT_IN`) is the one list.
- **Which secrets can be named:** those for jobs. On a machine, what the vault handed the job. On GitHub, a secret of
  ci-workflows that does not only serve CI itself: names starting `SOURCE_APP_`, `TS_OAUTH_`, `S3_`, `AGENT_STATE_`,
  `GITHUB_`, `ACTIONS_`, `CF_ACCESS_`, `CLUSTER_INSPECTOR_` or `MIRROR_` are refused. A caller of `ci-pipeline.yml`
  through `workflow_call` needs `secrets: inherit` for a name the workflow does not declare; ci-broker's dispatch sees
  every secret.
- **Failures.** A file that cannot be read, a key given twice, an unknown standard name or a CI-only secret fails the job:
  every stage fails before its script, and the release before any release step. A named secret that is missing or empty
  fails the stage and target that need it, with `ci.yaml: STANDARD is mapped to SECRET, which is missing or empty`; the
  standard secret is never used in its place.
- The file is read by a small parser of its own (runners and machines need not have PyYAML): the shapes here, comments,
  blank lines and quoted names; anything else is refused.
- An `options.ci_scripts_ref` older than `ci_yaml.py` fails a job of a project that has a `ci.yaml`.

## An app's own checks in the shared release (Agent State NS-50.15, owner 25 Dec 2026, CW#1318)

A flutter project adds them in the same `ci.yaml`; every key is optional, and without one nothing changes. A section on a
project of another kind (an xcode project may have `release.sentry_project`, nothing else of `release:`), an unknown
key, a path outside the repository or a file that is not tracked fails at the start.

```yaml
release:
  before_build: PATH    # in the build step, before the release build
  before_upload: PATH   # in the release step, after the tests, before any upload
  cocoapods: 1.16.2     # optional exact override only for a documented compatibility exception
  apple_sdk: 27         # ios, macos: lowest major version of Xcode and of the platform SDK, checked before the build
test:
  also: PATH            # after a passed `flutter test`; not run when single tests are named
```

- A script runs from the repository root (executable, else with `bash`) with `CI_PRODUCT_TARGET`, `CI_VERSION`,
  `CI_BUILD_NUMBER`, and `CI_RELEASE_CHECK=1` in a release check (no tag exists then). `before_upload` also gets
  `CI_RELEASE_FILE` (aab, ipa, pkg, msix, deb, or the web folder), `CI_RELEASE_ARCHIVE` (the xcarchive, else empty) and
  `CI_RELEASE_EVIDENCE` (an empty folder). No script gets a store's upload credential, under its standard or its mapped
  name; the upload keystore stays, for a signer check. A script that fails (78 included) or changes a tracked file fails
  the release before anything is uploaded.
- Flutter iOS and macOS release and release-check use CocoaPods **1.17.0** when the selected target has a
  committed `Podfile`. Omit `release.cocoapods` unless the project documents a compatibility exception. The first `gem` on PATH
  that installs the exact version for this job supplies `pod` for both deployment and Flutter.
- Commit the target's unchanged `Podfile.lock`. Run `pod install` with the selected version locally and review the diff
  before switching versions. Even an older `COCOAPODS` footer can fail `pod install --deployment`. CI never retries
  with unlocked dependencies. Targets without a committed Podfile skip this step even with an override. Ordinary builds and
  tests do not run this extra installation.
- On a machine `before_upload` (ios, macos) gets an ipa or pkg exported from the archive; the archive is what is uploaded.
- **The upload key before the build:** Google refuses a bundle signed with another upload key only at the upload. It cannot be
  asked before: the Play API gives the hashes of a bundle and the certificate Google signs the app with, not the one of the
  upload key (CW#1355). The key is the one `ci.yaml` names, the same on GitHub and on a machine.
- **google-services.json:** with `CI_ANDROID_PLAY_GOOGLE_SERVICES_PATH` (GitHub), or on a machine the secret `ci.yaml`
  maps to `ANDROID_GOOGLE_SERVICES_JSON_BASE64`, the shared release puts it at `android/app/google-services.json` (mode
  600) for the build alone and removes it however the build ends (not on a `SIGKILL`). A checkout that has the file is
  refused.
- **A repeated release** is no second upload. Google Play: the version code in a completed release of the requested track
  passes, "already released", before the build; the same code on another track, in a draft or only among the uploaded
  bundles is refused with the place. App Store Connect, after the build: on GitHub the same version and build passes; on a
  machine only Apple's "Redundant Binary Upload" answer that names this version and build passes.
- **An older build that is ready last** does not replace a newer one on Google Play (CW#1356): with a higher version
  code in a completed or staged release of the requested track, the job passes, "replaced by CODE", and
  nothing is uploaded. A draft does not count: no tester has it. TestFlight keeps all builds.
- **A first release:** releases stay completed releases. When Google refuses because the app was never published, the job
  fails with Google's message; do the first rollout once in Play Console. No draft is made.
- **A review that is running** is never cancelled by an upload. Google Play refuses the release while it runs and the job
  fails saying so; release the version again when the review has ended.

## release-check: a release without publishing (Agent State NS-50.16)

The release of one flutter target (`android`, `ios`, `macos`) up to the upload: `scripts/ci/flutter/release-check.sh`,
the build and release steps of `release.sh` without the tests, with the version and build of `pubspec.yaml`. No tag, no version input, no store
credential, no upload script; it ends with `checked, nothing uploaded`. A project with its own `.ci/release.sh` is
refused.

- **GitHub:** `ci-pipeline.yml` with `operation` `release-check`, `kind` `flutter`, `stages` `["release"]` and
  `options.product_target` (`options.release_check: true` says the same). `android` only: the signed Apple build needs the
  App Store Connect key for its provisioning profile there, so `ios` and `macos` are refused.
- **A machine:** `bash scripts/ci/flutter/release-check.sh` with `CI_PRODUCT_TARGET` and `CI_OUT`; with a `ci.yaml`,
  through `ci_yaml.py exec --kind flutter --stage release-check --target T`. Xcode's account signs; the export only writes
  the file. `options.release_check: true` in `CI_OPTIONS_JSON` makes `release.sh` a check here as on GitHub.

## Walk lab

`scripts/ci/<kind>/walk-lab.sh` (flutter, xcode, gradle; NS-54.25) opens the debug app of the checkout for a walk. A project
configures nothing for it. The client sets `WALK_LAB_TARGET` (`ios`, `android`; one or both), `WALK_LAB_DEVICE` (one per
target, same order), `WALK_LAB_FILE`, `WALK_LAB_NAME` and `WALK_LAB_PORT`.

- Each target is built with the kind's `build.sh`, but not when nothing changed since the last build in this folder: a change
  is any committed or uncommitted file except root `*.md`, `docs/`, `.ci/`, `tool/`, `tools/` and tests. The stamps, the
  logs and the Xcode output lie in `.scratch/walk-lab/`.
- The Debug app of an Xcode project for the iOS simulator is signed ad hoc, so that it can write to the Keychain; every
  other build stays unsigned.
- The app is removed from the device, installed and opened. `WALK_LAB_FILE` gets one line per target with app, target and
  device. A failure leaves no facts file.
- `walk_lab.server` in `ci.yaml` names a script of the project that starts a throwaway backend. It runs beside the build
  with the same variables, and `WALK_LAB_FILE` names a file of its own whose lines follow the app's facts. What it leaves
  running are containers: a background process ends with the job. If it or the build fails, the other one is ended.
- A project with `test_server` (below) needs no `walk_lab.server`: its server is started beside the build, and each of
  its named ports is forwarded to an emulator (`adb reverse`).
- With `walk_lab.server`, where the server listens on this machine and the target is an emulator, the server script forwards its ports itself:
  `adb -s "$WALK_LAB_DEVICE" wait-for-device`, then `adb -s "$WALK_LAB_DEVICE" reverse`.

## Test server (Agent State NS-25.9)

A project of any kind describes its throwaway backend once, in `test_server` of `ci.yaml`. The client's job `test-server`
and the walk lab start it with the same module, `scripts/ci/test_server.py`.

| Key | Value |
|---|---|
| `compose` or `start` | Exactly one: a tracked compose file, or a tracked script for what compose cannot do. |
| `profiles` | Compose profiles (a list). |
| `ports` | A name for each port the app or a tool calls (a list), the app's first. |
| `ready` | A path of the first port. The server is up when it answers. Without it the health checks of compose count. |
| `seed` | A tracked script that fills the data. Run again, it brings the data back to the start. |
| `sign_in` | The test sign-in as text. Invented values only. |
| `notes` | A tracked text file with what else a walker must know. |
| `needs` | `kvm` |
| `variants` | A list, one line each: `NAME: profile PROFILE, KEY=VALUE, not filled`. |

- A variant that names profiles has those in place of `profiles`. `KEY=VALUE` is set for compose and the scripts. `not
  filled` skips `seed`. Commas with a space separate the parts.
- The compose file and the scripts get `TEST_SERVER_PORT_<NAME>` (`-` becomes `_`), `TEST_SERVER_URL` (the first port on
  localhost) and `COMPOSE_PROJECT_NAME`.
- The compose file publishes `"127.0.0.1:${TEST_SERVER_PORT_API:-}:8080"`. A fixed host port or a `container_name` is
  refused. `ci_yaml.py check` and `start` read the file with `docker compose config`, or as text where that is not to be
  had.
- A start script puts its containers in the compose project `COMPOSE_PROJECT_NAME` (compose does; else the label
  `com.docker.compose.project`), so a failed start can remove them.
- A sign-in that only a script knows (a key it made): it writes the lines to `TEST_SERVER_SIGN_IN_FILE`.

The caller gives `COMPOSE_PROJECT_NAME`, `TEST_SERVER_FIRST_PORT` (the ports are numbered from it), `TEST_SERVER_FACTS` (a
file) and, for a variant, `TEST_SERVER_VARIANT`, and runs in the project's checkout:

- `test_server.py describe`: the section as JSON, `{}` without one.
- `test_server.py start`: `docker compose up -d --build --wait` or the start script, then `ready`, then `seed`, then the
  facts. A step that fails (`start`, `ready`, `seed`) is named with its last lines and the log of the unhealthy container,
  and the compose project is removed with its volumes. Run again, it starts what is missing and fills again.
- `test_server.py reset`: runs `seed` again and starts nothing.

The facts (at most 4000 characters) name each port, the sign-in, how to bring the data back, the variants, then `notes`.
`ready` waits at most 600 seconds (`TEST_SERVER_READY_SECONDS`).

## Debug symbols in Sentry (CW#1349)

```yaml
release:
  sentry_project: PROJECT   # xcode, and flutter android, ios, macos
```

With it, `publish/sentry-symbols.sh` runs after a successful upload to the store and sends to that project of the Sentry
organization `streamscapetv` (`https://de.sentry.io`) the dSYMs of the archive (xcode, ios, macos) or the unstripped
native libraries of the build (android). No source code is sent. `sentry-cli` is the pinned one of
`quality-tools.tsv`, fetched into `CI_OUT/tools`. The standard secret `SENTRY_AUTH_TOKEN` (an organization token that may
only upload debug symbols; a secret of ci-workflows, in a machine's job the vault's) goes to the release step only,
never to a release check or a hook. A missing token or a failed upload is a `WARNING:` line that names the project and
version, never a failed release. Without the setting nothing about Sentry runs.

## Xcode projects in ci.yaml (Agent State NS-50.17, owner 25 Dec 2026, CW#1319)

The kinds `xcode` and `swiftpm` add what they need to the shared steps in the same `ci.yaml`. Every section and key is
optional; without one the step runs the same commands as before. `xcode:` is for the kind `xcode`; `build:` and `lint:`
are for both. A section on a project of another kind, an unknown key, or a script, folder or package that is not there
fails the step at its start with the name.

```yaml
xcode:
  folder: App                     # where the project or workspace lies
  build:                          # one build per line, in this order
    - Debug, generic/platform=iOS Simulator
    - Debug, generic/platform=macOS
    - Release, generic/platform=iOS
  packages:                       # local Swift packages whose tests are the test stage; a path, or a pattern with *
    - Packages/KubeCore
    - Packages/Modules/*
  package_plugins: trusted        # pinned packages may run their build plugins (-skipPackagePluginValidation)
  build_minutes: 60               # limit for one xcodebuild call
  test_seconds: 300               # limit for one test, at most twice that
build:
  before: tools/check_app.sh      # tracked script, before the first build of the build stage
lint:
  swift_format: App Packages      # `swift format lint --strict --recursive` over these folders
  also: tools/module_rules.sh     # tracked script, after the linter
```

- **Folder.** `xcode.folder`; else the root when it has a `*.xcodeproj`, `*.xcworkspace` or `Package.swift`; else the
  only folder with a tracked `*.xcodeproj` (several: the step fails and names them), else the root. `build.sh` and
  `test.sh` use this rule; `release.sh` uses `xcode.folder`, else the folder of `ExportOptions.plist`.
- **Builds.** Without `build` the one build of the request's target. With it, every request builds all lines, whatever its
  target: one job builds the iOS and the macOS app, and the tests still run once. A request with a `build_configuration`
  takes the lines of that configuration (none left: the step fails). One derived data folder and compilation cache; each build has its own result bundle and
  report; the first failed build ends the stage.
- **Package tests.** With `packages` the test stage builds one generated workspace (under `CI_OUT`, not in the checkout)
  once and runs all test targets on `platform=macOS`, one after another: no simulator is started. A `*` matches within one
  path part. Targets and platforms are what `swift package dump-package` reads: each package declares macOS and a test
  target, and one that cannot be read fails by name. The workspace pins the versions of the `Package.resolved` files
  tracked below the packages; two that pin one dependency differently fail. Test selectors are package paths; the run
  must execute a test, with selectors each named package. A Debug build of the build stage compiles these tests too.
- **Plugins.** `package_plugins: trusted` needs a tracked `Package.resolved`, and with `packages` every remote dependency
  of a tested package pinned in one below the packages.
- **Limits.** A call that reaches `build_minutes` is stopped with everything it started, exit 124; the log and the report
  name the last test that started and the last output line. Without the keys there is no limit.
- **Scripts.** `build.before` and `lint.also` run from the repository root (executable, else with `bash`) with
  `CI_REPORT_TOOL` and `CI_REPORT_FILE`; a failure fails the stage. `build.before` runs in the build stage only, `lint.also`
  runs also when the linter found something.
- **Lint.** `swift_format` uses the `swift format` of the runner's Swift toolchain, in place of SwiftLint unless the
  repository root has a `.swiftlint.yml` (then both run). Its findings are report lines of the tool `swift-format`.

## Flutter targets (Agent State NS-50, owner 22 Dec 2026)

A Flutter project with the Agent State setting `ci_targets` gets one job per target for `build` and
`release`: its own dispatch (no matrix; `ci-pipeline.yml`) with `options.product_target` (the script reads
`CI_PRODUCT_TARGET`) and `options.runner_label`, on a machine of the target's OS or on that runner. lint, test and quality
stay one job. Every step of `ci-pipeline.yml` and `ci-kind-stage.yml` is `shell: bash`, so GitHub's Windows runner runs
them in Git Bash (a `python3` shim is added there for the shared steps).

| target | OS / default runner | build (`build.sh`), no release | release: what the build step makes → what the release step publishes | publishing secrets and settings |
| --- | --- | --- | --- | --- |
| android | linux / `ubuntu-latest` | `flutter build apk --debug` | `flutter build appbundle` (signed aab) → `publish/play.sh` (Google Play, track `options.play_track`, else internal) | `GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64`; package `options.package_name`, else `applicationId`; upload keystore: on GitHub `ANDROID_PLAY_UPLOAD_KEYSTORE_BASE64`/`_PASSWORD`, `ANDROID_PLAY_UPLOAD_KEY_ALIAS`/`_PASSWORD` as android.yml (or the secrets `ci.yaml` maps them to; the same script as on a machine writes it for the build and the upload hook and the build reads `CI_ANDROID_PLAY_UPLOAD_KEYSTORE_PATH`, `…_PASSWORD`, `…_KEY_ALIAS`, `…_KEY_PASSWORD`); a machine signs with the vault's key, else its own (below) |
| ios | macos / `macos-latest` | `flutter build ios --simulator --debug` | `flutter build ios --config-only`, `xcodebuild archive` + `-exportArchive` with manual signing (`apple_manual_signing.py`, [apple-signing-keychain.md](apple-signing-keychain.md); export options from `ios/ExportOptions.plist`) → `publish/testflight.sh` | `APP_STORE_CONNECT_KEY_ID`, `APP_STORE_CONNECT_ISSUER_ID`, `APP_STORE_CONNECT_API_KEY_P8_BASE64`, `APPLE_TEAM_ID`; on GitHub the Apple Distribution identity (`APPLE_DISTRIBUTION_P12_BASE64`/`_PASSWORD`) and the existing development identity (`APPLE_DEVELOPMENT_P12_BASE64`/`_PASSWORD`); the bundle id registered in the Apple account |
| macos | macos / `macos-latest` | `flutter build macos --debug` | `flutter build macos --config-only`, then as ios with `macos/ExportOptions.plist` (a pkg) → `publish/testflight.sh` (`altool --type macos`) | as ios, and an installer identity in the signing keychain |
| windows | windows / `windows-latest` | `flutter build windows --debug` | `flutter build windows`, `dart run msix:create` (the project's `msix_config`) → `publish/registry.sh generic` | `REGISTRY_USERNAME`, `REGISTRY_WRITE_TOKEN` (on GitHub: `FORGEJO_REGISTRY_USERNAME`, `FORGEJO_REGISTRY_TOKEN`); `package_registry` |
| linux | linux / `ubuntu-latest` | `flutter build linux --debug` | `flutter build linux`, `flutter/package-deb.sh` (amd64 only) → `publish/registry.sh debian` | as windows |
| web | linux / `ubuntu-latest` | `flutter build web` | `flutter build web` (kept as `CI_OUT/dist/web`, put at `build/web` for the deployment) → `publish/cloudflare.sh`: `wrangler pages deploy` (Pages project) or `wrangler deploy` with `build/web` as static assets (Workers project) | `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID`; `cloudflare_project`, `cloudflare_domain` (never a repository integration) |

- **The upload key on a machine** (NS-45.2): `publish/android-upload-key.sh`, sourced by `release.sh` for the appbundle
  build and the upload hook, takes all four from their standard variables, which a machine's job holds from the vault: the
  vault's `ANDROID_PLAY_UPLOAD_*`, or the secrets `ci.yaml` maps them to (above). It writes the keystore with mode 600 into a
  new temporary folder, sets the `CI_ANDROID_PLAY_UPLOAD_*` variables for that build and removes the folder when the build
  ends, also when it fails or the job is stopped (not on a `SIGKILL`). With no mapping and none of the four, the machine's
  own key signs; with only some, or with a mapping and any missing, the release fails and names the missing variables. When
  `CI_ANDROID_PLAY_UPLOAD_KEYSTORE_PATH` is already set, nothing changes. Only the shared flutter release does this, and the
  project's Gradle build must read the `CI_ANDROID_PLAY_UPLOAD_*` variables.
- **Names:** the package is the repository name in lower case with `_` as `-`; files are `<package>_<version>_x64.msix` and
  `<package>_<version>_amd64.deb`. With a build number (`options.build_number`) the version there is `<version>.<build>` for
  MSIX and `<version>-<build>` for Debian, so every build of a version has its own package.
- **The registry** is the owner's Forgejo package registry, addressed by `package_registry` (`options.package_registry`,
  else the repository variable `PACKAGE_REGISTRY`): the owner's package root `https://<host>/api/packages/<owner>`. MSIX:
  `PUT <root>/generic/<package>/<version>/<file>`; Debian: `PUT <root>/debian/pool/<distribution>/<component>/upload`
  (`options.debian_distribution`, else `stable`; `options.debian_component`, else `main`). Credentials go through a netrc
  file, never a command line.
- **Cloudflare:** `cloudflare_project` / `cloudflare_domain` come from the options (or `CLOUDFLARE_PROJECT` /
  `CLOUDFLARE_DOMAIN`); without both the web release fails with that message. A Pages deployment carries the commit
  message `release <version>`, a Workers version the tag `<version>`; afterwards `https://<cloudflare_domain>/` must answer.
- **Never twice, per target:** a version the destination already has is refused, never overwritten: the registry and
  Cloudflare before the build (`--check`); Play and App Store Connect pass an exact repeat (above). `check-unpublished.sh` gets
  `PRODUCT_TARGET` for a flutter release: a GitHub release of the version no longer refuses a target (other targets of the
  version publish from the same tag), only a tag of the version other than the one the release is built from does.
- **Secrets per target:** on GitHub the release job gets only its own target's names (the repository secrets above, passed
  as the other release secrets are); on a machine agent-client gives the vault names of `job_secrets` (`release:<target>`).

## GitHub Actions cache budget (owner, 22 Dec 2026)

Every project's CI runs in ci-workflows, so all projects share **one 10 GB cache pool**. Once it is full GitHub evicts
the least recently used entries and the stable caches go cold. The rules that keep it under the limit and warm:

- **Bounded keys.** A key names the project (repository), the cache kind, the platform and a content fingerprint
  (lockfile, toolchain, SwiftPM package declarations) or, for build outputs, the target-branch commit. It never names a
  workflow run. Each family keeps **one entry per project, kind, platform and target branch** (`ci-gradle` and the other
  `ci-*` family names are cache-key prefixes, not workflow names; an older entry with a slot suffix is swept per slot).
- **Restore falls back.** Every restore that is not the saving run also lists the family prefix as `restore-keys`, so a
  dependency change on a branch starts from the project's newest entry and downloads only the difference. The saving
  run of a content-hash cache (Apple binary artifacts, .NET packages) restores the exact key only, so its new entry
  never accumulates earlier versions.
- **Save only when it changed, only on the target branch.** A cache is saved only when its exact key was not restored
  (`cache-hit` is not `true`, or `actions/ci-cache`'s lookup finds no entry), only by the project's cache target branch
  (develop, or main without develop), never by a pull request, feature branch or tag, and only after a successful run.
- **Superseded entries are deleted.** Workflow `ci-cache-budget.yml` (daily at 03:41 UTC and on
  dispatch, with a `dry_run` option) sweeps the whole pool: per family, cache ref and group it keeps the
  newest entry (`scripts/ci/ci_cache_prune.py sweep`). Tool caches, the Flutter SDK and keys that match no family are never deleted. It logs each family's size
  against the budget below and warns when a family or the pool passes it.
- **Retired projects:** their entries are deleted by hand (`gh api -X DELETE repos/StreamScapeTV/ci-workflows/actions/caches/<id>`);
  the caches of the retired projects were deleted on 22 Dec 2026.

| Family | Key (prefix + varying part) | Kept | Budget |
| --- | --- | --- | --- |
| `apple-binary-artifacts` | `apple-binary-artifacts-v1-<sha256(repo)[:16]>-<machine>-` + SwiftPM fingerprint | 1 per project and machine | 2 GB |
| `apple-compilation` | `apple-compilation-v1-<OS>-<arch>-<repo>-<target>-` + commit | 1 per project and target | 0.25 GB |
| `gradle-deps` | `repository-gradle-v3-<OS>-<arch>-<repo>-<target>-deps-` + fingerprint | 1 per project and target | 0.25 GB |
| `gradle-outputs` | `repository-gradle-v3-<OS>-<arch>-<repo>-<target>-outputs-` + fingerprint and commit | 1 per project and target | 0.25 GB |
| `android-sdk` | `repository-android-sdk-v1-<OS>-<arch>-<repo>-<target>-` + fingerprint | 1 per project and target | 0.25 GB |
| `ci-gradle` | `ci-gradle-v3-<OS>-<arch>-<repo hash>-` + Gradle version, fingerprint, day | 1 per project | 0.5 GB |
| `ci-swiftpm` | `ci-swiftpm-v1-<OS>-<arch>-<repo hash>-` + fingerprint, day | 1 per project | 0.5 GB |
| `ci-dotnet` | `ci-dotnet-{image,nuget,pnpm}-v1-...` + content hash | 1 per project and kind | 0.5 GB |
| `flutter-sdk` | `flutter-sdk-v1-<OS>-<arch>-<version>` (never deleted) | 1 per version and platform in use | 2 GB |
| `flutter-pub` | `ci-flutter-pub-v1-<OS>-<arch>-<repo hash>-` + pubspec.lock fingerprint | 1 per project and platform | 0.55 GB |
| `xcode-compilation` | `ci-xcode-compilation-v1-<OS>-<arch>-<repo hash>-` + Xcode build, SwiftPM fingerprint, day | 1 per project | 0.5 GB |
| `tools` | `loki-alloy-...`, `action-setup-tailscale/...`, `setup-*-...` (never deleted) | 1 per version and platform | 0.45 GB |
| **Pool** | | | **8 GB of 10 GB** |

The budgets are compressed sizes as GitHub reports them, and the numbers in `BUDGETS` of `scripts/ci/ci_cache_prune.py`.
The `apple-compilation`, `gradle-*` and `android-sdk` families belonged to the retired `repository.yml` route;
their budget went to the convention caches below (23 Dec 2026), and a leftover entry is swept like any other.

### Convention caches: Flutter SDK, pub cache, Xcode compilation cache (ci-workflows #1297)

`ci-pipeline.yml` and `ci-kind-stage.yml` use `actions/ci-cache` (keys in `scripts/ci/ci_cache.py`) for three more
caches, with the same save rule: only a run of the project's cache target branch (develop, or main without develop),
dispatched on ci-workflows' default branch, saves, and only when the exact key is new. Feature branches, pull requests
and tags (every release) restore only.

- **Flutter SDK** (`actions/setup-flutter`): the version `.flutter-version` pins, else the `flutter` field of `.fvmrc`.
  One entry per version, OS and architecture, shared by every Flutter project on that version (a channel such as
  `stable` moves and is not cached). The saving run saves it right after `flutter --version`, before any project
  script ran in it, so the entry holds the clean checkout of the tag and the Dart SDK (Linux, 3.41.4: 0.9 GB on disk,
  0.31 GB compressed). The engine artifacts of a target (`flutter precache`) are still downloaded by the stage.
- **Pub cache** (`PUB_CACHE=$RUNNER_TEMP/pub-cache`): keyed by the project and its tracked `pubspec.lock` files, saved
  after a passing stage. Other runs fall back to the project's newest entry, then to any Flutter project's entry, so a
  new project or a lockfile change downloads only the difference; the saving run restores the exact key only.
  finance-hub: 0.41 GB on disk, 0.10 GB compressed.
- **Xcode compilation cache** (xcode kind, stages build and test):
  `CI_COMPILATION_CACHE_DIR`, which `scripts/ci/xcode/*.sh` pass to xcodebuild as `COMPILATION_CACHE_ENABLE_CACHING=YES`
  and `COMPILATION_CACHE_CAS_PATH`. Keyed by the project, the Xcode build version, the SwiftPM fingerprint and the day;
  saved after a passing stage. The saving run falls back to the same month only, so the content-addressed store starts
  fresh every month instead of growing; other runs fall back to the project's newest entry. `swift build` (swiftpm kind)
  has no compilation cache setting and is not cached.

Each step logs `== <kind>-cache: exact_hit=... matched_key=... ==` and its restore and save seconds in the Actions log.
Expected steady state on 22 Dec 2026 (kubepilot and directus-front Apple binary artifacts, about 1 GB each, plus the
tool caches): about 2.4 GB.

## One pipeline job: `ci-pipeline.yml` (Agent State NS-51, owner 23 Dec 2026, ASS#837)

A request of `lint`, `build`, `test` or `release` for a project with `ci_kind` runs the generic workflow
`.github/workflows/ci-pipeline.yml` (dispatchable and reusable, one for every kind, no per-kind workflow). The stages of a
request are one job on one runner, or one per target; a request for one step alone is a pipeline with that one stage.

- **Inputs:** `request_id`, `repository`, `ref`, `is_tag`, `kind`, `stages` (JSON array of the stages the job carries, in order, for
  example `["lint","build","test"]`), `options` (the same JSON as the single-operation workflows: `runner_label`, `ci_scripts_ref`,
  `product_target`, and for a release `version` and `build_number`), and optional `registries` and `operation` (accepted for
  ci-broker's contract; the stages decide what runs). Any stage may be left out.
  `ci_pipeline_plan.py` refuses a stage the kind does not have, a wrong order and a release without `options.version`.
- **Stages:** `lint`, `build`, `test`, `release`. The UI is checked by walkthrough, not by a CI stage;
  `quality` and `screenshots` stay their own single-stage jobs.
- **Order:** lint runs first, before the build and any release step. A failed lint stops nothing: build, test and release
  run. test starts after the build has passed; release after build and test have passed. A failed build leaves test and
  release `skipped`. A failed stage fails the job at its end, the last step naming the failed stages. Exit 78 of a script is a
  skipped stage and counts as passed for the later ones. When a step before lint failed, lint is `failed` and no script runs.
- **Steps ci-broker reads:** `stage <op> requested` first (one per carried stage), then exactly one of `stage <op> passed`,
  `stage <op> failed` or `stage <op> skipped`, a stage that never started being `skipped`.
- **One workspace:** one checkout (`source`) and one output directory. Each stage is the project's own tracked executable
  `.ci/<stage>.sh`, else `scripts/ci/<kind>/<stage>.sh`, with its own log file and Loki stream (`ci_pipeline_stage.sh`).
- **Release credentials** (store, registry write, Cloudflare, signing, Docker Hub) are named only in steps whose name starts with
  `Release`, in the build step of an app's release and in the image build of an image release; lint and test never see them
  (the log shippers hold them, to replace them). A flutter release gets only its target's (`CLOUDFLARE_API_TOKEN` and
  `CLOUDFLARE_ACCOUNT_ID` for web only). xcode, gradle and flutter build the file once and publish it in the same job (no
  artifact hand-over, "A release builds once"); node, python and dotnet build the image and chart from a clean copy of the
  checkout in the build step and publish them in the release step (see "No redundant work"; a build made in the release step
  runs after `git clean`). The version is refused if already published, before anything is built and, except for flutter
  (its destination refuses), again before the upload or push, with a token made then (a token lasts one hour).
- **`DIRECTUS_LICENSE_KEY` (owner, 24 Dec 2026):** the `test` stage of every kind and repository gets this repository secret
  as the environment variable of the same name, redacted from its log; without the secret it is empty.
- **Python version:** a python job on a GitHub-hosted runner sets up the source's `.python-version` when it has one, so
  `python3` and the job's `.venv` are that version; without the file they are the runner image's.
- **Caches:** a lint-only Xcode job neither restores nor saves the compilation cache.
- **No repeated work (NS-51.8):** `scripts/ci/node-install.sh` runs `npm ci` once per job (the stages of a job share
  `node_modules`; a stamp of the lockfile, `package.json` and the Node version says it is current); `scripts/ci/python-venv.sh` keeps
  one `.venv` for them. Both serialize with `scripts/ci/ci-lock.sh`, so two jobs that run at once in one folder never race. Run
  alone, each script still installs what it needs. Other kinds already share their output (swiftpm `.build`, dotnet `-c Release`,
  gradle one Gradle home); xcode's `build-for-testing` over the build's derived data is not changed here.

Dispatch (ci-broker): workflow file `ci-pipeline.yml`, inputs `request_id`, `repository`, `ref` (the job's commit), `is_tag`,
`kind`, `stages`, `options`. The run name is `CI <kind>-pipeline <request_id>`.

## Opt-in and what stays

Projects opt in through the Agent State setting `ci_kind`. The per-ecosystem entry workflows (`ci-gradle`, `ci-xcode`,
`ci-node`, `ci-python`, `ci-dotnet`) and the repository route behind them (`central-ci-dispatch`, `repository-plan`,
`repository`, `android`, `apple`, `apple-swiftpm`, `maven`, `library-package-release`) are retired (owner, 23 Dec 2026,
ASS#837): every lint, build, test or release is `ci-pipeline.yml`, the others `<kind>-quality.yml`, `<kind>-screenshots.yml` or
`prepare-release.yml`, and a project with no `ci_kind` has no GitHub run.

## Other repositories

- **Agent State:** the workflow name is `ci-pipeline` for lint, build, test and release, else `ci_kind + '-' + operation`
  (`quality`, `screenshots`). `remote_run` sends `options.runner_label`, `ci_scripts_ref` and, for a release, `version` and
  `build_number`; a pipeline also `options.kind` and `options.stages`.
- **ci-broker:** accepts `ci-pipeline`, `<kind>-quality`, `<kind>-screenshots` and `prepare-release`.
- **Agent State (flutter targets):** a release job's options should carry `package_registry` (global) and the project's
  `cloudflare_project` / `cloudflare_domain`; until they do, windows and linux use the variable `PACKAGE_REGISTRY` on
  GitHub, and web fails with the script's message.
- **agent-client:** when a project has no `.ci/<stage>.sh`, it runs `scripts/ci/<kind>/<stage>.sh` from its
  ci-workflows cache at `ci_scripts_ref`, with the same environment variables.
