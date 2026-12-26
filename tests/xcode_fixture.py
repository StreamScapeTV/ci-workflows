"""A project and stub tools for the tests of the xcode and swiftpm stage scripts (ci.yaml, Agent State NS-50.17)."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
BASH = "/bin/bash" if Path("/bin/bash").exists() else shutil.which("bash")  # macOS: Bash 3.2
# One stub for xcodebuild, swift and xcrun: it records its folder and arguments. A word of STUB_FAIL among them fails it.
STUB = f"""#!{sys.executable}
import json, os, sys
name, args = os.path.basename(sys.argv[0]), sys.argv[1:]
with open(os.environ["CALLS"], "a") as calls:
    calls.write(json.dumps([name, os.path.basename(os.getcwd()), *args]) + "\\n")
if name == "swift" and "dump-package" in args:  # the package's dump.json stands for what the toolchain reads
    try:
        print(open(os.path.join(args[args.index("--package-path") + 1], "dump.json")).read())
    except OSError:
        sys.exit("error: the manifest cannot be compiled")
    sys.exit(0)
if name == "xcodebuild" and args[:1] == ["test-without-building"]:  # the result: a passed test per chosen target
    idle = os.environ.get("STUB_NO_TESTS", "").split()
    targets = [a.split(":", 1)[1] for a in args if a.startswith("-only-testing:")]
    case = {{"nodeType": "Test Case", "name": "works()", "result": "Passed"}}
    nodes = [{{"nodeType": "Unit test bundle", "name": t, "children": [] if t in idle else [case]}} for t in targets]
    with open(args[args.index("-resultBundlePath") + 1], "w") as result:
        json.dump({{"testNodes": nodes}}, result)
if name == "xcodebuild" and "-archivePath" in args and args[0] == "archive":
    os.makedirs(os.path.join(args[args.index("-archivePath") + 1], "Products", "Applications"), exist_ok=True)
if name == "xcodebuild" and "-exportPath" in args:
    out = args[args.index("-exportPath") + 1]
    os.makedirs(out, exist_ok=True)
    open(os.path.join(out, "App.ipa"), "w").write("ipa")
if name == "swift" and args[:1] == ["format"]:
    sys.stderr.write(os.environ.get("STUB_FORMAT", ""))
    sys.exit(1 if os.environ.get("STUB_FORMAT") else 0)
word = os.environ.get("STUB_FAIL")
sys.exit(65 if word and any(word in a for a in args) else 0)
"""


def package(folder: str, name: str, macos: bool = True, tests: bool = True, swift: str = "", remote: tuple = ()) -> dict:
    """A package's manifest and, in dump.json, what `swift package dump-package` says of it."""
    platforms = ".macOS(.v15)" if macos else ".iOS(.v18)"
    test = f', .testTarget(name: "{name}Tests", dependencies: ["{name}"])' if tests else ""
    text = f'let package = Package(name: "{name}", platforms: [{platforms}], targets: [.target(name: "{name}"){test}])\n'
    dump = {"platforms": [{"platformName": "macos" if macos else "ios"}],
            "targets": [{"name": name, "type": "regular"}, *([{"name": f"{name}Tests", "type": "test"}] if tests else [])],
            "dependencies": [{"sourceControl": [{"identity": identity}]} for identity in remote]}
    return {f"{folder}/Package.swift": swift or text, f"{folder}/dump.json": json.dumps(dump)}


class XcodeCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.project, self.out, self.bin = self.tmp / "project", self.tmp / "out", self.tmp / "bin"
        self.calls_file = self.tmp / "calls"
        for folder in (self.project, self.out, self.bin):
            folder.mkdir()
        for tool in ("xcodebuild", "swift", "xcrun"):
            self.executable(self.bin / tool, STUB)

    def executable(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)

    def files(self, files: dict) -> None:
        """Writes the files into the project and commits them; a .sh is executable."""
        for name, text in files.items():
            path = self.project / name
            if name.endswith(".sh"):
                self.executable(path, text)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
        git = ["git", "-C", str(self.project), "-c", "user.name=t", "-c", "user.email=t@example.org"]
        for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "--allow-empty", "-m", "x"]):
            subprocess.run([*git, *args], check=True, capture_output=True)

    def xcode_project(self, folder: str = "", name: str = "One") -> dict:
        prefix = f"{folder}/" if folder else ""
        return {f"{prefix}{name}.xcodeproj/xcshareddata/xcschemes/{name}.xcscheme": "scheme",
                f"{prefix}ExportOptions.plist": "plist"}

    def run_script(self, script: str, **env: str) -> subprocess.CompletedProcess[str]:
        base = {key: value for key, value in os.environ.items() if not key.startswith("CI_")}
        base.update(PATH=f"{self.bin}{os.pathsep}{base['PATH']}", CALLS=str(self.calls_file), CI_OUT=str(self.out),
                    CI_DESTINATION="platform=macOS", CI_TEST_PLAN="UI", CI_VERSION="1.0", GITHUB_ACTIONS="true", **env)
        self.calls_file.write_text("")
        return subprocess.run([BASH, str(ROOT / "scripts/ci" / script.split()[0]), *script.split()[1:]], cwd=self.project, env=base,
                              capture_output=True, text=True, timeout=120)

    def calls(self, tool: str = "xcodebuild") -> list:
        """The arguments of each call of the tool, the script's temporary folder written as REPORT, CI_OUT as OUT."""
        result = []
        for line in self.calls_file.read_text().splitlines():
            name, _, *args = json.loads(line)
            if name == tool:
                args = [a.replace(str(self.out), "OUT") for a in args]
                result.append([re.sub(r"^\S*/(?=[\w-]+\.(xcresult|sarif)$)", "REPORT/", a) for a in args])
        return result

    def folders(self) -> list:
        return [json.loads(line)[1] for line in self.calls_file.read_text().splitlines()]

    def passed(self, done: subprocess.CompletedProcess[str]) -> None:
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def swiftlint_env(self) -> dict:
        """A stub SwiftLint in place of the pinned download, and on Linux a stub Swift toolchain."""
        archive = self.tmp / "swiftlint.zip"
        with zipfile.ZipFile(archive, "w") as out:
            out.writestr("swiftlint", '#!/bin/sh\nif [ "$1" = version ]; then echo 9.0.0; exit; fi\n'
                                      'echo "[\\"swiftlint\\", \\"x\\", \\"$1\\", \\"$2\\"]" >> "$CALLS"\n')
        table = self.tmp / "tools.tsv"
        table.write_text("\t".join(["swiftlint", "9.0.0", "any", "unzip", archive.as_uri(),
                                    hashlib.sha256(archive.read_bytes()).hexdigest()]) + "\n")
        lib = self.tmp / "toolchain/usr/lib"
        (lib / "swift").mkdir(parents=True, exist_ok=True)
        (lib / "libsourcekitdInProc.so").touch()
        self.executable(self.bin / "swiftc",
                        f'#!/bin/sh\necho \'{{"paths":{{"runtimeResourcePath":"{lib}/swift"}}}}\'\n')
        return {"CI_QUALITY_TOOLS_TABLE": str(table), "CI_QUALITY_TOOLS_DIR": str(self.tmp / "cache")}
