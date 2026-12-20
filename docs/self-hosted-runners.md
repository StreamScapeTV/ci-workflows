# Self-hosted runners

Owner decisions: 1 Dec 2026 (ci-workflows #1236) and 2 Dec 2026 (the Mac). The Mac has ONE runner, `runner1`, a
LaunchAgent under the owner's own user, and nothing assumes a separate runner user or another runner on that Mac. A Linux machine runs its runners as a dedicated, non-admin operating-system user, never as the
person who uses the machine. Setup is done by hand by the owner; no repository script installs it.

## Why

A self-hosted runner runs each job as the user it is installed for, with that user's files and credentials; GitHub
isolates only its hosted runners. A macOS job's credentials must therefore never land in the owner's native files: since
ci-workflows #1241 `scripts/ci/repository_macos_netrc.py` writes no `~/.netrc` and gives git the credential per job
through environment variables, and `scripts/ci/macos_keychain_guard.py` puts the user keychain context back after each
job (and after a job that was killed). Caches (Xcode DerivedData, SwiftPM, Gradle, Docker layers, simulator devices) live
in the runner user's home: they stay on the machine and persist between jobs, so jobs stay fast without the GitHub cache.
One runner per machine runs one job at a time, so jobs never share a keychain or device concurrently.

## Requirements

| Machine | Labels the runner must have | Notes |
|---|---|---|
| Mac (macOS, ARM64) | `self-hosted`, `macOS`, `ARM64`, `macos-latest-xl`, `macos-latest` | `runner1`, a LaunchAgent of the owner's user |
| Linux (Ubuntu, x86_64) | `self-hosted`, `Linux`, `X64`, `ubuntu-latest-xl` | the workflows assert `runner.environment == self-hosted` and `runner.os == Linux` for `ubuntu-latest-xl` (linux-high-capacity) |

- Mac: the runner user is the owner, whose login keychain is the default keychain the signing steps save and restore.
- Linux: the runner user is not an administrator and has no sudo; its units start at boot (systemd unit with `User=`).
- Tools the jobs need are readable by the runner user (installed system-wide, or in a path the runner user may read).

## macOS

`runner1` lives in `~/github-runners/runner1` and runs from the LaunchAgent
`~/Library/LaunchAgents/actions.runner.StreamScapeTV.runner1.plist` while the owner is logged in. Register it from that
folder with `./config.sh` (labels above) and load it with `launchctl bootstrap gui/$(id -u) <plist>`.

## Linux (Ubuntu)

Run as the owner on the Linux machine. `<runner-user>` is the dedicated non-admin user the owner names for the host.

1. Create the user (no sudo; in the `docker` group because image-build jobs need Docker, which is root-equivalent on
   that host): `sudo useradd -m -s /bin/bash <runner-user> && sudo usermod -aG docker <runner-user>`
2. Get a registration token (valid one hour; never paste it into chat or a file):
   `ORG=StreamScapeTV; gh api -X POST "orgs/${ORG}/actions/runners/registration-token" --jq .token`
3. Per runner (`linux-1` to `linux-N`), install and register it as that user:
   `sudo -u <runner-user> bash -c 'mkdir -p ~/github-runners/<name> && cd ~/github-runners/<name> && curl -fsSL https://github.com/actions/runner/releases/download/v<version>/actions-runner-linux-x64-<version>.tar.gz | tar xz && ./config.sh --url https://github.com/StreamScapeTV --token <token> --name <name> --labels ubuntu-latest-xl --work _work --unattended'`
4. Install and start the systemd unit for that user:
   `cd /home/<runner-user>/github-runners/<name> && sudo ./svc.sh install <runner-user> && sudo ./svc.sh start`

Toolchains the Linux jobs use (JDK, Android SDK, Node, Python) are installed system-wide or by the workflow's setup
steps into the runner user's home; nothing is read from the owner's home.

## Check

- GitHub: StreamScapeTV, Settings, Actions, Runners shows each runner online with the labels above.
- During a job, the owner's home has no job file: `ls -la ~/.netrc` shows nothing the job wrote.
- macOS: `launchctl print gui/$(id -u)/actions.runner.StreamScapeTV.runner1` shows `state = running`.
- Linux: `systemctl show -p User actions.runner.StreamScapeTV.<name>.service` shows `User=<runner-user>`.

## Undo

- macOS: `launchctl bootout gui/$(id -u)/actions.runner.StreamScapeTV.runner1`, then `./config.sh remove --token <removal token>`.
- Linux: `sudo ./svc.sh stop && sudo ./svc.sh uninstall`, then `./config.sh remove --token <removal token>` as `<runner-user>`.

## Throwaway Apple development certificates (TestFlight runs)

Automatic signing (`-allowProvisioningUpdates`) makes Xcode create an "Apple Development: Created via API" certificate
whose private key is soon lost: a github-hosted runner is thrown away, and on the owner's Mac the key lands in the run's
temporary signing keychain (see `docs/apple-signing-keychain.md`; it is appended to the owner's search list for the job only), which is deleted afterwards. The next archive then
fails ("your account already has an Apple Development signing certificate for this machine, but its private key is not
installed", or the account's certificate limit). The `apple.yml` step "Revoke this run's throwaway Apple development
certificates" runs `scripts/ci/apple_development_certificate_cleanup.py` after the product lane and before the App Store
Connect key and the temporary keychain are deleted. Xcode may save the throwaway key in the owner's login keychain instead (only an explicit `--keychain` flag points it elsewhere); such a certificate is not in the temporary keychain and is not revoked. It revokes only certificates that are named "Created via API", are
DEVELOPMENT or IOS_DEVELOPMENT on App Store Connect and whose certificate is in this run's keychains. On a self-hosted
Mac it reads only the temporary distribution keychain, so the owner's certificates are never touched. It admits macOS
only, never fails the release (a fixed `APPLE_DEV_CERT_CLEANUP=WARNING` line) and prints no serial or id.

When the secrets `APPLE_DEVELOPMENT_P12_BASE64` and `APPLE_DEVELOPMENT_P12_PASSWORD` are set (the ones device tests use),
`distribution-setup` also imports that permanent development identity into the run's keychain, so Xcode reuses it and
creates nothing to revoke. The step prints `APPLE_DEVELOPMENT_SIGNING=PASS`, `FAILED` or `NOT_CONFIGURED`; the release goes
on either way. That certificate must not be a "Created via API" one, which the cleanup step would revoke.

## Apple Distribution signing on the owner's Mac

`scripts/ci/apple_credential_preflight.py distribution-setup` and `distribution-cleanup` (the TestFlight signing step of
`apple.yml`) are admitted for `StreamScapeTV/ci-workflows` on macOS, on a github-hosted runner or on a self-hosted runner
whose resolved label (`CI_APPLE_RUNNER_LABEL`, set by `apple.yml` from `resolve_host`) is `macos-latest-xl`, the owner's
Mac (ci-workflows #1274). Any other repository, OS, runner environment or label is refused. A refusal prints
`PREFLIGHT_FAILED_CHECK=<check>` (`repository`, `runner_os`, `runner_environment`, `runner_label`), never a credential
value. The runner user (the owner) has a default (login) keychain; the signing step never changes it; it only appends the temporary keychain to the search list for the job and takes it out again.
