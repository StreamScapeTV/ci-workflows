#!/usr/bin/env python3
"""Read the store information of a project in a store, and save there what Agent State wants (NS-56.23): sync.py -

For the client of Agent State, which runs it with the keys of the store in this process alone. Standard input is
``{"store", "app", "save", "review"?, "rows": [{"field", "language", "value", "write"}]}``: ``value`` is a text, a list of pictures
(``{"file", "sha256", "url"}``) or null; only a row with ``write`` may be saved, and nothing is without ``save``.

The last line printed is ``{"rows": [{"field", "language", "did", "why"?, "live"?}], "note"?}``. did: ``same`` (the store has
the wanted value), ``would_change``, ``changed`` (saved, and read back), ``read`` (not to be written) or ``cannot``. It never
submits, publishes, cancels a review, accepts an agreement or changes a price; only with ``review`` are the changes sent to
Google Play for review. Google Play is our own code (google_play.py), the App Store is Fastlane (app_store.rb), installed at
its locked versions on first use.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import google_play  # noqa: E402

RUBIES = ("ruby", "/opt/homebrew/opt/ruby/bin/ruby", "/usr/local/opt/ruby/bin/ruby")
WORKS = 'require "socket"; require "openssl"; exit(RUBY_VERSION.to_i >= 3)'
KEYS = {"google_play": ["GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64"],
        "app_store": ["APP_STORE_CONNECT_KEY_ID", "APP_STORE_CONNECT_ISSUER_ID", "APP_STORE_CONNECT_API_KEY_P8_BASE64"]}


class Stopped(Exception):
    """Why nothing could be read or saved."""


def fetch(rows: list, folder: Path) -> None:
    """The pictures of the rows that may be saved, with their checksums (Apple compares by MD5)."""
    with ThreadPoolExecutor(google_play.AT_ONCE) as pool:
        list(pool.map(lambda picture: load(picture, folder), [p for row in rows if isinstance(row["value"], list) for p in row["value"]]))


def load(picture: dict, folder: Path) -> None:
    with urllib.request.urlopen(picture["url"], timeout=60) as answer:
        body = answer.read()
    if hashlib.sha256(body).hexdigest() != picture["sha256"]:
        raise Stopped(f"{picture['file']} is not the picture Agent State names")
    path = folder / picture["sha256"] / Path(picture["file"]).name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(body)
    picture.update(path=str(path), md5=hashlib.md5(body, usedforsecurity=False).hexdigest())


def ruby() -> str:
    for name in RUBIES:
        found = shutil.which(name)
        if found and subprocess.run([found, "-e", WORKS], capture_output=True, check=False).returncode == 0:
            return found
    raise Stopped("this machine has no working Ruby 3 or later, which Fastlane needs (brew install ruby)")


def fastlane(asked: dict, environ) -> dict:
    program = ruby()
    lock = (HERE / "Gemfile.lock").read_bytes()
    version = hashlib.sha256(lock + program.encode()).hexdigest()[:12]
    home = Path(environ.get("XDG_CACHE_HOME") or Path(environ["HOME"]) / ".cache") / "ci-workflows" / f"fastlane-{version}"
    env = {**environ, "BUNDLE_GEMFILE": str(home / "Gemfile"), "BUNDLE_PATH": str(home / "gems"), "BUNDLE_FROZEN": "true",
           "LANG": "en_US.UTF-8", "LC_ALL": "en_US.UTF-8", "FASTLANE_OPT_OUT_USAGE": "1", "FASTLANE_SKIP_UPDATE_CHECK": "1",
           "PATH": f"{Path(program).parent}:{environ.get('PATH', '')}"}
    home.mkdir(parents=True, exist_ok=True)
    for name in ("Gemfile", "Gemfile.lock"):
        shutil.copyfile(HERE / name, home / name)
    # the installation runs code of others: it is not given the keys
    bare = {k: v for k, v in env.items() if k not in KEYS["app_store"]}
    made = subprocess.run([program, "-S", "bundle", "install", "--quiet"], env=bare, capture_output=True, text=True, check=False)
    if made.returncode != 0:
        raise Stopped(f"Fastlane could not be installed: {(made.stderr or made.stdout).strip()[-300:]}")
    done = subprocess.run([program, "-S", "bundle", "exec", program, str(HERE / "app_store.rb")], input=json.dumps(asked),
                          env=env, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        lines = [line for line in done.stderr.splitlines() if line.strip() and not line.startswith("\tfrom ")]
        partly = "; some rows may have been saved, read the store again" if asked["save"] else ""
        raise Stopped(f"App Store Connect: {lines[0][:400] if lines else 'no answer'}{partly}")
    return json.loads(done.stdout.strip().splitlines()[-1])


def main(environ=os.environ) -> int:
    try:
        asked = json.loads(sys.stdin.read())
        missing = [name for name in KEYS[asked["store"]] if not environ.get(name)]
        if missing:
            raise Stopped(f"the vault has no {', '.join(missing)}")
        with tempfile.TemporaryDirectory() as folder:
            fetch(asked["rows"], Path(folder))
            out = google_play.run(asked, environ) if asked["store"] == "google_play" else fastlane(asked, environ)
    except (Stopped, google_play.Refused) as error:
        print(error, file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"the store could not be read ({type(error).__name__})", file=sys.stderr)
        return 1
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
