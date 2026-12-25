#!/usr/bin/env python3
"""The optional ci.yaml of a project: which existing secret stands behind a standard secret name (Agent State NS-45.3).

    secrets:
      STANDARD_NAME: EXISTING_SECRET_NAME

It holds names only and is read from the commit that is built (HEAD of the project's checkout). Without the file, or for
a name it does not list, nothing changes. This script only ever handles names on its output; a value is never printed.

    ci_yaml.py names [--dir D]                      {"STANDARD": "SECRET", ...} as JSON
    ci_yaml.py require --kind K --stage S [--target T] [--github] [--dir D]
        fail when a mapped secret this stage and target need is empty in the variable of its standard name
    ci_yaml.py defines --target T [--dir D]         the mapped names a flutter build of the target gets as --dart-define
    ci_yaml.py exec --kind K --stage S [--target T] -- COMMAND...
        a machine's job: set each mapped standard variable from the named job secret, check, then run COMMAND.
        CI_YAML_JOB_SECRETS holds the names of the secrets the job was handed.

The file is parsed here, not with PyYAML, which a runner or a machine may not have: only the shape above is read (with
comments, blank lines and quoted names), so a key given twice is always found. Anything else is refused.
"""
from __future__ import annotations

import argparse
import json
import os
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
}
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


def parse(text: str) -> dict:
    """{standard name: secret name}; CiYamlError for anything but the documented shape."""
    mapping: dict = {}
    section, indent, seen = False, None, False
    for number, raw in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        line = re.sub(r"(^|\s)#.*\Z", "", raw).rstrip()
        if not line.strip() or line == "---":
            continue
        where = f"{FILE} line {number}"
        key, colon, value = line.strip().partition(":")
        depth = len(line) - len(line.lstrip(" "))
        if not colon or "\t" in line[:len(line) - len(line.lstrip())] or (value and not value[0].isspace()):
            raise CiYamlError(f"{where} cannot be read: expected 'secrets:' and below it 'STANDARD_NAME: SECRET_NAME'")
        key, value = _scalar(key), _scalar(value)
        if depth == 0:
            if seen and key == "secrets":
                raise CiYamlError(f"{where}: the key 'secrets' is given twice")
            if key != "secrets" or value not in ("", "{}"):
                raise CiYamlError(f"{where} cannot be read: the only top-level key is 'secrets:' with the names below it")
            seen, section = True, value == ""
            continue
        indent = depth if indent is None else indent
        if not section or depth != indent:
            raise CiYamlError(f"{where} cannot be read: wrong indentation")
        _add(mapping, key, value, where)
    return mapping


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


def mapping_of(folder: str) -> dict:
    text = read(folder)
    return {} if text is None else parse(text)


def needed(name: str, kind: str, stage: str, target: str, github: bool) -> bool:
    """Whether this stage and target need the standard name. A job without a ci_kind (kind '') may need any."""
    if stage == "test":
        return name in TEST
    if stage != "release":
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
    parser.add_argument("action", choices=("names", "require", "defines", "exec"))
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


def main(argv: list) -> int:
    args = arguments(argv)
    try:
        mapping = mapping_of(args.dir)
        if args.action == "defines":
            print("".join(f"{name}\n" for name in defines(mapping, dict(os.environ), args.target)), end="")
            return 0
    except CiYamlError as error:
        print(error, file=sys.stderr)
        return 2
    if args.action == "names":
        print(json.dumps(mapping, sort_keys=True, separators=(",", ":")))
        return 0
    env = mapped_env(mapping, dict(os.environ)) if args.action == "exec" and mapping else dict(os.environ)
    env.pop("CI_YAML_JOB_SECRETS", None)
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
