#!/usr/bin/env python3
"""The test_server: section of ci.yaml (ci_yaml.py, Agent State NS-25.9): the description of a project's throwaway
backend, its checks, and the check of its compose file. test_server.py runs what is described.
"""
from __future__ import annotations

import json
import os
import re
import subprocess

from ci_yaml_names import CiYamlError
from ci_yaml_xcode import path_of

FILE = "ci.yaml"
KEYS = ("compose", "start", "profiles", "ports", "ready", "seed", "sign_in", "notes", "needs", "variants")
LISTS = ("profiles", "ports", "variants")
PATHS = ("compose", "start", "seed", "notes")
PROFILE = re.compile(r"[A-Za-z0-9][\w.-]*\Z")
NAME = re.compile(r"[a-z][a-z0-9_-]*\Z")
VARIANT_ENV = re.compile(r"([A-Za-z_]\w*)=(.*)\Z")
PORT_VARIABLE = re.compile(r"\$\{TEST_SERVER_PORT_[A-Z0-9_]+(?::?[-?][^}]*)?\}|\$TEST_SERVER_PORT_[A-Z0-9_]+")
VARIANT_FORM = ("'- NAME: profile PROFILE, KEY=VALUE, not filled' (one or more of the three), for example "
                "'- sso: AUTH_PROVIDERS=sso, not filled'")


def port_variable(name: str) -> str:
    return "TEST_SERVER_PORT_" + name.upper().replace("-", "_")


def variant(line: str, name: str = f"{FILE}: test_server.variants") -> dict:
    """{"name", "profiles", "env", "filled"} of one line of variants."""
    head, colon, rest = line.partition(":")
    result: dict = {"name": head.strip(), "profiles": [], "env": {}, "filled": True}
    if not colon or not NAME.match(result["name"]) or not rest.strip():
        raise CiYamlError(f"{name} needs lines of {VARIANT_FORM}")
    for item in (part.strip() for part in re.split(r",\s+", rest.strip())):
        env = VARIANT_ENV.match(item)
        if item == "not filled":
            result["filled"] = False
        elif item.startswith("profile ") and PROFILE.match(item[8:].strip()):
            result["profiles"].append(item[8:].strip())
        elif env and not env[1].startswith("TEST_SERVER_") and env[1] != "COMPOSE_PROJECT_NAME":
            result["env"][env[1]] = env[2]
        else:
            raise CiYamlError(f"{name}: '{result['name']}' needs lines of {VARIANT_FORM}")
    return result


def checked(key: str, value: str, where: str) -> str:
    """One value or one list entry of a key that is not a file."""
    name = f"{where}: test_server.{key}"
    if key == "variants":
        variant(value, name)
    elif key == "profiles" and not PROFILE.match(value):
        raise CiYamlError(f"{name} needs lines of '- PROFILE'")
    elif key == "ports" and not NAME.match(value):
        raise CiYamlError(f"{name} needs lines of '- NAME' (small letters, digits, - and _), for example '- api'")
    elif key == "ready" and not (value.startswith("/") and value.isprintable() and " " not in value):
        raise CiYamlError(f"{name} needs a path of the first port, for example /health")
    elif key == "needs" and value != "kvm":
        raise CiYamlError(f"{name} needs the word kvm, or leave the key out")
    elif key == "sign_in" and not value:
        raise CiYamlError(f"{name} needs the test sign-in as text")
    return value


def complete(document: dict) -> None:
    """What only the whole section can tell."""
    settings = document["test_server"]
    if ("compose" in settings) == ("start" in settings):
        raise CiYamlError(f"{FILE}: test_server needs exactly one of 'compose: FILE' or 'start: SCRIPT'")
    if "server" in document["walk_lab"]:
        raise CiYamlError(f"{FILE}: test_server replaces walk_lab.server: remove 'walk_lab:' and keep 'test_server:'")
    ports = [port_variable(name) for name in settings.get("ports", [])]
    if len(set(ports)) != len(ports):
        raise CiYamlError(f"{FILE}: test_server.ports names one port twice: give each port a name of its own")
    variants = [variant(line) for line in settings.get("variants", [])]
    if len({one["name"] for one in variants}) != len(variants):
        raise CiYamlError(f"{FILE}: test_server.variants names one variant twice: give each variant a name of its own")
    if "compose" not in settings and (settings.get("profiles") or any(one["profiles"] for one in variants)):
        raise CiYamlError(f"{FILE}: test_server: profiles are for 'compose:'; remove them or name a compose file")
    if "ready" in settings and not ports:
        raise CiYamlError(f"{FILE}: test_server.ready is a path of the first port: name it under 'ports:'")


def description(settings: dict) -> dict:
    """The section as the client reads it; {} without one."""
    if not settings:
        return {}
    return {"compose": settings.get("compose", ""), "start": settings.get("start", ""),
            "profiles": settings.get("profiles", []), "ports": settings.get("ports", []),
            "ready": settings.get("ready", ""), "seed": settings.get("seed", ""),
            "sign_in": settings.get("sign_in", ""), "notes": settings.get("notes", ""),
            "needs": settings.get("needs", ""), "variants": [variant(line) for line in settings.get("variants", [])]}


def _fixed(port: str) -> bool:
    """Whether a 'ports:' entry of a compose file (short form, or published:) names a host port of its own."""
    port = PORT_VARIABLE.sub("", port.strip().strip("'\""))
    port = re.sub(r"\$\{\w+:?-([^}]*)\}", r"\1", port)  # a default counts
    port = re.sub(r"\$\{[^}]*\}|\$\w+|\[[^\]]*\]", "", port)
    parts = port.split("/")[0].split(":")
    return len(parts) > 1 and bool(re.search(r"\d", parts[-2]))


def _text_problems(text: str) -> list:
    """The simple reading of a compose file: container_name, and fixed host ports under ports:."""
    problems, inside = [], None  # inside: the indentation of the 'ports:' that is being read
    for raw in text.splitlines():
        line = re.sub(r"(^|\s)#.*\Z", "", raw).rstrip()
        if not line:
            continue
        depth, said = len(line) - len(line.lstrip()), line.strip()
        if inside is not None and (depth < inside or (depth == inside and not said.startswith("-"))):
            inside = None
        if said.startswith("container_name:"):
            problems.append("container_name")
        elif said.startswith("ports:"):
            inside = depth
            problems += [entry for entry in re.findall(r"[\"']([^\"']*)[\"']", said) if _fixed(entry)]
        elif inside is not None:
            item = said.removeprefix("-").strip()
            key, colon, value = item.partition(": ")
            if colon and key == "published":
                if _fixed(value.strip().strip("'\"") + ":0"):
                    problems.append(item)
            elif said.startswith("-") and not re.match(r"\w+:(\s|\Z)", item) and _fixed(item):
                problems.append(item)
    return problems


def _config_problems(root: str, path: str) -> list | None:
    """The same, of what `docker compose config` resolves; None when docker cannot say."""
    with open(os.path.join(root, path), encoding="utf-8") as stream:
        names = sorted(set(re.findall(r"TEST_SERVER_PORT_[A-Z0-9_]+", stream.read())))
    marks = {name: str(64000 + number) for number, name in enumerate(names)}
    try:
        said = subprocess.run(["docker", "compose", "-f", path, "--profile", "*", "config", "--format", "json"],
                              cwd=root, env={**os.environ, **marks}, capture_output=True, text=True, check=False,
                              timeout=60)
        services = json.loads(said.stdout)["services"] if said.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError):
        return None
    if services is None:
        return None
    problems = []
    for service in services.values():
        if service.get("container_name"):
            problems.append("container_name")
        for port in service.get("ports", []):
            published = str(port.get("published") or "")
            if published not in ("", "0", *marks.values()):
                problems.append(f"the host port {published}")
    return problems


def check_compose(root: str, settings: dict) -> str:
    """Refuses a compose file with a fixed host port or container_name; returns how it was read."""
    path = settings.get("compose")
    if not path:
        return ""
    problems, how = _config_problems(root, path), "with docker compose config"
    if problems is None:
        how = "as text (docker compose config is not to be had here)"
        with open(os.path.join(root, path), encoding="utf-8") as stream:
            problems = _text_problems(stream.read())
    if "container_name" in problems:
        raise CiYamlError(f"{FILE}: {path} sets container_name: remove it, compose names the containers after the project")
    if problems:
        example = port_variable((settings.get("ports") or ["app"])[0])
        raise CiYamlError(f"{FILE}: {path} has a fixed host port ({problems[0]}): write it as "
                          f"\"127.0.0.1:${{{example}:-}}:CONTAINER_PORT\", with the name of a port of test_server.ports")
    return f"{path} checked {how}"
