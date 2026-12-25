#!/usr/bin/env python3
"""What ci.yaml (ci_yaml.py) says for the kinds xcode and swiftpm (Agent State NS-50.17): the values of the xcode:, build:
and lint: keys, the folder of the project, the builds a job takes and the local packages whose tests are its test stage.
"""
from __future__ import annotations

import fnmatch
import os
import posixpath
import re
import subprocess

from ci_yaml_names import CiYamlError

FILE = "ci.yaml"
MINUTES = (re.compile(r"[1-9]\d{0,3}\Z"), "a whole number of minutes, for example 60")
SECONDS = (re.compile(r"[1-9]\d{0,4}\Z"), "a whole number of seconds, for example 300")
TRUSTED = (re.compile(r"trusted\Z"), "the word trusted")
SCALARS = {("xcode", "build_minutes"): MINUTES, ("xcode", "test_seconds"): SECONDS,
           ("xcode", "package_plugins"): TRUSTED}
# The platform of a build's destination that a job of one target takes.
PLATFORMS = {"ios": "iOS", "macos": "macOS", "tvos": "tvOS"}


def path_of(value: str, name: str, what: str = "a file") -> str:
    """The value as a path inside the repository, else CiYamlError."""
    if not value or value.startswith(("/", "~", "-")) or ".." in value.split("/") or not value.isprintable():
        raise CiYamlError(f"{name} needs the path of {what} inside the repository")
    return posixpath.normpath(value)


def checked(section: str, key: str, value: str, where: str) -> str:
    """One value or one list entry of an xcode:, build: or lint: key, normalized; the paths of files are not here."""
    name = f"{where}: {section}.{key}"
    if (section, key) == ("xcode", "folder"):
        return path_of(value, name, "a folder")
    if (section, key) == ("xcode", "packages"):
        return path_of(value, name, "a package folder")
    if (section, key) == ("xcode", "build"):
        configuration, comma, destination = (part.strip() for part in value.partition(","))
        if not (comma and re.match(r"\w[\w.-]*\Z", configuration) and "platform=" in destination):
            raise CiYamlError(f"{name} needs lines of 'CONFIGURATION, DESTINATION', for example "
                              "'- Debug, generic/platform=iOS Simulator'")
        return f"{configuration}, {destination}"
    if (section, key) == ("lint", "swift_format"):
        folders = [path_of(folder, name, "folders") for folder in value.split()]
        if not folders:
            raise CiYamlError(f"{name} needs folders, for example 'App Packages'")
        return " ".join(folders)
    pattern, wanted = SCALARS[(section, key)]
    if not pattern.match(value):
        raise CiYamlError(f"{name} needs {wanted}")
    return value


def tracked(root: str) -> list:
    out = subprocess.run(["git", "-C", root, "-c", "core.quotepath=off", "ls-files", "-z"], capture_output=True,
                         check=False)
    if out.returncode:
        raise CiYamlError(f"{FILE}: the tracked files of the project cannot be listed")
    return out.stdout.decode("utf-8", "replace").split("\0")[:-1]


def has_folder(files: list, folder: str) -> bool:
    return folder == "." or any(path.startswith(folder + "/") for path in files)


def folder(root: str, settings: dict) -> str:
    """Where the Xcode project lies: xcode.folder; else the root when it has a project, workspace or Package.swift; else
    the only folder with a tracked *.xcodeproj (several are refused), else the root."""
    given = settings.get("folder")
    if given:
        if not has_folder(tracked(root), given):
            raise CiYamlError(f"{FILE}: xcode.folder names {given}, which is not a folder of the repository")
        return given
    if any(name.endswith((".xcodeproj", ".xcworkspace")) or name == "Package.swift" for name in os.listdir(root)):
        return "."
    try:
        files = tracked(root)
    except CiYamlError:  # not a repository: the folder as it is
        return "."
    matches = (re.match(r"(.+?)/[^/]+\.xcodeproj/", path) for path in files)
    found = sorted({match[1] for match in matches if match and ".xcodeproj" not in match[1]})
    if len(found) > 1:
        raise CiYamlError("several folders hold an Xcode project, name one (ci.yaml xcode.folder): " + ", ".join(found))
    return found[0] if found else "."


def builds(settings: dict, configuration: str, target: str) -> list:
    """The (configuration, destination) pairs of xcode.build a job takes, in the file's order; [] without the key."""
    lines = [tuple(line.split(", ", 1)) for line in settings.get("build", [])]
    chosen = [(name, destination) for name, destination in lines
              if (not configuration or name.lower() == configuration.lower())
              and (target not in PLATFORMS or f"platform={PLATFORMS[target]}" in destination)]
    if lines and not chosen:
        asked = " ".join(filter(None, (configuration and f"configuration {configuration}",
                                       target and f"target {target}")))
        raise CiYamlError(f"{FILE}: xcode.build has no line for {asked}")
    return chosen


def _matches(pattern: str, path: str) -> bool:
    parts, names = pattern.split("/"), path.split("/")
    return len(parts) == len(names) and all(map(fnmatch.fnmatchcase, names, parts))


def packages(root: str, settings: dict) -> list:
    """The folders of the packages of xcode.packages (a * matches within one path part), each with a Package.swift."""
    have = sorted(posixpath.dirname(path) or "." for path in tracked(root)
                  if posixpath.basename(path) == "Package.swift")
    result: list = []
    for pattern in settings.get("packages", []):
        found = [path for path in have if path == pattern or ("*" in pattern and _matches(pattern, path))]
        if not found:
            raise CiYamlError(f"{FILE}: xcode.packages: {pattern} is not a package of the repository (no tracked "
                              "Package.swift)")
        result += [path for path in found if path not in result]
    return result
