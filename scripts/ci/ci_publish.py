#!/usr/bin/env python3
"""Shared release steps that take the file the release stage built (docs/convention-ci.md step 7). Never rebuilds.

``ci_run.py release`` builds the store/registry artifact once into ``OUT/dist`` with ``OUT/dist/release.json``
(``target``, ``files``, ``version``). This publishes that same file:

* ``testflight``  ``xcrun altool --upload-app`` with an App Store Connect API key: ``APP_STORE_CONNECT_API_KEY_ID``,
                  ``APP_STORE_CONNECT_API_ISSUER_ID``, ``APP_STORE_CONNECT_API_KEY`` (the .p8 text).
* ``play``        Google Play Developer API (edit, bundle upload, track ``options.play_track`` or ``internal``, commit)
                  with the service account JSON ``GOOGLE_PLAY_SERVICE_ACCOUNT_JSON``; the package is
                  ``options.package_name``, else the ``applicationId`` of the tracked Gradle files.
* ``oci``         ``ci_release.py publish`` of the images and charts built by ``ci_release.py build``
                  (``CI_REGISTRY_USERNAME`` / ``CI_REGISTRY_TOKEN``).
* ``package``     ``./gradlew publish`` (a Gradle library).

Each credential is read as ``<NAME>`` or ``CI_RELEASE_SECRET_<NAME>`` (the vault of agent-client, or a GitHub
secret); every ``CI_SECRET_*`` / ``CI_RELEASE_SECRET_*`` value is redacted from the logs.

Before anything is built or uploaded, ``check_unpublished`` refuses a version whose tag (``<version>`` or
``v<version>``) or GitHub release already exists, so a re-dispatched release never publishes twice.
``ci_publish.py check-unpublished --repository OWNER/NAME --version V [--source DIR]`` is the same check for a workflow.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ci_run_stage  # noqa: E402

API = "https://api.github.com"
PLAY = "https://androidpublisher.googleapis.com"
VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+_-]{0,63}")


class PublishError(Exception):
    pass


def secret(name: str) -> str:
    return os.environ.get(name) or os.environ.get(ci_run_stage.RELEASE_SECRET_PREFIX + name) or ""


# ---------------------------------------------------------------------------------------------------------------------
# Never publish twice


def github_token() -> str:
    return os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or os.environ.get("CI_SECRET_SOURCE_TOKEN") or ""


def _github_exists(repository: str, path: str, token: str) -> bool:
    request = urllib.request.Request(f"{API}/repos/{repository}/{path}", headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "User-Agent": "ci-workflows"})
    try:
        with urllib.request.urlopen(request, timeout=30):
            return True
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return False
        raise PublishError(f"GitHub answered {error.code} for {path}: cannot tell whether the version is published") from None
    except urllib.error.URLError as error:
        raise PublishError(f"GitHub is not reachable ({error.reason}): cannot tell whether the version is published") from None


def published(version: str, repository: str = "", source: Path | None = None, exists=_github_exists,
              allow_tag: str = "") -> str:
    """'' when the version is unpublished, else what already exists. Raises when it cannot be told.

    ``allow_tag``: the tag this release is built from (a tag-pushed release): that tag existing is expected; its
    GitHub release existing still refuses."""
    if not VERSION.fullmatch(version or ""):
        raise PublishError(f"invalid release version {version!r}")
    tags = (version, f"v{version}") if not version.startswith("v") else (version,)
    token = github_token()
    if repository and token:
        for tag in tags:
            if tag != allow_tag and exists(repository, f"git/ref/tags/{urllib.parse.quote(tag)}", token):
                return f"tag {tag}"
            if exists(repository, f"releases/tags/{urllib.parse.quote(tag)}", token):
                return f"GitHub release {tag}"
        return ""
    if source is None:
        raise PublishError("cannot check the published versions: no GitHub repository and token, and no source checkout")
    listed = subprocess.run(["git", "-C", str(source), "ls-remote", "--tags", "origin", *[f"refs/tags/{t}" for t in tags]],
                            capture_output=True, text=True)
    if listed.returncode != 0:
        raise PublishError("cannot list the tags of origin: cannot tell whether the version is published")
    for line in listed.stdout.splitlines():
        tag = line.split("refs/tags/", 1)[-1].removesuffix("^{}")
        if tag != allow_tag:
            return "tag " + tag
    return ""


def allowed_tag() -> str:
    """The tag a tag-pushed request is built from (CI_IS_TAG / CI_REF of the executor)."""
    return os.environ.get("CI_REF", "") if os.environ.get("CI_IS_TAG") == "true" else ""


def check_unpublished(version: str, repository: str = "", source: Path | None = None, allow_tag: str | None = None) -> None:
    found = published(version, repository, source, allow_tag=allowed_tag() if allow_tag is None else allow_tag)
    if found:
        raise PublishError(f"version {version} is already published ({found}): refusing to publish it again; "
                           "release a new version")


def repository_of(ctx) -> str:
    return str(ctx.options.get("repository") or os.environ.get("CI_REPOSITORY") or "")


# ---------------------------------------------------------------------------------------------------------------------
# Targets


def testflight(ctx, document: dict, files: list) -> int:
    key_id, issuer, key = (secret("APP_STORE_CONNECT_API_KEY_ID"), secret("APP_STORE_CONNECT_API_ISSUER_ID"),
                           secret("APP_STORE_CONNECT_API_KEY"))
    if not (key_id and issuer and key):
        raise PublishError("TestFlight needs APP_STORE_CONNECT_API_KEY_ID, APP_STORE_CONNECT_API_ISSUER_ID and "
                           "APP_STORE_CONNECT_API_KEY")
    if not re.fullmatch(r"[A-Z0-9]{6,20}", key_id):
        raise PublishError("APP_STORE_CONNECT_API_KEY_ID is not an App Store Connect key id")
    platform = {"tvos": "appletvos", "macos": "macos"}.get(document.get("product_target") or "", "ios")
    with tempfile.TemporaryDirectory() as keys:
        path = Path(keys) / f"AuthKey_{key_id}.p8"
        path.write_text(key, encoding="utf-8")
        path.chmod(0o600)
        for file in files:
            code = ctx.run(["xcrun", "altool", "--upload-app", "--type", platform, "--file", file,
                            "--apiKey", key_id, "--apiIssuer", issuer], {"API_PRIVATE_KEYS_DIR": keys})
            if code != 0:
                return code
    return 0


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def play_token(account: dict) -> str:
    """OAuth token of a Google service account (RS256 JWT signed with openssl; no third-party library)."""
    now = int(time.time())
    claims = {"iss": account["client_email"], "scope": "https://www.googleapis.com/auth/androidpublisher",
              "aud": account.get("token_uri", "https://oauth2.googleapis.com/token"), "iat": now, "exp": now + 3600}
    unsigned = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode()) + "." + _b64(json.dumps(claims).encode())
    with tempfile.NamedTemporaryFile("w", suffix=".pem") as pem:
        os.chmod(pem.name, 0o600)
        pem.write(account["private_key"])
        pem.flush()
        signed = subprocess.run(["openssl", "dgst", "-sha256", "-sign", pem.name], input=unsigned.encode(),
                                capture_output=True)
    if signed.returncode != 0:
        raise PublishError("cannot sign the Google service account assertion")
    body = urllib.parse.urlencode({"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                                   "assertion": unsigned + "." + _b64(signed.stdout)}).encode()
    return _call(claims["aud"], body, {"Content-Type": "application/x-www-form-urlencoded"})["access_token"]


def _call(url: str, data: bytes | None = None, headers: dict | None = None, method: str | None = None) -> dict:
    request = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=600) as response:
            text = response.read().decode() or "{}"
    except urllib.error.HTTPError as error:
        raise PublishError(f"Google Play answered {error.code} for {urllib.parse.urlparse(url).path}") from None
    return json.loads(text)


def package_name(ctx) -> str:
    if ctx.options.get("package_name"):
        return str(ctx.options["package_name"])
    for name in sorted(n for n in ctx.names if n.endswith(("build.gradle", "build.gradle.kts"))):
        match = re.search(r'applicationId\s*=?\s*["\']([A-Za-z0-9_.]+)["\']',
                          (ctx.source / name).read_text(encoding="utf-8", errors="replace"))
        if match:
            return match.group(1)
    raise PublishError("Play upload: pass options.package_name (no applicationId in the tracked Gradle files)")


def play(ctx, document: dict, files: list) -> int:
    raw = secret("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON")
    if not raw:
        raise PublishError("Play upload needs GOOGLE_PLAY_SERVICE_ACCOUNT_JSON")
    try:
        account = json.loads(raw)
    except ValueError:
        raise PublishError("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON is not JSON") from None
    package = package_name(ctx)
    track = str(ctx.options.get("play_track") or "internal")
    auth = {"Authorization": f"Bearer {play_token(account)}"}
    base = f"{PLAY}/androidpublisher/v3/applications/{package}/edits"
    edit = _call(base, b"{}", {**auth, "Content-Type": "application/json"}, "POST")["id"]
    codes = []
    for file in files:
        uploaded = _call(f"{PLAY}/upload/androidpublisher/v3/applications/{package}/edits/{edit}/bundles?uploadType=media",
                         Path(file).read_bytes(), {**auth, "Content-Type": "application/octet-stream"}, "POST")
        codes.append(str(uploaded["versionCode"]))
        ctx.say(f"uploaded {Path(file).name} as version code {uploaded['versionCode']}")
    release = {"releases": [{"name": document.get("version", ""), "versionCodes": codes, "status": "completed"}]}
    _call(f"{base}/{edit}/tracks/{track}", json.dumps(release).encode(), {**auth, "Content-Type": "application/json"}, "PUT")
    _call(f"{base}/{edit}:commit", b"", auth, "POST")
    ctx.say(f"Play {package}: version codes {', '.join(codes)} on track {track}")
    return 0


def oci(ctx, document: dict, files: list) -> int:
    return ctx.run([sys.executable, HERE / "ci_release.py", "publish", "--work-dir", ctx.out / "dist" / "oci",
                    "--log-path", ctx.out / "logs" / "oci-release.log"],
                   {"CI_REGISTRY_USERNAME": secret("CI_REGISTRY_USERNAME"), "CI_REGISTRY_TOKEN": secret("CI_REGISTRY_TOKEN")})


def package(ctx, document: dict, files: list) -> int:
    if ctx.kind != "gradle":
        raise PublishError(f"no package publish convention for a {ctx.kind} project")
    return ctx.run(["./gradlew", "publish", f"-Pversion={document['version']}"])


TARGETS = {"testflight": testflight, "play": play, "oci": oci, "package": package}


def publish(ctx) -> int:
    """Publish OUT/dist as described by OUT/dist/release.json (the ci_run.py release stage calls this)."""
    dist = ctx.out / "dist"
    try:
        document = json.loads((dist / "release.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        ctx.say("publish: OUT/dist/release.json is missing: the release build did not run")
        return 1
    try:
        check_unpublished(document["version"], repository_of(ctx), ctx.source)
        files = [str(dist / name) for name in document.get("files", [])]
        missing = [f for f in files if not Path(f).exists()]
        if missing or document.get("target") not in TARGETS:
            raise PublishError("publish: release.json names a missing file or an unknown target")
        ctx.say(f"publish {document['target']} {document['version']}: {' '.join(document.get('files', []))}")
        return TARGETS[document["target"]](ctx, document, files)
    except PublishError as error:
        ctx.say(str(error))
        return 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check-unpublished")
    check.add_argument("--repository", default="")
    check.add_argument("--version", required=True)
    check.add_argument("--source", default="")
    check.add_argument("--allow-tag", default="", help="the tag this release is built from (tag-pushed release)")
    args = parser.parse_args(argv)
    try:
        check_unpublished(args.version, args.repository, Path(args.source) if args.source else None, args.allow_tag)
    except PublishError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"version {args.version} is not published yet")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
