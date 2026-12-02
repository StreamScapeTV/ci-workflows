"""Give native git (and so SwiftPM and xcodebuild) the job's credentials without ``~/.netrc``.

Every macOS job on one runner user shares ``$HOME``; a link at ``~/.netrc`` made two jobs collide
(ci-workflows #1241). Instead ``install`` writes a per-job directory under the job's
``central-registry-auth`` (a git config and a credential helper, mode 0700) and exports git's
environment variables to later steps through ``GITHUB_ENV``: ``GIT_CONFIG_GLOBAL``,
``GIT_CONFIG_NOSYSTEM``, ``GIT_TERMINAL_PROMPT``, ``GIT_ASKPASS`` and ``GIT_CONFIG_COUNT`` with an empty
``credential.helper`` first (resets the list) and then the per-job helper. ``HOME`` stays unchanged, so
the keychain, codesign and altool keep working. Nothing is written to the native home.
``cleanup`` removes the per-job directory (idempotent); the workflow then removes the auth root.
"""

import os
from pathlib import Path
import shutil
import sys

DIRECTORY = "native-git-credentials"
MARKER = "native-netrc.json"
# Only credentials for these hosts are served, over https.
HELPER = """#!/bin/sh
protocol=""
host=""
while IFS='=' read -r key value; do
  case "$key" in
    protocol) protocol="$value" ;;
    host) host="$value" ;;
  esac
done
test "$protocol" = https || exit 0
dir="$(cd "$(dirname "$0")" && pwd)"
test -f "$dir/credentials/$host" || exit 0
cat "$dir/credentials/$host"
"""


def parse_netrc(text: str) -> dict:
    """Return {host: (login, password)} from a simple ``machine/login/password`` netrc."""
    tokens = text.split()
    hosts, current = {}, None
    for index in range(0, len(tokens) - 1):
        word, value = tokens[index], tokens[index + 1]
        if word == "machine":
            current = {"host": value}
        elif current is not None and word in ("login", "password"):
            current[word] = value
            if "login" in current and "password" in current:
                hosts[current["host"]] = (current["login"], current["password"])
    return hosts


def install(auth_root: Path, github_env: Path) -> None:
    source = auth_root / "home" / ".netrc"
    if source.is_symlink() or not source.is_file() or source.stat().st_mode & 0o077:
        raise ValueError("isolated netrc must be a private regular file")
    credentials = parse_netrc(source.read_text())
    if not credentials:
        raise ValueError("isolated netrc holds no credential")
    # A leftover directory is this job's own (RUNNER_TEMP is per job); start clean.
    base = auth_root / DIRECTORY
    shutil.rmtree(base, ignore_errors=True)
    store = base / "credentials"
    store.mkdir(parents=True, mode=0o700)
    base.chmod(0o700)
    # Publish intent first, so cleanup finds the directory even if install is interrupted.
    (auth_root / MARKER).write_text(str(base))
    for host, (login, password) in credentials.items():
        path = store / host
        path.touch(mode=0o600)
        path.write_text(f"username={login}\npassword={password}\n")
        path.chmod(0o600)
    helper = base / "git-credential-job"
    helper.write_text(HELPER)
    helper.chmod(0o700)
    config = base / "gitconfig"
    config.write_text("")
    config.chmod(0o600)
    values = {
        "GIT_CONFIG_GLOBAL": str(config),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "/usr/bin/true",
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": "credential.helper",
        "GIT_CONFIG_VALUE_0": "",
        "GIT_CONFIG_KEY_1": "credential.helper",
        "GIT_CONFIG_VALUE_1": str(helper),
    }
    with github_env.open("a", encoding="utf-8") as stream:
        for name, value in values.items():
            stream.write(f"{name}={value}\n")


def cleanup(auth_root: Path) -> None:
    marker = auth_root / MARKER
    base = auth_root / DIRECTORY
    if marker.exists() and Path(marker.read_text()) != base:
        raise ValueError("invalid native git credential marker")
    shutil.rmtree(base, ignore_errors=True)
    marker.unlink(missing_ok=True)


if __name__ == "__main__":
    root = Path(os.environ["RUNNER_TEMP"]) / "central-registry-auth"
    if sys.argv[1:] == ["install"]:
        install(root, Path(os.environ["GITHUB_ENV"]))
    elif sys.argv[1:] == ["cleanup"]:
        cleanup(root)
    else:
        raise SystemExit("expected install or cleanup")
