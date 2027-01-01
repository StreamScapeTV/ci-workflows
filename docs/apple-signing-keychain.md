# Apple signing keychain (one reusable step)

`scripts/ci/apple_signing_keychain.py` is the only code in ci-workflows that creates, unlocks, fills and deletes the
temporary signing keychain. `apple_credential_preflight.py` (preflight and TestFlight `distribution-setup`/`-cleanup`),
`repository_apple_physical_device.py` (device tests) both use it.

## Rules

- The keychain is at a static path under `RUNNER_TEMP`: `central-apple-signing-v1/signing.keychain-db`.
- Every command that needs a keychain gets that path explicitly (`security ... <path>`, `codesign --keychain <path>`,
  `OTHER_CODE_SIGN_FLAGS=--keychain <path>`, fastlane match `keychain_name` and `keychain_password`).
- Nothing runs `security default-keychain -s` (user domain or any other): the owner's login keychain (Bitwarden, docker
  login, agents) stays the default. The one change to the user search list: `add_to_search_list` appends the signing
  keychain after the user's own entries during TestFlight `distribution-setup`, before the codesign probe (the probe finds the identity only through the list), and `distribution-cleanup` takes it out
  again before deleting it. Xcode's automatic signing looks for identities only in that list; `--keychain` in
  `OTHER_CODE_SIGN_FLAGS` reaches codesign but not Xcode's identity lookup (proved on Xcode 27.2, 20 Dec 2026: the archive
  of directus-front 1.0.0_135 failed with "No signing certificate" while the identities were in the signing keychain).
  `tests/test_apple_signing_keychain.py` fails if any other script or workflow writes the default or the search list.
- The search list is a preference of `HOME`, and a stage script runs under a private `HOME` (`actions/ci-run-script`), so
  `scripts/ci/flutter/archive-apple.sh` runs `apple_signing_keychain.py for-xcode`: it puts the signing keychain on the
  list of that `HOME` and stops unless `security find-identity -v -p codesigning` lists both an Apple Development and an
  Apple Distribution identity. No default keychain is set there. **This does not prove that Xcode finds them:** on a
  hosted run (22 Dec 2026) the check passed and automatic signing with `-allowProvisioningUpdates` still created a new
  certificate. Why Xcode's lookup differs there is not known.

## Flutter Apple releases sign manually

On a GitHub runner (on a machine, `archive-apple.sh` signs automatically with the account Xcode is signed in to), so that nothing can be created in the Apple account by Xcode, `apple_manual_signing.py` (run by `archive-apple.sh`) gives
`xcodebuild` no API key and no permission to update provisioning:

- the identity is the Apple Distribution one of `CI_SIGNING_KEYCHAIN` (`OTHER_CODE_SIGN_FLAGS=--keychain`; the macOS
  package also needs a 3rd Party Mac Developer Installer identity in that keychain, imported for the target macos from the
  secrets `APPLE_INSTALLER_P12_BASE64` and `APPLE_INSTALLER_P12_PASSWORD`, else the release stops before the build);
- signed are the Runner application and every app extension it embeds, each with its own bundle id (an extension's begins
  with the app's id and a dot) and its own profile;
- the profile is an active App Store profile for that bundle id containing exactly that certificate, taken from
  App Store Connect, else created as `ci-workflows App Store <ios|macos> <bundle id>` (an unusable one of that name is
  replaced; no other profile is deleted and no certificate is ever created or revoked). The bundle id must be registered;
- it is written to the profile folders of the stage's `HOME` and of the runner's own, and removed afterwards;
- `CODE_SIGN_STYLE` and `PROVISIONING_PROFILE_SPECIFIER` are written into the Release configuration of those targets
  in the checked-out project for the run, not passed to `xcodebuild`, which would apply them to pods and Swift packages too;
- the export options are the project's `ExportOptions.plist` with `signingStyle` `manual` and these names;
- with extensions, each target's App Group, push, iCloud and keychain entitlements must be in its profile, else the
  release stops and names target, id and right (App Groups are assigned to an id in the Apple account, the API cannot);
- any other signed product type (a watch app, say) stops the release.

## For repository scripts (`.ci/release.sh` and the like)

The signing step exports two variables to the later steps of the job (and to the device-test entrypoint):

- `CI_SIGNING_KEYCHAIN`: absolute path of the unlocked keychain holding the imported identity.
- `CI_SIGNING_KEYCHAIN_PASSWORD`: per-run random password for it (masked in logs).

Use them like this, and never change the user's default keychain or search list yourself:

- `codesign --keychain "$CI_SIGNING_KEYCHAIN" ...`
- `xcodebuild archive|build ... "OTHER_CODE_SIGN_FLAGS=--keychain $CI_SIGNING_KEYCHAIN"`
- `security unlock-keychain -p "$CI_SIGNING_KEYCHAIN_PASSWORD" "$CI_SIGNING_KEYCHAIN"` and
  `security import <file> -k "$CI_SIGNING_KEYCHAIN" ...` if the script needs them (never without the path).
- fastlane match: `keychain_name: ENV["CI_SIGNING_KEYCHAIN"]`, `keychain_password: ENV["CI_SIGNING_KEYCHAIN_PASSWORD"]`,
  with `readonly` and no `create_keychain`.

Known limit: with automatic signing (not the Flutter releases above) and `-allowProvisioningUpdates`, Xcode may still save a new key in the login keychain;
the throwaway-certificate cleanup reads only the signing keychain and cannot revoke such a certificate.
