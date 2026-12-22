#!/usr/bin/env python3
"""The one CI entry of a standard project, the same on GitHub and on agent-client (docs/convention-ci.md section 3).

    ci_run.py <op> --source DIR --out OUT [--kind K] [--options JSON] [--skip a,b]
    ci_run.py std <op>            (inside a .ci/<op>.sh override, as `ci std <op>`: the standard step only)

* ``<op>`` is ``lint`` or one rung of the ladder build < test < ui-test < release. The ladder below ``<op>`` runs in
  ONE process and shares ``OUT`` (DerivedData / .xctestrun, the SwiftPM scratch path, the Python venv, the Flutter
  build): each artifact is built once and test, ui-test and release reuse it. Stages named in ``--skip`` (they
  already passed for this commit) are not run again.
* The kind is ``--kind`` (Agent State ``ci_kind``) or ``ci_kind.py`` detection.
* A tracked executable ``.ci/<op>.sh`` replaces that one stage (transition and genuine overrides). It can call the
  standard step with ``ci std <op>``.
* A stage the kind does not cover is ``skipped`` with the reason in its log; a skipped stage never fails the
  request. A stage after a failed one is not run and is reported ``failed`` ("not run: <stage> failed").
* Output: one scrubbed log per stage (``--log-dir``, default ``OUT/logs``), ``OUT/result.json``, and, under GitHub
  Actions, ``<stage>=passed|failed|skipped`` and ``request_ok`` in ``$GITHUB_OUTPUT``. Exit 0 when the request
  passed, 1 when it failed, 2 on a usage error.
* Release builds the store/registry artifact once into ``OUT/dist`` (with ``OUT/dist/release.json``) and then
  publishes that same file (``ci_publish.py``). ``--no-publish`` stops after the package (GitHub's build job);
  ``--publish-only`` publishes an ``OUT/dist`` built earlier (GitHub's publish job). Never rebuilt.

No GitHub knowledge here: secrets come in as environment variables from either executor (``CI_SECRET_*`` values are
redacted from every log and never reach a product process; ``CI_RELEASE_SECRET_<NAME>`` reaches only the release
stage, as ``<NAME>``).
"""
from __future__ import annotations

import argparse
import glob
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ci_kind  # noqa: E402
import ci_run_stage  # noqa: E402
import ci_stage  # noqa: E402
import ci_validate_inputs  # noqa: E402

LADDER = ("build", "test", "ui-test", "release")
OPERATIONS = ("lint", *LADDER)
CONTRACT = HERE.parent.parent / "contracts" / "repository-ci-v1.json"
OVERRIDES = {"ui-test": (".ci/ui-test.sh", ".ci/test-ui.sh")}


class StageError(Exception):
    """A stage cannot run as asked (a missing option, an unsupported project): the stage fails with this message."""


def stages_of(operation: str) -> list:
    if operation == "lint":
        return ["lint"]
    return list(LADDER[: LADDER.index(operation) + 1])


# ---------------------------------------------------------------------------------------------------------------------
# Context and command running


class Context:
    def __init__(self, source: Path, out: Path, kind: str, options: dict, log=None, env_for=None):
        self.source, self.out, self.kind, self.options = source, out, kind, options
        self.host = "macos" if sys.platform == "darwin" else "linux"
        self.names = _tracked_names(source)
        self.root = {n.split("/", 1)[0] for n in self.names}
        self.log = log  # bytes sink with .add(); None = stdout (ci std)
        self.env_for = env_for or (lambda stage: dict(os.environ))
        self.stage = ""
        self.done: set = set()  # stages that passed in this process
        self.prepared = False

    def say(self, text: str) -> None:
        self.emit(f"== {text} ==\n".encode())

    def emit(self, data: bytes) -> None:
        if self.log is None:
            sys.stdout.buffer.write(data)
            sys.stdout.flush()
        else:
            self.log.add(data)

    def run(self, argv: list, env_extra: dict | None = None) -> int:
        env = self.env_for(self.stage)
        env["CI_RUN_DONE"] = ",".join(sorted(self.done))  # `ci std` in an override reuses what already ran
        env.update(env_extra or {})
        self.say("$ " + " ".join(str(a) for a in argv))
        try:
            process = subprocess.Popen([str(a) for a in argv], cwd=self.source, env=env, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, bufsize=0)
        except OSError as error:
            self.say(f"cannot start {argv[0]}: {error.strerror}")
            return 127
        for line in iter(process.stdout.readline, b""):
            self.emit(line)
        return process.wait()

    def capture(self, argv: list) -> str:
        """A small query command (no product code); output not logged."""
        try:
            return subprocess.run([str(a) for a in argv], cwd=self.source, capture_output=True, text=True,
                                  env=self.env_for(self.stage)).stdout
        except OSError:
            return ""

    def has(self, path: str) -> bool:
        return path in self.names or any(n.startswith(path.rstrip("/") + "/") for n in self.names)

    def option(self, name: str, default=None):
        value = self.options.get(name)
        return default if value in (None, "", []) else value

    @property
    def configuration(self) -> str:
        return "release" if self.options.get("build_configuration") == "release" else "debug"


def _tracked_names(source: Path) -> list:
    raw = subprocess.run(["git", "-C", str(source), "ls-files", "-z"], capture_output=True, check=True).stdout
    return [item.decode() for item in raw.split(b"\0") if item]


def _tracked_executable(source: Path, relative: str) -> bool:
    found = subprocess.run(["git", "-C", str(source), "ls-files", "-s", "--", relative],
                           capture_output=True, text=True, check=True).stdout.split()
    if not found:
        return False
    path = source / relative
    if found[0] != "100755" or path.is_symlink() or not path.is_file():
        raise StageError(f"{relative} must be a tracked regular executable file (mode 100755)")
    return True


def override_of(source: Path, stage: str):
    for relative in OVERRIDES.get(stage, (f".ci/{stage}.sh",)):
        if _tracked_executable(source, relative):
            return relative
    return None


def skip(reason: str) -> dict:
    return {"skip": reason}


def steps(*items, prepare=True, **extra) -> dict:
    """A stage plan: commands (argv lists) or callables (ctx) -> exit code, run in order; prepare: needs the kind's
    one-time preparation (dependencies) first."""
    return {"steps": list(items), "prepare": prepare, **extra}


def run_plan(ctx: Context, plan: dict, prepare_plan) -> int:
    if plan.get("prepare") and not ctx.prepared and prepare_plan:
        for step in prepare_plan:
            code = step(ctx) if callable(step) else ctx.run(step)
            if code != 0:
                return code
        ctx.prepared = True
    for step in plan["steps"]:
        code = step(ctx) if callable(step) else ctx.run(step)
        if code != 0:
            return code
    return 0


# ---------------------------------------------------------------------------------------------------------------------
# Release metadata (shared by the kinds)


def release_version(ctx: Context) -> str:
    """options.version (ci-broker sends it for a release), else root VERSION, else the pubspec.yaml version."""
    version = ctx.option("version")
    if version:
        return str(version)
    if "VERSION" in ctx.names:
        return (ctx.source / "VERSION").read_text(encoding="utf-8").strip()
    if "pubspec.yaml" in ctx.names:
        for line in (ctx.source / "pubspec.yaml").read_text(encoding="utf-8").splitlines():
            if line.startswith("version:"):
                return line.split(":", 1)[1].strip().split("+", 1)[0]
    raise StageError("release needs a version: options.version, a root VERSION file or the pubspec.yaml version")


def build_number(ctx: Context) -> str:
    return str(ctx.option("build_number") or ctx.option("build_identity") or "")


def dist(ctx: Context) -> Path:
    path = ctx.out / "dist"
    path.mkdir(parents=True, exist_ok=True)
    return path


def collect(ctx: Context, patterns: list, target: str, version: str):
    """A release step: copy the built files into OUT/dist and write OUT/dist/release.json."""
    def step(ctx: Context) -> int:
        found = sorted({f for pattern in patterns for f in glob.glob(str(ctx.source / pattern), recursive=True)})
        if not found:
            ctx.say("release: no file matches " + ", ".join(patterns))
            return 1
        names = []
        for path in found:
            shutil.copy2(path, dist(ctx) / Path(path).name)
            names.append(Path(path).name)
        write_release_json(ctx, target, names, version)
        return 0
    return step


def write_release_json(ctx: Context, target: str, files: list, version: str) -> None:
    document = {"schemaVersion": 1, "kind": ctx.kind, "target": target, "files": files, "version": version,
                "build_number": build_number(ctx), "product_target": ctx.option("product_target", "")}
    (dist(ctx) / "release.json").write_text(json.dumps(document, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    ctx.say(f"release: {target} {version} {' '.join(files)}")


def release_target(ctx: Context, default: str) -> str:
    """Agent State release_workflow.options.release_kind (testflight, play, package, oci), else the kind's default."""
    value = ctx.option("release_kind")
    return value if value in ("testflight", "play", "package", "oci") else default


def export_options(ctx: Context, tracked: tuple) -> Path:
    """The tracked ExportOptions.plist, else an App Store Connect export with automatic (machine) signing."""
    for relative in tracked:
        if relative in ctx.names:
            return ctx.source / relative
    document = {"method": "app-store-connect", "destination": "export", "signingStyle": "automatic",
                "uploadSymbols": True}
    if ctx.option("team_id"):
        document["teamID"] = ctx.option("team_id")
    path = ctx.out / "ExportOptions.plist"
    ctx.out.mkdir(parents=True, exist_ok=True)
    path.write_bytes(plistlib.dumps(document))
    return path


def oci_release(ctx: Context) -> dict:
    """Node, Python, .NET: the image + Helm chart of ci_release.py (built here, pushed by ci_publish.py)."""
    if not ({"Dockerfile", "Containerfile"} & ctx.root) and ".ci/release.json" not in ctx.names:
        raise StageError("no release convention: add a root Dockerfile and charts/<name>/Chart.yaml, or .ci/release.json")

    def build(ctx: Context) -> int:
        version = release_version(ctx)
        work = dist(ctx) / "oci"
        code = ctx.run([sys.executable, HERE / "ci_release.py", "build", "--source", ctx.source, "--work-dir", work,
                        "--log-path", ctx.out / "logs" / "oci-release.log", *release_authority(ctx)])
        if code == 0:
            write_release_json(ctx, "oci", ["oci/release-plan.json"], version)
        return code
    return steps(build, prepare=False)


def release_authority(ctx: Context) -> list:
    ref = os.environ.get("CI_REF") or ctx.capture(["git", "describe", "--tags", "--exact-match"]).strip() \
        or ctx.capture(["git", "rev-parse", "--abbrev-ref", "HEAD"]).strip()
    is_tag = os.environ.get("CI_IS_TAG") or ("true" if ctx.capture(["git", "tag", "--points-at", "HEAD"]).strip() else "false")
    version = ["--version", str(ctx.option("version"))] if ctx.option("version") else []
    return ["--ref", ref, "--is-tag", is_tag, *version]


# ---------------------------------------------------------------------------------------------------------------------
# Kinds: each returns the plan of one stage, and the one-time preparation


def flutter_platform(ctx: Context) -> str:
    platform = ctx.option("product_target")
    if platform:
        if platform not in ("android", "ios", "macos"):
            raise StageError("Flutter: options.product_target must be android, ios or macos")
        return platform
    for candidate in (("ios", "android") if ctx.host == "macos" else ("android",)):
        if ctx.has(candidate + "/"):
            return candidate
    raise StageError("Flutter: pass options.product_target (android, ios or macos)")


FLUTTER_APP = {"android": "build/app/outputs/flutter-apk/app-debug.apk",
               "ios": "build/ios/iphonesimulator/Runner.app",
               "macos": "build/macos/Build/Products/Debug/*.app"}


def flutter_app(ctx: Context, platform: str) -> Path:
    return ctx.out / "flutter" / platform / Path(FLUTTER_APP[platform]).name.replace("*", "app")


def flutter_build(ctx: Context, platform: str):
    def step(ctx: Context) -> int:
        argv = {"android": ["flutter", "build", "apk", "--debug"],
                "ios": ["flutter", "build", "ios", "--simulator", "--debug"],
                "macos": ["flutter", "build", "macos", "--debug"]}[platform]
        code = ctx.run(argv)
        if code != 0:
            return code
        built = glob.glob(str(ctx.source / FLUTTER_APP[platform]))
        if not built:
            ctx.say(f"flutter build: {FLUTTER_APP[platform]} was not produced")
            return 1
        target = flutter_app(ctx, platform)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            shutil.rmtree(target) if target.is_dir() else target.unlink()
        (shutil.copytree if Path(built[0]).is_dir() else shutil.copy2)(built[0], target)
        return 0
    return step


def flutter(ctx: Context, stage: str) -> dict:
    if stage == "lint":
        return steps(["dart", "format", "--output=none", "--set-exit-if-changed", "."], ["flutter", "analyze"])
    if stage == "build":
        return steps(flutter_build(ctx, flutter_platform(ctx)))
    if stage == "test":
        if not ctx.has("test/"):
            return skip("no test convention: add a test/ directory")
        return steps(["flutter", "test"])  # the Dart VM: needs no platform build
    if stage == "ui-test":
        tests = sorted(n for n in ctx.names if n.startswith("integration_test/") and n.endswith("_test.dart"))
        if not tests:
            return skip("no ui-test convention: add integration_test/*_test.dart")
        if "test_driver/integration_test.dart" not in ctx.names:
            return skip("no ui-test convention: add test_driver/integration_test.dart (flutter drive)")
        platform = flutter_platform(ctx)
        before = [] if flutter_app(ctx, platform).exists() else [flutter_build(ctx, platform)]
        drive = [["flutter", "drive", "--driver=test_driver/integration_test.dart", f"--target={test}",
                  f"--use-application-binary={flutter_app(ctx, platform)}"] for test in tests]
        return steps(*before, *drive)
    platform = flutter_platform(ctx)
    version, number = release_version(ctx), build_number(ctx)
    naming = ["--build-name", version] + (["--build-number", number] if number else [])
    if platform == "android":
        return steps(["flutter", "build", "appbundle", "--release", *naming],
                     collect(ctx, ["build/app/outputs/bundle/release/*.aab"], release_target(ctx, "play"), version))
    if platform == "ios":
        plist = export_options(ctx, ("ios/ExportOptions.plist", "ExportOptions.plist"))
        return steps(["flutter", "build", "ipa", "--release", "--export-options-plist", plist, *naming],
                     collect(ctx, ["build/ios/ipa/*.ipa"], release_target(ctx, "testflight"), version))
    raise StageError("Flutter release: product_target android or ios")


def flutter_prepare(ctx: Context) -> list:
    return [["flutter", "pub", "get"]]


def xcode_container(ctx: Context) -> tuple:
    workspaces = sorted(n for n in ctx.root if n.endswith(".xcworkspace"))
    projects = sorted(n for n in ctx.root if n.endswith(".xcodeproj"))
    if len(workspaces) == 1:
        return "-workspace", workspaces[0]
    if not workspaces and len(projects) == 1:
        return "-project", projects[0]
    raise StageError("Xcode convention: exactly one .xcworkspace or .xcodeproj at the repository root")


def xcode_scheme(ctx: Context, container: str) -> str:
    if ctx.option("scheme"):
        return ctx.option("scheme")
    schemes = sorted({Path(n).stem for n in ctx.names if n.endswith(".xcscheme") and "/xcshareddata/xcschemes/" in n
                      and n.startswith(container.split(".")[0])})
    if len(schemes) == 1:
        return schemes[0]
    raise StageError("Xcode convention: pass options.scheme (the shared scheme to build)")


SIMULATOR = {"ios": "iOS", "tvos": "tvOS"}


def xcode_platform(ctx: Context) -> str:
    platform = ctx.option("product_target", "ios")
    if platform not in ("ios", "tvos", "macos"):
        raise StageError("Xcode convention: options.product_target must be ios, tvos or macos")
    return platform


def test_destination(ctx: Context, platform: str) -> str:
    """options.destination, else the first available simulator of the platform (test-without-building needs one)."""
    if ctx.option("destination"):
        return ctx.option("destination")
    if platform == "macos":
        return "platform=macOS"
    try:
        devices = json.loads(ctx.capture(["xcrun", "simctl", "list", "devices", "available", "-j"]) or "{}")
    except ValueError:
        devices = {}
    for runtime, items in sorted((devices.get("devices") or {}).items(), reverse=True):
        if f".{SIMULATOR[platform]}-" in runtime and items:
            return f"platform={SIMULATOR[platform]} Simulator,id={items[0]['udid']}"
    raise StageError(f"no available {SIMULATOR[platform]} simulator: pass options.destination")


def xcode_build_for_testing(ctx: Context):
    flag, container = xcode_container(ctx)
    platform = xcode_platform(ctx)
    destination = "platform=macOS" if platform == "macos" else f"generic/platform={SIMULATOR[platform]} Simulator"
    return ["xcodebuild", "build-for-testing", flag, container, "-scheme", xcode_scheme(ctx, container),
            "-configuration", ctx.configuration.capitalize(), "-destination", destination,
            "-derivedDataPath", ctx.out / "dd", "CODE_SIGNING_ALLOWED=NO", "CODE_SIGNING_REQUIRED=NO"]


def xctestrun(ctx: Context, ui: bool):
    def step(ctx: Context) -> int:
        plan = ctx.option("ui_test_plan") if ui else ctx.option("test_plan")
        found = sorted(glob.glob(str(ctx.out / "dd" / "Build" / "Products" / "*.xctestrun")))
        if plan:
            found = [f for f in found if f"_{plan}_" in Path(f).name]
        elif not ui and ctx.option("ui_test_plan"):
            found = [f for f in found if f"_{ctx.option('ui_test_plan')}_" not in Path(f).name]
        if not found:
            ctx.say("no .xctestrun in OUT/dd for this test plan: the build-for-testing did not produce it")
            return 1
        selectors = [a for s in ctx.option("test_selectors", []) for a in ("-only-testing", s)]
        return ctx.run(["xcodebuild", "test-without-building", "-xctestrun", found[0],
                        "-destination", test_destination(ctx, xcode_platform(ctx)),
                        "-resultBundlePath", ctx.out / f"{'ui-test' if ui else 'test'}.xcresult", *selectors])
    return step


def xcode(ctx: Context, stage: str) -> dict:
    if stage == "lint":
        if ".swiftlint.yml" not in ctx.names:
            return skip("no lint convention: add a tracked .swiftlint.yml")
        return steps(["swiftlint", "lint", "--strict"])
    if stage == "build":
        return steps(xcode_build_for_testing(ctx))
    built = "build" in ctx.done or glob.glob(str(ctx.out / "dd" / "Build" / "Products" / "*.xctestrun"))
    before = [] if built else [xcode_build_for_testing(ctx)]
    if stage == "test":
        return steps(*before, xctestrun(ctx, ui=False))
    if stage == "ui-test":
        if not ctx.option("ui_test_plan"):
            return skip("no ui-test convention: pass options.ui_test_plan (the UI test plan of the scheme)")
        return steps(*before, xctestrun(ctx, ui=True))
    flag, container = xcode_container(ctx)
    platform = xcode_platform(ctx)
    version, number = release_version(ctx), build_number(ctx)
    archive = ctx.out / "release" / "App.xcarchive"
    stamp = [f"MARKETING_VERSION={version}"] + ([f"CURRENT_PROJECT_VERSION={number}"] if number else [])
    plist = export_options(ctx, ("ExportOptions.plist",))
    return steps(
        ["xcodebuild", "archive", flag, container, "-scheme", xcode_scheme(ctx, container), "-configuration", "Release",
         "-destination", "generic/platform=" + {"ios": "iOS", "tvos": "tvOS", "macos": "macOS"}[platform],
         "-archivePath", archive, *stamp],
        ["xcodebuild", "-exportArchive", "-archivePath", archive, "-exportOptionsPlist", plist,
         "-exportPath", ctx.out / "release" / "export"],
        collect(ctx, [str(ctx.out / "release" / "export" / "*.ipa"), str(ctx.out / "release" / "export" / "*.pkg")],
                release_target(ctx, "testflight"), version), prepare=False)


def swiftpm(ctx: Context, stage: str) -> dict:
    if stage == "lint":
        return xcode(ctx, "lint")
    scratch = ["-c", ctx.configuration, "--scratch-path", ctx.out / "spm"]
    build = ["swift", "build", "--build-tests", *scratch]
    if stage == "build":
        return steps(build)
    if stage == "test":
        filters = [a for s in ctx.option("test_selectors", []) for a in ("--filter", s)]
        before = [] if "build" in ctx.done else [build]  # incremental: cheap when OUT/spm is from this commit
        return steps(*before, ["swift", "test", "--skip-build", *scratch, *filters])
    if stage == "ui-test":
        return skip("no ui-test convention for a Swift package")
    raise StageError("SwiftPM release is not part of the convention yet: it stays on library-package-release.yml "
                     "(or keep .ci/release.sh)")


def gradle_android(ctx: Context) -> bool:
    for name in ctx.names:
        if name.endswith(("build.gradle", "build.gradle.kts")) and name.count("/") <= 1:
            text = (ctx.source / name).read_text(encoding="utf-8", errors="replace")
            if "com.android.application" in text or "com.android.library" in text or "android {" in text:
                return True
    return False


def gradle(ctx: Context, stage: str) -> dict:
    if not _tracked_executable(ctx.source, "gradlew"):
        raise StageError("Gradle convention: commit an executable gradlew (mode 100755)")
    android = gradle_android(ctx)
    tests = [a for s in ctx.option("test_selectors", []) for a in ("--tests", s)]
    if stage == "lint":
        return steps(["./gradlew", "lintDebug"] if android else ["./gradlew", "check", "-x", "test"])
    if stage == "build":
        return steps(["./gradlew", "assembleDebug", "compileDebugUnitTestSources"] if android
                     else ["./gradlew", "assemble", "testClasses"])
    if stage == "test":  # same project directory: the build's outputs are up to date
        return steps(["./gradlew", "testDebugUnitTest" if android else "test", *tests])
    if stage == "ui-test":
        if not android:
            return skip("no ui-test convention outside Android")
        return steps(["./gradlew", "connectedDebugAndroidTest"])
    version, number = release_version(ctx), build_number(ctx)
    if not android:
        def library(ctx: Context) -> int:
            write_release_json(ctx, "package", [], version)  # `./gradlew publish` runs at publish time
            return 0
        return steps(library)
    stamp = [f"-PversionName={version}"] + ([f"-PversionCode={number}"] if number else [])
    return steps(["./gradlew", "bundleRelease", *stamp],
                 collect(ctx, ["**/build/outputs/bundle/release/*.aab"], release_target(ctx, "play"), version))


def node_manager(ctx: Context) -> str:
    return "pnpm" if "pnpm-lock.yaml" in ctx.names else "yarn" if "yarn.lock" in ctx.names else "npm"


def node_prepare(ctx: Context) -> list:
    return [{"npm": ["npm", "ci", "--no-audit", "--no-fund"], "pnpm": ["pnpm", "install", "--frozen-lockfile"],
             "yarn": ["yarn", "install", "--immutable"]}[node_manager(ctx)]]


def node(ctx: Context, stage: str) -> dict:
    if "package.json" not in ctx.names:
        raise StageError("Node convention: commit package.json and its lockfile at the repository root")
    try:
        scripts = json.loads((ctx.source / "package.json").read_text(encoding="utf-8")).get("scripts") or {}
    except (ValueError, AttributeError):
        raise StageError("Node convention: package.json is not valid JSON") from None
    if stage == "release":
        return oci_release(ctx)
    wanted = {"lint": ("lint", "typecheck"), "build": ("build",), "test": ("test",), "ui-test": ("test:ui",)}[stage]
    found = [name for name in wanted if name in scripts]
    if not found:
        return skip(f"no {stage} convention: add a package.json script named {' or '.join(wanted)}")
    return steps(*[[node_manager(ctx), "run", name] for name in found])


def python_venv(ctx: Context) -> dict:
    venv = ctx.out / "venv"
    return {"VIRTUAL_ENV": str(venv), "PATH": f"{venv / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}"}


def python_prepare(ctx: Context) -> list:
    venv = ctx.out / "venv"
    if "requirements-dev.txt" in ctx.names:
        deps = ["-r", "requirements-dev.txt"]
    elif "requirements.txt" in ctx.names:
        deps = ["-r", "requirements.txt"]
    else:
        deps = None

    def install(ctx: Context) -> int:
        code = ctx.run([sys.executable, "-m", "venv", venv])
        pip = [venv / "bin" / "python", "-m", "pip", "install", "--quiet"]
        if code == 0:
            code = ctx.run([*pip, "--upgrade", "pip"])
        if code == 0 and deps:
            code = ctx.run([*pip, *deps])
        if code == 0 and deps is None and "pyproject.toml" in ctx.names:
            code = ctx.run([*pip, "-e", ".[dev]"]) and ctx.run([*pip, "-e", "."])
        return code
    return [install]


def python(ctx: Context, stage: str) -> dict:
    env = python_venv(ctx)
    py = str(ctx.out / "venv" / "bin" / "python")
    text = "".join((ctx.source / n).read_text(encoding="utf-8", errors="replace") for n in sorted(ctx.root)
                   if n == "pyproject.toml" or (n.startswith("requirements") and n.endswith(".txt")))

    def in_venv(*argv):
        return lambda ctx: ctx.run(list(argv), env)
    if stage == "lint":
        if "[tool.ruff" not in text and not ({"ruff.toml", ".ruff.toml"} & ctx.root):
            return skip("no lint convention: configure ruff ([tool.ruff] or ruff.toml)")
        return steps(in_venv(py, "-m", "pip", "install", "--quiet", "ruff"), in_venv(py, "-m", "ruff", "check", "."))
    if stage == "build":
        if "pyproject.toml" not in ctx.names:
            return skip("no build convention: add pyproject.toml to build a distribution")
        return steps(in_venv(py, "-m", "pip", "install", "--quiet", "build"),
                     in_venv(py, "-m", "build", "--outdir", ctx.out / "python-dist"))
    if stage == "test":
        if not ctx.has("tests/"):
            return skip("no test convention: add a tests/ directory")
        if "pytest" in text:
            return steps(in_venv(py, "-m", "pytest", "-q"))
        return steps(in_venv(py, "-m", "unittest", "discover", "-s", "tests"))
    if stage == "ui-test":
        return skip("no ui-test convention for Python")
    return oci_release(ctx)


def dotnet_prepare(ctx: Context) -> list:
    locked = any(n.endswith("packages.lock.json") for n in ctx.names)
    return [["dotnet", "restore", *(["--locked-mode"] if locked else [])]]


def dotnet(ctx: Context, stage: str) -> dict:
    if stage == "lint":
        return steps(["dotnet", "format", "--verify-no-changes"])
    if stage == "build":
        return steps(["dotnet", "build", "--no-restore", "-c", "Release"])
    if stage == "test":
        reuse = ["--no-build"] if "build" in ctx.done else ["--no-restore"]
        return steps(["dotnet", "test", *reuse, "-c", "Release"])
    if stage == "ui-test":
        return skip("no ui-test convention for .NET")
    return oci_release(ctx)


KINDS = {"flutter": (flutter, flutter_prepare), "xcode": (xcode, None), "swiftpm": (swiftpm, None),
         "gradle": (gradle, None), "node": (node, node_prepare), "python": (python, python_prepare),
         "dotnet": (dotnet, dotnet_prepare)}
assert set(KINDS) == set(ci_kind.KINDS)


def plan_of(ctx: Context, stage: str) -> dict:
    return KINDS[ctx.kind][0](ctx, stage)


def prepare_of(ctx: Context):
    prepare = KINDS[ctx.kind][1]
    return prepare(ctx) if prepare else None


# ---------------------------------------------------------------------------------------------------------------------
# The ladder


def publish(ctx: Context) -> int:
    import ci_publish  # noqa: PLC0415
    return ci_publish.publish(ctx)


def refuse_published(ctx: Context) -> None:
    """Fail the release early, before anything is built, when its version is already published (tag or release)."""
    import ci_publish  # noqa: PLC0415
    try:
        ci_publish.check_unpublished(release_version(ctx), ci_publish.repository_of(ctx), ctx.source)
    except ci_publish.PublishError as error:
        raise StageError(str(error)) from None


def run_stage(ctx: Context, stage: str, args) -> tuple:
    """-> (result, reason)."""
    if stage == "lint" and not ci_stage.lint_enabled():
        return "skipped", "lint is switched off (CIW_LINT_ENABLED=1 switches it on)"
    try:
        override = override_of(ctx.source, stage)
        if stage == "release" and args.no_publish and override:
            return "skipped", f"{override} runs in the publish job"
        if override:
            ctx.say(f"stage {stage}: {override} (override; `ci std {stage}` runs the standard step)")
            return ("passed", "") if ctx.run([f"./{override}"]) == 0 else ("failed", f"{override} failed")
        if stage == "release" and args.publish_only:
            return ("passed", "") if publish(ctx) == 0 else ("failed", "publish failed")
        if stage == "release":
            refuse_published(ctx)
        plan = plan_of(ctx, stage)
    except StageError as error:
        ctx.say(str(error))
        return "failed", str(error)
    if "skip" in plan:
        ctx.say(f"stage {stage} skipped: {plan['skip']}")
        return "skipped", plan["skip"]
    try:
        code = run_plan(ctx, plan, prepare_of(ctx))
        if code == 0 and stage == "release" and not args.no_publish:
            code = publish(ctx)
    except StageError as error:
        ctx.say(str(error))
        return "failed", str(error)
    except OSError as error:
        ctx.say(f"stage {stage}: {error}")
        return "failed", str(error)
    return ("passed", "") if code == 0 else ("failed", f"exit {code}")


def ladder(args, options: dict) -> int:
    source, out = Path(args.source).resolve(), Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    log_dir = Path(args.log_dir).resolve() if args.log_dir else out / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    stages = stages_of(args.operation)
    skipped = {s for s in (args.skip or "").split(",") if s}
    unknown = skipped - set(OPERATIONS)
    if unknown:
        print(f"error: --skip names unknown stages: {', '.join(sorted(unknown))}", file=sys.stderr)
        return 2
    try:
        kind = ci_kind.resolve(source, args.kind or options.get("ci_kind") or "")
    except ci_kind.KindError as error:
        print(f"error: {error}", file=sys.stderr)
        write_result(out, args.operation, "", {s: {"result": "failed", "reason": str(error)} for s in stages})
        return 1
    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
    secrets = ci_run_stage.secrets_from_environment()
    shim = out / ".ci-bin"
    shim.mkdir(exist_ok=True)
    (shim / "ci").write_text(f'#!/bin/sh\nexec "{sys.executable}" "{Path(__file__).resolve()}" "$@"\n')
    (shim / "ci").chmod(0o755)

    def env_for(stage: str) -> dict:
        namespace = argparse.Namespace(stage=stage, home=args.home, gradle_user_home="", git_config=args.git_config,
                                       host_os="macos" if sys.platform == "darwin" else "linux",
                                       work_dir=str(out / "work"))
        env = ci_run_stage.child_environment(namespace, ci_validate_inputs.stage_inputs(contract, stage, options))
        env.update({"CI_RUN_SOURCE": str(source), "CI_RUN_OUT": str(out), "CI_RUN_KIND": kind,
                    "CI_RUN_OPTIONS": json.dumps(options, sort_keys=True), "CI_OUT": str(out),
                    "PATH": f"{shim}{os.pathsep}{env.get('PATH', '')}"})
        return env

    ctx = Context(source, out, kind, options, env_for=env_for)
    results: dict = {}
    blocked = ""
    ci_run_stage.status(f"{args.operation} of a {kind} project: stages {', '.join(stages)}")
    for stage in stages:
        log = ci_run_stage.LogFile(log_dir / f"stage-{stage}.log", secrets)
        ctx.log, ctx.stage = log, stage
        started = time.monotonic()
        ci_run_stage.status(f"stage {stage} started")
        if stage in skipped:
            result, reason = "skipped", "already passed for this commit (--skip)"
            ctx.say(f"stage {stage} skipped: {reason}")  # not in ctx.done: its outputs may be absent here
        elif blocked:
            result, reason = "failed", f"not run: {blocked} failed"
            ctx.say(reason)
        else:
            result, reason = run_stage(ctx, stage, args)
            if result == "passed":
                ctx.done.add(stage)
            if result == "failed":
                blocked = stage
        ctx.say(f"stage {stage} exit {1 if result == 'failed' else 0}")
        log.close()
        results[stage] = {"result": result, "reason": reason, "seconds": round(time.monotonic() - started, 1),
                          "log": str(log_dir / f"stage-{stage}.log")}
        ci_run_stage.status(f"stage {stage} finished result={result}{': ' + reason if reason else ''}")
    if kind == "gradle" and "gradlew" in ctx.names:  # the daemon the stages shared ends with the request
        try:
            subprocess.run(["./gradlew", "--stop"], cwd=source, capture_output=True, env=env_for("build"))
        except OSError:
            pass
    ok = write_result(out, args.operation, kind, results)
    ci_run_stage.status(f"request {'ok' if ok else 'failed'}")
    return 0 if ok else 1


def write_result(out: Path, operation: str, kind: str, results: dict) -> bool:
    ok = all(item["result"] != "failed" for item in results.values())
    document = {"schemaVersion": 1, "operation": operation, "kind": kind, "ok": ok, "stages": results}
    (out / "result.json").write_text(json.dumps(document, indent=1) + "\n", encoding="utf-8")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"kind={kind}\n")
            for stage, item in results.items():
                handle.write(f"{stage}={item['result']}\n")
            handle.write(f"request_ok={'true' if ok else 'false'}\n")
    return ok


def standard(operation: str) -> int:
    """`ci std <op>`: the convention of one stage, from inside its override (no ladder, no override)."""
    try:
        source, out = Path(os.environ["CI_RUN_SOURCE"]), Path(os.environ["CI_RUN_OUT"])
        kind, options = os.environ["CI_RUN_KIND"], json.loads(os.environ.get("CI_RUN_OPTIONS", "{}"))
    except KeyError:
        print("error: `ci std` runs only inside a .ci/<op>.sh started by ci_run.py", file=sys.stderr)
        return 2
    ctx = Context(source, out, kind, options)
    ctx.stage = operation
    ctx.done = {s for s in os.environ.get("CI_RUN_DONE", "").split(",") if s}
    try:
        plan = plan_of(ctx, operation)
        if "skip" in plan:
            ctx.say(f"standard {operation} skipped: {plan['skip']}")
            return 0
        return run_plan(ctx, plan, prepare_of(ctx))
    except StageError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["std"]:
        if len(argv) != 2 or argv[1] not in OPERATIONS:
            print("usage: ci std <" + "|".join(OPERATIONS) + ">", file=sys.stderr)
            return 2
        return standard(argv[1])
    parser = argparse.ArgumentParser(prog="ci_run.py")
    parser.add_argument("operation", choices=OPERATIONS)
    parser.add_argument("--source", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--kind", default="", choices=("", *ci_kind.KINDS))
    parser.add_argument("--options", default="{}", help="JSON object of the request options")
    parser.add_argument("--skip", default="", help="comma-separated stages that already passed for this commit")
    parser.add_argument("--log-dir", default="")
    parser.add_argument("--home", default="", help="ephemeral HOME with credential files (GitHub)")
    parser.add_argument("--git-config", default="")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--no-publish", action="store_true", help="release: build OUT/dist only")
    group.add_argument("--publish-only", action="store_true", help="release: publish the OUT/dist built earlier")
    args = parser.parse_args(argv)
    try:
        options = json.loads(args.options or "{}")
    except ValueError:
        options = None
    if not isinstance(options, dict):
        print("error: --options must be one JSON object", file=sys.stderr)
        return 2
    return ladder(args, options)


if __name__ == "__main__":
    raise SystemExit(main())
