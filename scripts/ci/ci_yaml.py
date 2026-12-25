#!/usr/bin/env python3
"""The optional ci.yaml of a project (Agent State NS-45.3, NS-50.15).

    secrets:
      STANDARD_NAME: EXISTING_SECRET_NAME
    release:                  # flutter: before_build, before_upload (tracked scripts), cocoapods, apple_sdk
      before_build: PATH
    test:                     # flutter: also (a tracked script run after the tests passed)
      also: PATH

It holds names and paths only and is read from the commit that is built (HEAD of the project's checkout). Without the
file, or for a section or key it does not list, nothing changes. A value of a secret is never printed.

    ci_yaml.py names [--dir D]                      {"STANDARD": "SECRET", ...} as JSON
    ci_yaml.py require --kind K --stage S [--target T] [--github] [--dir D]
        fail when a mapped secret this stage and target need is empty in the variable of its standard name
    ci_yaml.py defines --target T [--dir D]         the mapped names a flutter build of the target gets as --dart-define
    ci_yaml.py exec --kind K --stage S [--target T] -- COMMAND...
        a machine's job: set each mapped standard variable from the named job secret, check, then run COMMAND.
        CI_YAML_JOB_SECRETS holds the names of the secrets the job was handed.
    ci_yaml.py get SECTION.KEY [--dir D]            the value of a release or test key, empty without one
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

FILE = "ci.yaml"
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
APPLE = ("ios", "macos", "tvos")
# Standard name -> [(kinds, targets, where)] of the release stage that needs it; None means every one.
# A kind is the project's ci_kind; a target is the product target of a flutter job (none given means android).
STORE = [(("flutter",), APPLE, None), (("xcode",), None, None)]
PLAY = [(("flutter",), ("android",), None), (("gradle",), None, None)]
UPLOAD_KEY = [(("flutter",), ("android",), None)]
REGISTRY = [(("flutter",), ("windows", "linux"), None), (("node", "python", "dotnet"), None, None)]
CLOUDFLARE = [(("flutter",), ("web",), None)]
DOCKERHUB = [(("node", "python", "dotnet"), None, None)]
GOOGLE_SERVICES = [(("flutter",), ("android",), None)]
# Signing certificates: GitHub's runners only, a Mac has its own keychain.
P12 = [(("flutter",), ("ios", "macos"), "github")]
INSTALLER = [(("flutter",), ("macos",), "github")]
RELEASE = {
    "APP_STORE_CONNECT_KEY_ID": STORE, "APP_STORE_CONNECT_ISSUER_ID": STORE,
    "APP_STORE_CONNECT_API_KEY_P8_BASE64": STORE, "APPLE_TEAM_ID": STORE,
    "APPLE_DISTRIBUTION_P12_BASE64": P12, "APPLE_DISTRIBUTION_P12_PASSWORD": P12,
    "APPLE_DEVELOPMENT_P12_BASE64": P12, "APPLE_DEVELOPMENT_P12_PASSWORD": P12,
    "APPLE_INSTALLER_P12_BASE64": INSTALLER, "APPLE_INSTALLER_P12_PASSWORD": INSTALLER,
    "GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64": PLAY,
    "ANDROID_PLAY_UPLOAD_KEYSTORE_BASE64": UPLOAD_KEY, "ANDROID_PLAY_UPLOAD_KEYSTORE_PASSWORD": UPLOAD_KEY,
    "ANDROID_PLAY_UPLOAD_KEY_ALIAS": UPLOAD_KEY, "ANDROID_PLAY_UPLOAD_KEY_PASSWORD": UPLOAD_KEY,
    "REVENUECAT_IOS_KEY": [(("flutter",), APPLE, None), (("xcode",), None, None)],
    "REVENUECAT_ANDROID_KEY": PLAY,
    "REGISTRY_USERNAME": REGISTRY, "REGISTRY_WRITE_TOKEN": REGISTRY,
    "CLOUDFLARE_API_TOKEN": CLOUDFLARE, "CLOUDFLARE_ACCOUNT_ID": CLOUDFLARE,
    "DOCKERHUB_USERNAME": DOCKERHUB, "DOCKERHUB_READ_TOKEN": DOCKERHUB,
    "ANDROID_GOOGLE_SERVICES_JSON_BASE64": GOOGLE_SERVICES,
}
# What can upload to a store: a release hook and a release check never get these (NS-50.15, NS-50.16).
STORE_CREDENTIALS = ("APP_STORE_CONNECT_KEY_ID", "APP_STORE_CONNECT_ISSUER_ID", "APP_STORE_CONNECT_API_KEY_P8_BASE64",
                     "GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64")
# The flutter sections and their keys; a path names a tracked file of the repository.
SECTIONS = {"release": ("before_build", "before_upload", "cocoapods", "apple_sdk"), "test": ("also",)}
PATHS = (("release", "before_build"), ("release", "before_upload"), ("test", "also"))
SHAPES = {"cocoapods": (re.compile(r"\d+\.\d+\.\d+\Z"), "an exact version, for example 1.16.2"),
          "apple_sdk": (re.compile(r"[1-9]\d*\Z"), "a major version, for example 27")}
TEST = ("DIRECTUS_LICENSE_KEY",)
STANDARD = frozenset(RELEASE) | frozenset(TEST)
# The one list of standard names whose value is built INTO a flutter app, and for which targets: only when ci.yaml maps
# the name does flutter/release.sh pass it as --dart-define (unmapped, no app gets another app's key).
BUILT_IN = {"REVENUECAT_ANDROID_KEY": ("android",), "REVENUECAT_IOS_KEY": ("ios", "macos")}
# Secrets that only serve CI itself (source app, tailnet, log transport, Agent State, cluster access): never for a job.
CI_ONLY_PREFIXES = ("SOURCE_APP_", "TS_OAUTH_", "S3_", "AGENT_STATE_", "GITHUB_", "ACTIONS_", "CF_ACCESS_",
                    "CLUSTER_INSPECTOR_", "MIRROR_")
CI_ONLY_NAMES = ("LOKI_ENDPOINT", "PROMETHEUS_ENDPOINT")


class CiYamlError(Exception):
    pass


def _scalar(text: str) -> str:
    text = text.strip()
    if len(text) > 1 and text[0] == text[-1] and text[0] in "'\"":
        return text[1:-1]
    return text


def _line(raw: str, where: str) -> tuple | None:
    """(depth, key, value) of one line, None for one that says nothing."""
    line = re.sub(r"(^|\s)#.*\Z", "", raw).rstrip()
    if not line.strip() or line == "---":
        return None
    key, colon, value = line.strip().partition(":")
    if not colon or "\t" in line[:len(line) - len(line.lstrip())] or (value and not value[0].isspace()):
        raise CiYamlError(f"{where} cannot be read: expected a section ('secrets:', 'release:' or 'test:') and below "
                          "it 'KEY: VALUE'")
    return len(line) - len(line.lstrip(" ")), _scalar(key), _scalar(value)


def parse(text: str) -> dict:
    """{"secrets": {standard: secret}, "release": {...}, "test": {...}}; CiYamlError for any other shape."""
    document: dict = {"secrets": {}, **{name: {} for name in SECTIONS}}
    section, takes, indent, seen = None, False, None, set()
    for number, raw in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        where = f"{FILE} line {number}"
        said = _line(raw, where)
        if said is None:
            continue
        depth, key, value = said
        if depth == 0:
            if key in seen:
                raise CiYamlError(f"{where}: the key '{key}' is given twice")
            if key not in document or value not in ("", "{}"):
                raise CiYamlError(f"{where} cannot be read: the top-level keys are 'secrets:', 'release:' and 'test:' "
                                  "with their entries below them")
            seen.add(key)
            section, takes, indent = key, value == "", None
            continue
        indent = depth if indent is None else indent
        if not takes or depth != indent:
            raise CiYamlError(f"{where} cannot be read: wrong indentation")
        if section == "secrets":
            _add(document[section], key, value, where)
        else:
            _setting(document[section], section, key, value, where)
    return document


def _setting(settings: dict, section: str, key: str, value: str, where: str) -> None:
    if key in settings:
        raise CiYamlError(f"{where}: the key '{key}' is given twice")
    if key not in SECTIONS[section]:
        raise CiYamlError(f"{where}: '{key}' is not a key of {section}: (the keys: {', '.join(SECTIONS[section])})")
    if (section, key) in PATHS:
        if not value or value.startswith(("/", "~", "-")) or ".." in value.split("/") or not value.isprintable():
            raise CiYamlError(f"{where}: {section}.{key} needs the path of a file inside the repository")
        value = posixpath.normpath(value)
    else:
        pattern, wanted = SHAPES[key]
        if not pattern.match(value):
            raise CiYamlError(f"{where}: {section}.{key} needs {wanted}")
    settings[key] = value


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
    """The variables that hold a store credential: the standard ones and the secrets mapped to them."""
    names = [*STORE_CREDENTIALS, "GOOGLE_PLAY_SERVICE_ACCOUNT_JSON"]
    return names + [mapping[name] for name in STORE_CREDENTIALS if name in mapping and mapping[name] not in names]


def needed(name: str, kind: str, stage: str, target: str, github: bool) -> bool:
    """Whether this stage and target need the standard name. A job without a ci_kind (kind '') may need any."""
    if stage == "test":
        return name in TEST
    if stage not in ("release", "release-check") or (stage == "release-check" and name in STORE_CREDENTIALS):
        return False
    target = target or ("android" if kind == "flutter" else "")
    for kinds, targets, where in RELEASE.get(name, ()):
        if where == "github" and not github:
            continue
        if kind and kind not in kinds:
            continue
        if not targets or not target or target in targets:
            return True
    return False


def missing(mapping: dict, env: dict, kind: str, stage: str, target: str, github: bool) -> list:
    return [f"{FILE}: {name} is mapped to {secret}, which is missing or empty"
            for name, secret in sorted(mapping.items())
            if needed(name, kind, stage, target, github) and not env.get(name)]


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
    parser.add_argument("action", choices=("names", "require", "defines", "exec", "get", "store"))
    parser.add_argument("key", nargs="?", default="")
    parser.add_argument("--dir", default=".")
    parser.add_argument("--kind", default="")
    parser.add_argument("--stage", default="")
    parser.add_argument("--target", default="")
    parser.add_argument("--github", action="store_true")
    split = argv.index("--") if "--" in argv else len(argv)
    args = parser.parse_args(argv[:split])
    args.command = argv[split + 1:]
    if args.action == "exec" and not args.command:
        parser.error("exec needs a command after --")
    return args


def _refuse_other_kinds(document: dict, kind: str, stage: str) -> None:
    """A section on a project of another kind would be skipped in silence, and its checks with it."""
    section = {"release": "release", "release-check": "release", "test": "test"}.get(stage)
    if kind not in ("", "flutter") and section and document[section]:
        raise CiYamlError(f"{FILE}: {section}: is for a flutter project, this one is {kind}")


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
        print(document[section].get(key, ""))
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
