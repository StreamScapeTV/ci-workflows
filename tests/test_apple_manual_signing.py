"""Manual signing of a Flutter Apple release (scripts/ci/apple_manual_signing.py) with a fake App Store Connect, keychain
and xcodebuild: nothing here reaches Apple or a keychain."""
from __future__ import annotations

import base64
import json
from pathlib import Path
import plistlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))

import apple_manual_signing as manual  # noqa: E402

BUNDLE = "com.example.app"
UUID = "11111111-2222-3333-4444-555555555555"
TEAM, SERIAL = "ABCDE12345", "ABC123"
APPLICATION = "com.apple.product-type.application"
EXTENSION = "com.apple.product-type.app-extension"


def profile(identifier, name="other", state="ACTIVE", kind="IOS_APP_STORE", uuid=UUID):
    return {"id": identifier, "attributes": {"name": name, "profileType": kind, "profileState": state, "uuid": uuid,
                                             "profileContent": base64.b64encode(b"profile").decode()}}


class FakeStore:
    def __init__(self, profiles=(), certificates=None, registered=True):
        self.profiles, self.certificates = list(profiles), certificates or {}
        self.registered, self.calls, self.created = registered, [], None
        self.made = 0

    def send(self, method, url, jwt, body=None):
        path = url.removeprefix(manual.API)
        self.calls.append((method, path.split("?")[0]))
        if method == "DELETE":
            return 204, b""
        if method == "POST":
            self.created = json.loads(body)["data"]
            self.made += 1
            made = profile("new", self.created["attributes"]["name"], uuid=UUID[:-1] + str(self.made))
            return 201, json.dumps({"data": made}).encode()
        if path.startswith("/bundleIds?"):
            asked = url.split("identifier%5D=")[1].split("&")[0]
            known = self.registered if isinstance(self.registered, (list, tuple)) else [BUNDLE] * self.registered
            data = [{"id": "B1", "attributes": {"identifier": asked}}] if asked in known else []
        elif path.startswith("/bundleIds/"):
            data = self.profiles
        elif path.startswith("/profiles/"):
            data = [{"id": "C", "attributes": {"serialNumber": s}} for s in self.certificates[path.split("/")[2]]]
        else:
            data = [{"id": "CERT1", "attributes": {"serialNumber": SERIAL}}]
        return 200, json.dumps({"data": data}).encode()


def find(store, platform="ios"):
    return manual.app_store_profile(manual.Store("jwt", store.send), BUNDLE, platform, SERIAL)


class ProfileTests(unittest.TestCase):
    def test_an_active_profile_with_exactly_this_certificate_is_used_and_nothing_is_written(self):
        store = FakeStore([profile("dev", kind="IOS_APP_DEVELOPMENT"), profile("two"), profile("one", "theirs")],
                          {"two": [SERIAL, "FF"], "one": ["0" + SERIAL]})
        self.assertEqual(find(store)["name"], "theirs")
        self.assertEqual({method for method, _ in store.calls}, {"GET"})

    def test_otherwise_one_profile_is_created_and_only_an_own_unusable_one_is_replaced(self):
        for platform, kind in (("ios", "IOS_APP_STORE"), ("macos", "MAC_APP_STORE")):
            with self.subTest(platform=platform):
                own = manual.profile_name(BUNDLE, platform)
                store = FakeStore([profile("theirs", state="INVALID", kind=kind),
                                   profile("mine", own, state="INVALID", kind=kind)])
                self.assertEqual(find(store, platform)["name"], own)
                self.assertEqual([c for c in store.calls if c[0] != "GET"],
                                 [("DELETE", "/profiles/mine"), ("POST", "/profiles")])
                self.assertEqual(store.created["attributes"], {"name": own, "profileType": kind})
                self.assertEqual(store.created["relationships"]["certificates"]["data"],
                                 [{"type": "certificates", "id": "CERT1"}])

    def test_a_missing_bundle_id_record_stops_before_anything_is_written(self):
        store = FakeStore(registered=False)
        with self.assertRaisesRegex(manual.SigningError, "no bundle id record"):
            find(store)
        self.assertEqual({method for method, _ in store.calls}, {"GET"})


WIDGET, PUSH = ("Widget", EXTENSION), ("Push", EXTENSION)
GROUP = "group.com.example.app"
IDS = {"Runner": BUNDLE, "Widget": BUNDLE + ".widget", "Push": BUNDLE + ".push"}


def project(*targets):
    objects = {"root": {"targets": [f"t{i}" for i in range(len(targets))]}}
    for i, (name, kind) in enumerate(targets):
        objects[f"t{i}"] = {"isa": "PBXNativeTarget", "name": name, "productType": kind, "buildConfigurationList": f"l{i}",
                            "productReference": f"p{i}", "buildPhases": ["embed"] if name == "Runner" else []}
        objects[f"l{i}"] = {"buildConfigurations": [f"d{i}", f"r{i}"]}
        objects[f"d{i}"] = {"name": "Debug", "buildSettings": {"CODE_SIGN_STYLE": "Automatic"}}
        objects[f"r{i}"] = {"name": "Release", "buildSettings": {
            "CODE_SIGN_STYLE": "Automatic", "PROVISIONING_PROFILE_SPECIFIER[sdk=iphoneos*]": "old"}}
        objects[f"b{i}"] = {"isa": "PBXBuildFile", "fileRef": f"p{i}"}
    objects["embed"] = {"isa": "PBXCopyFilesBuildPhase", "files": [f"b{i}" for i in range(1, len(targets))]}
    return plistlib.dumps({"rootObject": "root", "objects": objects})


RUNNER = (("Runner", APPLICATION), ("RunnerTests", "com.apple.product-type.bundle.unit-test"))


class ProjectTests(unittest.TestCase):
    def test_only_the_release_configurations_of_signed_targets_get_manual_signing(self):
        content = project(*RUNNER, WIDGET)
        names = {"Runner": "P", "Widget": "Q"}
        objects = plistlib.loads(manual.manual_project(content, "ios", names, TEAM))["objects"]
        for key, name in (("r0", "P"), ("r2", "Q")):
            settings = objects[key]["buildSettings"]
            self.assertEqual((settings["CODE_SIGN_STYLE"], settings["PROVISIONING_PROFILE_SPECIFIER"]), ("Manual", name))
            self.assertEqual(settings["CODE_SIGN_IDENTITY[sdk=iphoneos*]"], "Apple Distribution")
            self.assertNotIn("PROVISIONING_PROFILE_SPECIFIER[sdk=iphoneos*]", settings)
        for untouched in ("d0", "r1", "d1", "d2"):
            self.assertEqual(objects[untouched], plistlib.loads(content)["objects"][untouched])

    def test_another_signed_product_type_stops_the_release_and_is_named(self):
        with self.assertRaisesRegex(manual.SigningError, "Watch has product type .*watchapp2"):
            manual.signed_targets(plistlib.loads(project(*RUNNER, ("Watch", "com.apple.product-type.application.watchapp2"))))


class BuildTests(unittest.TestCase):
    def run_build(self, platform="ios", installer=True, fail=False, targets=RUNNER, registered=True, granted=(GROUP,),
                  ids=IDS):
        root = Path(tempfile.mkdtemp())
        folder = root / platform
        (folder / "Runner.xcodeproj").mkdir(parents=True)
        pbxproj = folder / "Runner.xcodeproj/project.pbxproj"
        pbxproj.write_bytes(b"the checked-out project")
        (folder / "ExportOptions.plist").write_bytes(plistlib.dumps({"method": "app-store-connect",
                                                                     "signingStyle": "automatic", "teamID": "X"}))
        (folder / "app.entitlements").write_bytes(plistlib.dumps(
            {"com.apple.security.application-groups": ["group.$(APP)"], "keychain-access-groups": []}))
        keychain, homes = root / "signing.keychain-db", [root / "stage-home", root / "runner-home"]
        store, seen = FakeStore(registered=registered), []

        def command(arguments, **_):
            if arguments[0] == "plutil":
                return project(*targets)
            if arguments[0] == "xcodebuild":
                target = arguments[arguments.index("-target") + 1]
                return json.dumps([{"buildSettings": {"PRODUCT_BUNDLE_IDENTIFIER": ids[target], "APP": BUNDLE,
                                                      "CODE_SIGN_ENTITLEMENTS": "app.entitlements"}}]).encode()
            if "cms" in arguments:
                return plistlib.dumps({"Entitlements": {"com.apple.security.application-groups": list(granted)}})
            if "basic" in arguments and installer:
                return b'  1) 0A "3rd Party Mac Developer Installer: Example (ABCDE12345)"\n'
            return b""

        def xcodebuild(arguments):
            profiles = [p for home in homes for p in home.rglob("*provision*") if p.is_file()]
            options = None
            if "-exportArchive" in arguments:
                options = plistlib.loads(Path(arguments[arguments.index("-exportOptionsPlist") + 1]).read_bytes())
            seen.append((arguments, len(profiles), pbxproj.read_bytes(), options))
            if fail:
                raise manual.subprocess.CalledProcessError(65, "xcodebuild")

        before = Path.cwd()
        manual.os.chdir(root)
        self.addCleanup(manual.os.chdir, before)
        error = None
        with mock.patch.object(manual, "distribution_identity", lambda *_: (TEAM, SERIAL)):
            try:
                manual.build(platform, str(root / "dist"), ["-destination", "x"], store=manual.Store("jwt", store.send),
                             keychain=keychain, out=root, homes=homes, command=command, xcodebuild=xcodebuild)
            except (manual.SigningError, manual.subprocess.CalledProcessError) as exc:
                error = exc
        self.assertEqual(pbxproj.read_bytes(), b"the checked-out project")
        self.assertEqual([p for home in homes for p in home.rglob("*") if p.is_file()], [], "profiles are removed")
        self.assertFalse([c for c in store.calls if c[0] != "GET" and c[1].startswith("/certificates")])
        return seen, error, keychain, store

    def test_archive_and_export_sign_manually_with_the_profile_in_both_homes(self):
        for platform in ("ios", "macos"):
            with self.subTest(platform=platform):
                seen, error, keychain, _ = self.run_build(platform)
                self.assertIsNone(error)
                (archive, installed, signed, _), (export, _, _, options) = seen
                self.assertEqual(installed, 4)  # two homes, two profile folders each
                self.assertIn(b"Manual", signed)
                self.assertEqual(archive[:2], ["xcodebuild", "archive"])
                self.assertEqual(archive[-1], f"OTHER_CODE_SIGN_FLAGS=--keychain {keychain}")
                self.assertFalse([a for a in (*archive, *export) if "rovisioning" in a or "authentication" in a])
                self.assertFalse([a for a in archive if a.startswith(("CODE_SIGN", "PROVISIONING"))])
                self.assertEqual(options["signingStyle"], "manual")
                self.assertEqual(options["signingCertificate"], "Apple Distribution")
                self.assertEqual(options["provisioningProfiles"], {BUNDLE: manual.profile_name(BUNDLE, platform)})
                self.assertEqual("installerSigningCertificate" in options, platform == "macos")

    def test_each_app_extension_is_signed_with_its_own_profile(self):
        seen, error, _, _ = self.run_build(targets=(*RUNNER, WIDGET, PUSH), registered=list(IDS.values()))
        self.assertIsNone(error)
        (_, installed, _, _), (_, _, _, options) = seen
        self.assertEqual(installed, 12)  # three profiles in two homes, two folders each
        self.assertEqual(options["provisioningProfiles"], {i: manual.profile_name(i, "ios") for i in IDS.values()})

    def test_an_extension_that_cannot_be_signed_stops_before_the_build_and_says_why(self):
        app_id_only, outside = [BUNDLE], {**IDS, "Widget": "org.other.widget"}
        for why, expected in (({"registered": app_id_only}, r"no bundle id record for com\.example\.app\.widget.*register"),
                              ({"granted": ()}, r"Runner \(com\.example\.app\) lacks .*group\.com\.example\.app.*account"),
                              ({"ids": outside}, r"extension Widget must begin with com\.example\.app\.")):
            with self.subTest(why=why):
                why.setdefault("registered", list(IDS.values()))
                seen, error, _, _ = self.run_build(targets=(*RUNNER, WIDGET), **why)
                self.assertRegex(str(error), expected)
                self.assertEqual(seen, [])

    def test_a_failed_archive_still_restores_the_project_and_removes_the_profiles(self):
        _, error, _, _ = self.run_build(fail=True, targets=(*RUNNER, WIDGET), registered=list(IDS.values()))
        self.assertIsInstance(error, manual.subprocess.CalledProcessError)

    def test_macos_without_an_installer_certificate_stops_before_the_build(self):
        seen, error, _, store = self.run_build("macos", installer=False)
        self.assertIn("installer certificate", str(error))
        self.assertEqual((seen, store.calls), ([], []))


class NoCertificateCreationTests(unittest.TestCase):
    def test_no_flutter_apple_release_script_lets_apple_tools_create_anything(self):
        scripts = [*sorted((ROOT / "scripts/ci/flutter").glob("*.sh")), ROOT / "scripts/ci/publish/testflight.sh",
                   ROOT / "scripts/ci/apple_manual_signing.py", ROOT / "scripts/ci/apple_signing_keychain.py"]
        for path in scripts:
            text = path.read_text(encoding="utf-8")
            # The shell scripts use -allowProvisioningUpdates only with a machine's signed-in Xcode (not a GitHub runner).
            for forbidden in ("-allowProvisioningDeviceRegistration", "-authenticationKey",
                              *(("-allowProvisioningUpdates",) if path.suffix == ".py" else ())):
                self.assertNotIn(forbidden, text, path)
            self.assertNotRegex(text, r"""["'](POST|DELETE|PATCH)["'],\s*f?["'][^"']*certificates""", path)


if __name__ == "__main__":
    unittest.main()
