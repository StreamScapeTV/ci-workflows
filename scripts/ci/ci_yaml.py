#!/usr/bin/env python3
"""The optional ci.yaml of a project (Agent State NS-45.3, NS-50.15, NS-50.17, NS-54.25).

    secrets:
      STANDARD_NAME: EXISTING_SECRET_NAME
    release:                  # flutter: before_build, before_upload (tracked scripts), cocoapods, apple_sdk, sentry_project
                              # (xcode: sentry_project only)
      before_build: PATH
    test:                     # flutter: also (a tracked script run after the tests passed)
      also: PATH
    xcode:                    # xcode: folder, build (a list), packages (a list), package_plugins, build_minutes, test_seconds
      build:
        - CONFIGURATION, DESTINATION
    build:                    # xcode, swiftpm: before (a tracked script run before the first build)
      before: PATH
    lint:                     # xcode, swiftpm: swift_format (folders), also (a tracked script run after the linter)
      swift_format: FOLDER FOLDER
    walk_lab:                 # any app: server (a tracked script that starts the backend of a walk, NS-54.25)
      server: PATH
    test_server:              # any kind: the throwaway backend (NS-25.9, ci_yaml_test_server.py, test_server.py)
      compose: PATH           # or start: PATH; profiles, ports, ready, seed, sign_in, notes, needs, variants

It holds names and paths only and is read from the commit that is built (HEAD of the project's checkout). Without the
file, or for a section or key it does not list, nothing changes. A value of a secret is never printed.

    ci_yaml.py names [--dir D]                      {"STANDARD": "SECRET", ...} as JSON
    ci_yaml.py require --kind K --stage S [--target T] [--github] [--dir D]
        fail when a mapped secret this stage and target need is empty in the variable of its standard name
    ci_yaml.py defines --target T [--dir D]         the mapped names a flutter build of the target gets as --dart-define
    ci_yaml.py exec --kind K --stage S [--target T] -- COMMAND...
        a machine's job: set each mapped standard variable from the named job secret, check, then run COMMAND.
        CI_YAML_JOB_SECRETS holds the names of the secrets the job was handed.
    ci_yaml.py get SECTION.KEY [--dir D]            the value of a key, a list one per line, empty without one
    ci_yaml.py check --kind K --stage S [--dir D]   fail for a file that cannot be read, a section of another kind, or a
        test_server compose file with a fixed host port or container_name
    ci_yaml.py folder [--dir D]                     where the Xcode project lies ("." for the root)
    ci_yaml.py builds [--configuration C] [--dir D]   the builds of xcode.build, "CONFIGURATION<tab>DESTINATION"
    ci_yaml.py store [--dir D]                      the variables that hold a store's upload credential, one per line

The stage release-check needs what release needs, but no store credential, and `exec` removes those from its command.

The file is parsed here, not with PyYAML, which a runner or a machine may not have: only the shape above is read (with
comments, blank lines and quoted names), so a key given twice is always found. Anything else is refused.
"""
from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ci_yaml_test_server  # noqa: E402
import ci_yaml_xcode  # noqa: E402
from ci_yaml_names import (BUILT_IN, CI_ONLY_NAMES, CI_ONLY_PREFIXES, OPTIONAL, STANDARD, STORE_CREDENTIALS,  # noqa: E402
                           CiYamlError, needed)

FILE = "ci.yaml"
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
# The sections and their keys (release: and test: are flutter's, release.sentry_project also xcode's).
# A path of PATHS names a tracked file of the repository.
SECTIONS = {"release": ("before_build", "before_upload", "cocoapods", "apple_sdk", "sentry_project"), "test": ("also",),
            "xcode": ("folder", "build", "packages", "package_plugins", "build_minutes", "test_seconds"),
            "build": ("before",), "lint": ("swift_format", "also"), "walk_lab": ("server",),
            "test_server": ci_yaml_test_server.KEYS}
LISTS = (("xcode", "build"), ("xcode", "packages"), *(("test_server", key) for key in ci_yaml_test_server.LISTS))
PATHS = (("release", "before_build"), ("release", "before_upload"), ("test", "also"), ("build", "before"),
         ("lint", "also"), ("walk_lab", "server"), *(("test_server", key) for key in ci_yaml_test_server.PATHS))
SHAPES = {"cocoapods": (re.compile(r"\d+\.\d+\.\d+\Z"), "an exact version, for example 1.16.2"),
          "apple_sdk": (re.compile(r"[1-9]\d*\Z"), "a major version, for example 27"),
          "sentry_project": (re.compile(r"[a-z0-9][a-z0-9_-]*\Z"), "the slug of a Sentry project, for example my-app")}
# The section a stage of another kind would skip in silence, and its checks with it.
STAGE_SECTIONS = {"lint": ("lint",), "build": ("xcode", "build"), "test": ("test", "xcode"),
                  "release": ("release", "xcode"), "release-check": ("release", "xcode")}
KINDS = {"release": ("flutter",), "test": ("flutter",), "xcode": ("xcode",), "build": ("xcode", "swiftpm"),
         "lint": ("xcode", "swiftpm")}
TOP = ", ".join(f"'{name}:'" for name in ("secrets", *SECTIONS))


def _scalar(text: str) -> str:
    text = text.strip()
    if len(text) > 1 and text[0] == text[-1] and text[0] in "'\"":
        return text[1:-1]
    return text


def _line(raw: str) -> tuple | None:
    """(depth, text) of one line, None for one that says nothing."""
    line = re.sub(r"(^|\s)#.*\Z", "", raw).rstrip()
    if not line.strip() or line == "---":
        return None
    return len(line) - len(line.lstrip(" ")), line


def _entry(line: str, where: str) -> tuple:
    """(key, value) of a line 'KEY: VALUE'."""
    key, colon, value = line.strip().partition(":")
    if not colon or "\t" in line[:len(line) - len(line.lstrip())] or (value and not value[0].isspace()):
        raise CiYamlError(f"{where} cannot be read: expected a section ({TOP}) and below it 'KEY: VALUE'")
    return _scalar(key), _scalar(value)


class _Parser:
    def __init__(self) -> None:
        self.document: dict = {"secrets": {}, **{name: {} for name in SECTIONS}}
        self.section, self.takes, self.indent, self.seen = None, False, None, set()
        self.items: tuple | None = None  # (list, section, key, where) of the list that is being read
        self.depth = None  # of its entries

    def line(self, depth: int, line: str, where: str) -> None:
        if self.items and line.strip().startswith("- ") and depth >= (self.depth or self.indent):
            self._item(depth, line.strip()[2:], where)
            return
        self.close()
        key, value = _entry(line, where)
        if depth == 0:
            self._top(key, value, where)
            return
        self.indent = depth if self.indent is None else self.indent
        if not self.takes or depth != self.indent:
            raise CiYamlError(f"{where} cannot be read: wrong indentation")
        if self.section == "secrets":
            _add(self.document[self.section], key, value, where)
        else:
            self._setting(key, value, where)

    def _top(self, key: str, value: str, where: str) -> None:
        if key in self.seen:
            raise CiYamlError(f"{where}: the key '{key}' is given twice")
        if key not in self.document or value not in ("", "{}"):
            raise CiYamlError(f"{where} cannot be read: the top-level keys are {TOP} with their entries below them")
        self.seen.add(key)
        self.section, self.takes, self.indent = key, value == "", None

    def _setting(self, key: str, value: str, where: str) -> None:
        section, settings = self.section, self.document[self.section]
        if key in settings:
            raise CiYamlError(f"{where}: the key '{key}' is given twice")
        if key not in SECTIONS[section]:
            keys = ", ".join(SECTIONS[section])
            raise CiYamlError(f"{where}: '{key}' is not a key of {section}: (the keys: {keys})")
        if (section, key) in LISTS:
            if value:
                raise CiYamlError(f"{where}: {section}.{key} is a list: one '- ENTRY' per line below it")
            settings[key] = []
            self.items, self.depth = (settings[key], section, key, where), None
        elif (section, key) in PATHS:
            settings[key] = ci_yaml_xcode.path_of(value, f"{where}: {section}.{key}")
        elif section in ("release", "test"):
            pattern, wanted = SHAPES[key]
            if not pattern.match(value):
                raise CiYamlError(f"{where}: {section}.{key} needs {wanted}")
            settings[key] = value
        else:
            settings[key] = _checked(section, key, value, where)

    def _item(self, depth: int, text: str, where: str) -> None:
        entries, section, key, _ = self.items
        self.depth = depth if self.depth is None else self.depth
        if depth != self.depth:
            raise CiYamlError(f"{where} cannot be read: wrong indentation")
        entries.append(_checked(section, key, _scalar(text), where))

    def close(self) -> None:
        if self.items and not self.items[0]:
            _, section, key, where = self.items
            raise CiYamlError(f"{where}: {section}.{key} needs at least one '- ENTRY' below it")
        self.items = None


def _checked(section: str, key: str, value: str, where: str) -> str:
    if section == "test_server":
        return ci_yaml_test_server.checked(key, value, where)
    return ci_yaml_xcode.checked(section, key, value, where)


def parse(text: str) -> dict:
    """{"secrets": {standard: secret}, "release": {...}, "test": {...}, ...}; CiYamlError for any other shape."""
    parser = _Parser()
    for number, raw in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        said = _line(raw)
        if said:
            parser.line(*said, f"{FILE} line {number}")
    parser.close()
    if "test_server" in parser.seen:
        ci_yaml_test_server.complete(parser.document)
    return parser.document


def _add(mapping: dict, key: str, value: str, where: str) -> None:
    if key in mapping:
        raise CiYamlError(f"{where}: the key '{key}' is given twice")
    if key not in STANDARD:
        raise CiYamlError(f"{where}: '{key}' is not a standard secret name (the names: {', '.join(sorted(STANDARD))})")
    if not NAME.match(value):
        # the text is not echoed: someone may have put a value where a name belongs
        raise CiYamlError(f"{where}: {key} needs the name of a secret (letters, digits and _)")
    upper = value.upper()
    if upper.startswith(CI_ONLY_PREFIXES) or upper in CI_ONLY_NAMES:
        raise CiYamlError(f"{where}: {key} names {value}, which only serves CI itself and is not for a job")
    mapping[key] = value


def _git(folder: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", folder, *args], capture_output=True, check=False)


def read(folder: str) -> str | None:
    """The text of ci.yaml at HEAD of the folder's repository (its root), None without one."""
    if _git(folder, "rev-parse", "--verify", "-q", "HEAD").returncode == 0:
        entry = _git(folder, "ls-tree", "--full-tree", "HEAD", "--", FILE)
        if entry.returncode:
            raise CiYamlError(f"{FILE} cannot be read from the commit")
        if not entry.stdout.strip():
            return None
        mode, kind, blob = entry.stdout.split(None, 3)[:3]
        if kind != b"blob" or mode == b"120000":
            raise CiYamlError(f"{FILE} cannot be read: it is not a regular file")
        data = _git(folder, "cat-file", "blob", blob.decode()).stdout
    else:  # not a repository: the file as it lies there
        path = os.path.join(folder, FILE)
        if not os.path.lexists(path):
            return None
        try:
            with open(path, "rb") as stream:
                data = stream.read()
        except OSError as error:
            raise CiYamlError(f"{FILE} cannot be read: {error.strerror}") from None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise CiYamlError(f"{FILE} cannot be read: it is not UTF-8 text") from None


def load(folder: str) -> dict:
    """The parsed file of the folder, every path in it checked to be a tracked file."""
    document = parse(read(folder) or "")
    for section, key in PATHS:
        path = document[section].get(key)
        if path:
            entry = _git(folder, "ls-tree", "--full-tree", "HEAD", "--", path).stdout.split(None, 3)
            if entry[:1] not in ([b"100644"], [b"100755"]):
                raise CiYamlError(f"{FILE}: {section}.{key} names {path}, which is not a tracked file of the repository")
    return document


def mapping_of(folder: str) -> dict:
    return load(folder)["secrets"]


def store_names(mapping: dict) -> list:
    """The variables that hold a store or Sentry upload credential: the standard ones and the secrets mapped to them."""
    names = [*STORE_CREDENTIALS, "GOOGLE_PLAY_SERVICE_ACCOUNT_JSON"]
    return names + [mapping[name] for name in STORE_CREDENTIALS if name in mapping and mapping[name] not in names]


def missing(mapping: dict, env: dict, kind: str, stage: str, target: str, github: bool) -> list:
    return [f"{FILE}: {name} is mapped to {secret}, which is missing or empty"
            for name, secret in sorted(mapping.items())
            if name not in OPTIONAL and needed(name, kind, stage, target, github) and not env.get(name)]


def defines(mapping: dict, env: dict, target: str) -> list:
    """The mapped names a flutter build of this target gets as --dart-define (the values stay in the environment)."""
    names = [name for name, targets in sorted(BUILT_IN.items()) if name in mapping and target in targets]
    # A machine whose client did not apply the mapping holds the standard secret under the name: never build that in.
    if not env.get("GITHUB_ACTIONS") and set(names) - set(env.get("CI_YAML_MAPPED", "").split()):
        raise CiYamlError(f"{FILE}: this machine's agent-client did not apply the mapping; update it")
    empty = [name for name in names if not env.get(name)]
    if empty:
        raise CiYamlError("\n".join(f"{FILE}: {name} is mapped to {mapping[name]}, which is missing or empty"
                                    for name in empty))
    return names


def mapped_env(mapping: dict, env: dict) -> dict:
    """The environment of a machine's job: each mapped standard variable holds the named job secret, or nothing."""
    handed = set(env.get("CI_YAML_JOB_SECRETS", "").split())
    result = {key: value for key, value in env.items() if key != "CI_YAML_JOB_SECRETS"}
    for name, secret in mapping.items():
        value = env.get(secret) if secret in handed else None
        if value:
            result[name] = value
        else:  # never the standard secret in place of the named one
            result.pop(name, None)
    result["CI_YAML_MAPPED"] = " ".join(sorted(mapping))
    return result


def arguments(argv: list) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="ci_yaml.py")
    parser.add_argument("action", choices=("names", "require", "defines", "exec", "get", "store", "folder", "builds", "check"))
    parser.add_argument("key", nargs="?", default="")
    parser.add_argument("--dir", default=".")
    parser.add_argument("--kind", default="")
    parser.add_argument("--stage", default="")
    parser.add_argument("--target", default="")
    parser.add_argument("--configuration", default="")
    parser.add_argument("--github", action="store_true")
    split = argv.index("--") if "--" in argv else len(argv)
    args = parser.parse_args(argv[:split])
    args.command = argv[split + 1:]
    if args.action == "exec" and not args.command:
        parser.error("exec needs a command after --")
    return args


def _refuse_other_kinds(document: dict, kind: str, stage: str) -> None:
    """A section on a project of another kind would be skipped in silence, and its checks with it."""
    for section in STAGE_SECTIONS.get(stage, ()):
        if section == "release" and kind == "xcode" and set(document[section]) <= {"sentry_project"}:
            continue
        if kind and kind not in KINDS[section] and document[section]:
            article = "an" if KINDS[section][0] == "xcode" else "a"
            kinds = " or ".join(KINDS[section])
            raise CiYamlError(f"{FILE}: {section}: is for {article} {kinds} project, this one is {kind}")


def _xcode(args: argparse.Namespace, document: dict) -> None:
    """The actions folder and builds."""
    settings = document["xcode"]
    if args.action == "folder":
        print(ci_yaml_xcode.folder(args.dir, settings))
    else:
        for configuration, destination in ci_yaml_xcode.builds(settings, args.configuration):
            print(f"{configuration}\t{destination}")


def _print(args: argparse.Namespace, document: dict) -> int | None:
    """The actions that only print; None for require and exec."""
    mapping = document["secrets"]
    if args.action == "defines":
        print("".join(f"{name}\n" for name in defines(mapping, dict(os.environ), args.target)), end="")
    elif args.action == "names":
        print(json.dumps(mapping, sort_keys=True, separators=(",", ":")))
    elif args.action == "store":
        print("\n".join(store_names(mapping)))
    elif args.action == "get":
        section, _, key = args.key.partition(".")
        if key not in SECTIONS.get(section, ()):
            raise CiYamlError(f"ci_yaml.py get: unknown key {args.key!r}")
        value = document[section].get(key, "")
        print("\n".join(value) if isinstance(value, list) else value)
    elif args.action == "check":
        root = _git(args.dir, "rev-parse", "--show-toplevel").stdout.decode().strip() or args.dir
        how = ci_yaml_test_server.check_compose(root, document["test_server"])
        if how:
            print(f"{FILE}: {how}", file=sys.stderr)
    elif args.action in ("folder", "builds"):
        _xcode(args, document)
    else:
        return None
    return 0


def main(argv: list) -> int:
    args = arguments(argv)
    try:
        document = load(args.dir)
        _refuse_other_kinds(document, args.kind, args.stage)
        printed = _print(args, document)
    except CiYamlError as error:
        print(error, file=sys.stderr)
        return 2
    return _check_and_run(args, document["secrets"]) if printed is None else printed


def _check_and_run(args: argparse.Namespace, mapping: dict) -> int:
    env = mapped_env(mapping, dict(os.environ)) if args.action == "exec" and mapping else dict(os.environ)
    env.pop("CI_YAML_JOB_SECRETS", None)
    if args.action == "exec" and args.stage == "release-check":
        for name in store_names(mapping):
            env.pop(name, None)
    problems = missing(mapping, env, args.kind, args.stage, args.target, args.github)
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 2
    if args.action == "exec":
        sys.stdout.flush()
        os.execvpe(args.command[0], args.command, env)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
