"""A flutter project with a ci.yaml release: section, run through the shared release with stub tools (NS-50.15, NS-50.16)."""
from __future__ import annotations

import base64
import functools
import os
import re
from pathlib import Path
import shutil
import subprocess
import tempfile

from tests.test_flutter_targets import PUBLISH_STUB, Sandbox

# Every tool logs "<tool> <args>"; some make what the next step reads. STUB_* variables change one answer.
TOOL = r"""#!/usr/bin/env bash
tool="$(basename "$0")"
test "${tool}" != keytool || exit 0
printf '%s %s\n' "${tool}" "$*" >> "${STUB_LOG}"
case "${tool} $*" in
  "flutter build appbundle"*)
    if test -f android/app/google-services.json; then echo "services $(ls -l android/app/google-services.json | cut -c1-10) $(cat android/app/google-services.json)" >> "${STUB_LOG}"; fi
    test "${STUB_BUILD:-}" != fail || exit 1
    test "${STUB_BUILD:-}" != wait || sleep 30
    mkdir -p build/app/outputs/bundle/release && touch build/app/outputs/bundle/release/app-release.aab ;;
  "xcodebuild -version") echo "Xcode ${STUB_XCODE:-27.0}" ;;
  "xcrun --sdk"*) echo "${STUB_SDK:-27.0}" ;;
  "xcodebuild archive"*)
    while test $# -gt 0; do test "$1" != -archivePath || { mkdir -p "$2/Products"; echo app > "$2/Products/app"; }; shift; done ;;
  "xcodebuild -exportArchive"*)
    while test $# -gt 0; do test "$1" != -exportPath || out="$2"; shift; done
    mkdir -p "${out}" && touch "${out}/Runner.ipa" ;;
  "gem install"*)
    while test $# -gt 0; do
      case "$1" in --bindir) bin="$2" ;; --version) version="$2" ;; esac
      shift
    done
    mkdir -p "${bin}"
    cat > "${bin}/pod" <<POD
#!/usr/bin/env bash
echo "pinned-pod \$*" >> "\${STUB_LOG}"
case "\$1" in
  --version) echo "${STUB_POD:-$version}" ;;
  install) grep -qxF "COCOAPODS: $version" Podfile.lock || exit 1 ;;
esac
POD
    chmod +x "${bin}/pod" ;;
esac
exit 0
"""
# A hook: says its name, the facts it got and which credential variables it sees (names only).
HOOK = r"""#!/usr/bin/env bash
seen=""
for n in GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64 APP_STORE_CONNECT_KEY_ID APP_STORE_CONNECT_ISSUER_ID \
  APP_STORE_CONNECT_API_KEY_P8_BASE64 XYZ_PLAY CI_ANDROID_PLAY_UPLOAD_KEYSTORE_PATH; do
  test -z "${!n:-}" || seen="${seen} ${n}"
done
name="$(basename "$0" .sh)"
echo "hook ${name} ${CI_PRODUCT_TARGET} ${CI_VERSION} ${CI_BUILD_NUMBER} check=${CI_RELEASE_CHECK:-} seen=[${seen}]" >> "${STUB_LOG}"
if test "${name}" = before_upload; then
  echo "file=$(basename "${CI_RELEASE_FILE}") archive=$(basename "${CI_RELEASE_ARCHIVE:-none}") evidence=$(ls -A "${CI_RELEASE_EVIDENCE}" | wc -l | tr -d ' ')" >> "${STUB_LOG}"
fi
test "${STUB_HOOK_TOUCH:-}" != "${name}" || echo changed >> pubspec.yaml
test "${STUB_HOOK_FAIL:-}" != "${name}" || exit "${STUB_HOOK_CODE:-1}"
"""
HOOKS = "release:\n  before_build: tools/before_build.sh\n  before_upload: tools/before_upload.sh\n"
PINS = "  cocoapods: 1.16.2\n  apple_sdk: 27\n"
CI_YAML = "secrets:\n  GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64: XYZ_PLAY\n" + HOOKS + PINS
STORE = {"GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64": "play", "XYZ_PLAY": "play", "APP_STORE_CONNECT_KEY_ID": "k",
         "APP_STORE_CONNECT_ISSUER_ID": "i", "APP_STORE_CONNECT_API_KEY_P8_BASE64": "p"}


def git(folder: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.org", *args], check=True,
                   capture_output=True)


@functools.cache
def path_without_gem() -> str:
    """PATH with no real `gem`: a folder that has one is replaced by links to all its other files, so no test can reach a
    Ruby of the machine that runs it."""
    folders = []
    for folder in os.environ["PATH"].split(os.pathsep):
        if os.path.exists(os.path.join(folder, "gem")):
            links = Path(tempfile.mkdtemp())
            for name in os.listdir(folder):
                if name != "gem":
                    (links / name).symlink_to(os.path.join(folder, name))
            folder = str(links)
        folders.append(folder)
    return os.pathsep.join(folders)


class Project(Sandbox):
    def __init__(self, ci_yaml: str | None = CI_YAML, stub_publish: bool = True, files: dict | None = None):
        super().__init__(stub_publish)
        for tool in ("flutter", "dart", "xcodebuild", "xcrun", "gem", "pod", "plutil", "keytool"):
            (self.bin / tool).write_text(TOOL)
            (self.bin / tool).chmod(0o755)
        pin = re.search(r"cocoapods: (\S+)", ci_yaml or "")
        version = pin[1] if pin else "1.17.0"
        tracked = {"ios/Podfile.lock": f"COCOAPODS: {version}\n",
                   "tools/before_build.sh": HOOK, "tools/before_upload.sh": HOOK,
                   "pubspec.yaml": "name: app\nversion: 2.5.0+77 # the next one\n", "ios/Podfile": "x\n",
                   "ios/ExportOptions.plist": "x\n", "android/app/build.gradle": "x\n", **(files or {})}
        if ci_yaml is not None:
            tracked["ci.yaml"] = ci_yaml
        for name, text in tracked.items():
            path = self.project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            if name.endswith(".sh"):
                path.chmod(0o755)
        git(self.project, "add", "-A")
        git(self.project, "commit", "-q", "-m", "project")
        (self.root / "tmp").mkdir()

    def release(self, target: str, stage: str = "release", **env: str):
        shutil.rmtree(self.out, ignore_errors=True)
        base = {"CI_EXPORT_OPTIONS": "ios/ExportOptions.plist", "TMPDIR": str(self.root / "tmp"),
                "PATH": f"{self.bin}{os.pathsep}{path_without_gem()}"}
        return self.run(stage, target, **{**base, **env})


def machine(**env: str) -> dict:
    """A machine's job: every job secret is in its environment, and the client has applied ci.yaml."""
    return {"GITHUB_ACTIONS": "", "CI_YAML_MAPPED": "GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64", **STORE, **env}


def services(value: str = "firebase-config") -> str:
    return base64.b64encode(value.encode()).decode()


__all__ = ["CI_YAML", "HOOKS", "PINS", "PUBLISH_STUB", "Project", "STORE", "git", "machine", "path_without_gem", "services"]
