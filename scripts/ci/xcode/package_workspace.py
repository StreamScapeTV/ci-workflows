#!/usr/bin/env python3
"""Writes the workspace the package tests of ci.yaml xcode.packages are built from (Agent State NS-50.17), so that one
xcodebuild call compiles every shared library once. Its one scheme, PackageTests, builds the library targets of the
packages and runs their test targets; it resolves the versions the packages' tracked Package.resolved files pin.

    package_workspace.py --root DIR --workspace DIR.xcworkspace [PACKAGE...]

The arguments are the packages a test request names (default: every package). Prints the test targets, one per line.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ci_yaml  # noqa: E402
import ci_yaml_xcode  # noqa: E402
from ci_yaml_names import CiYamlError  # noqa: E402

SCHEME = "PackageTests"
TARGET = re.compile(r'\.(target|testTarget)\(\s*name:\s*"([^"]+)"')


def chosen(listed: list, selectors: list) -> list:
    named = [selector.rstrip("/") for selector in selectors]
    for name in named:
        if name not in listed:
            raise CiYamlError(f"{name} is not a package of ci.yaml xcode.packages (they are: {', '.join(listed)})")
    return [package for package in listed if not named or package in named]


def targets_of(root: Path, package: str) -> list:
    """(kind, name) of the targets of a package that declares macOS and a test target."""
    manifest = (root / package / "Package.swift").read_text(encoding="utf-8")
    if ".macOS(" not in manifest:
        raise CiYamlError(f"{package} declares no macOS platform: package tests run on macOS")
    found = TARGET.findall(manifest)
    if not any(kind == "testTarget" for kind, _ in found):
        raise CiYamlError(f"{package} declares no .testTarget with a literal name")
    return found


def resolved_pins(root: Path, listed: list) -> dict | None:
    """The pins of the Package.resolved files tracked below the listed packages, None without one."""
    pins, version = {}, None
    for path in sorted(ci_yaml_xcode.tracked(str(root))):
        below = any(package == "." or path.startswith(package + "/") for package in listed)
        if os.path.basename(path) != "Package.resolved" or not below:
            continue
        document = json.loads((root / path).read_text(encoding="utf-8"))
        version = document.get("version", version)
        for pin in document.get("pins", []):
            pins.setdefault(pin["identity"], pin)
    return None if version is None else {"pins": [pins[key] for key in sorted(pins)], "version": version}


def reference(location: str, name: str) -> str:
    return (f'<BuildableReference BuildableIdentifier="primary" BlueprintIdentifier="{name}" BuildableName="{name}" '
            f'BlueprintName="{name}" ReferencedContainer="container:{location}"></BuildableReference>')


def scheme_xml(targets: list) -> str:
    """The scheme of the (location, kind, name) targets."""
    entries = "".join(
        f'<BuildActionEntry buildForTesting="YES" buildForRunning="NO" buildForProfiling="NO" buildForArchiving="NO" '
        f'buildForAnalyzing="NO">{reference(location, name)}</BuildActionEntry>'
        for location, kind, name in targets if kind == "target")
    testables = "".join(f'<TestableReference skipped="NO">{reference(location, name)}</TestableReference>'
                        for location, kind, name in targets if kind == "testTarget")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<Scheme version="1.7">'
            f'<BuildAction parallelizeBuildables="YES" buildImplicitDependencies="YES"><BuildActionEntries>{entries}'
            '</BuildActionEntries></BuildAction>'
            f'<TestAction buildConfiguration="Debug" shouldUseLaunchSchemeArgsEnv="YES"><Testables>{testables}'
            '</Testables></TestAction></Scheme>\n')


def write(root: Path, workspace: Path, listed: list, selected: list) -> list:
    """The workspace of the selected packages; returns their test targets."""
    found = {package: targets_of(root, package) for package in selected}
    shutil.rmtree(workspace, ignore_errors=True)
    schemes = workspace / "xcshareddata" / "xcschemes"
    schemes.mkdir(parents=True)
    # relative to the folder the workspace lies in, which is not inside the checkout
    base = os.path.realpath(workspace.parent)
    where = {package: Path(os.path.relpath(os.path.realpath(root / package), base)).as_posix() for package in selected}
    refs = "".join(f'<FileRef location="group:{where[package]}"></FileRef>' for package in selected)
    (workspace / "contents.xcworkspacedata").write_text(
        f'<?xml version="1.0" encoding="UTF-8"?>\n<Workspace version="1.0">{refs}</Workspace>\n', encoding="utf-8")
    targets = [(where[package], kind, name) for package in selected for kind, name in found[package]]
    (schemes / f"{SCHEME}.xcscheme").write_text(scheme_xml(targets), encoding="utf-8")
    pins = resolved_pins(root, listed)
    if pins:
        swiftpm = workspace / "xcshareddata" / "swiftpm"
        swiftpm.mkdir()
        (swiftpm / "Package.resolved").write_text(json.dumps(pins, indent=2) + "\n", encoding="utf-8")
    return [name for _, kind, name in targets if kind == "testTarget"]


def main(argv: list) -> int:
    parser = argparse.ArgumentParser(prog="package_workspace.py")
    parser.add_argument("--root", default=".")
    parser.add_argument("--workspace", required=True)
    parser.add_argument("packages", nargs="*")
    args = parser.parse_args(argv)
    root = Path(args.root)
    try:
        listed = ci_yaml_xcode.packages(args.root, ci_yaml.load(args.root)["xcode"])
        tests = write(root, Path(args.workspace), listed, chosen(listed, args.packages))
    except CiYamlError as error:
        print(error, file=sys.stderr)
        return 2
    print("\n".join(tests))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
