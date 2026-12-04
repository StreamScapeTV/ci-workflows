# Self-hosted runners: one dedicated user per machine

Owner decision, 1 Dec 2026 (ci-workflows #1236). Every self-hosted GitHub Actions runner runs as its own dedicated,
non-admin operating-system user (`ghrunner`), never as the person who uses the machine. This is a one-time setup per
machine, done by hand by the owner; no repository script installs it.

## Why

A self-hosted runner runs each job as the user it is installed for, with that user's files and credentials; GitHub
isolates only its hosted runners. On 1 Dec 2026 the macOS runners still ran as the owner: a macOS job's
`central-registry-auth` step linked the native `~/.netrc` to the job's GitHub App token (Xcode and Foundation read the account's home, not `$HOME`), so while a job ran, every HTTPS git push of the owner and of
local agents used the job token and failed with `403 Write access to repository not granted`. Since ci-workflows #1241 `scripts/ci/repository_macos_netrc.py` writes no `~/.netrc`: it gives git the credential per job through environment variables.

Under a dedicated user, job credentials, keychains and tool state land in that user's home. Caches (Xcode DerivedData,
SwiftPM, Gradle, Docker layers, simulator devices) also live there: they stay on the machine and persist between jobs,
so jobs stay fast without the GitHub cache. The account itself takes a few MB; it never logs into a desktop.

## Requirements

| Machine | Labels the runner must have | Notes |
|---|---|---|
| Mac (macOS, ARM64) | `self-hosted`, `macOS`, `ARM64`, `macos-latest-xl`, `macos-latest` | runner1, runner2 |
| Linux (Ubuntu, x86_64) | `self-hosted`, `Linux`, `X64`, `ubuntu-latest-xl` | the workflows assert `runner.environment == self-hosted` and `runner.os == Linux` for `ubuntu-latest-xl` (linux-high-capacity) |

- The runner user is not an administrator and has no sudo.
- The runners start at boot without anyone logged in (macOS LaunchDaemon with `UserName`, Linux systemd unit with `User=`).
- The person's own home stays untouched during jobs: no `~/.netrc`, keychain or config written there.
- Tools the jobs need are readable by the runner user (installed system-wide, or in a path the runner user may read).

## macOS

Run as the owner when no job is running; each line asks for the admin password through sudo.

1. Create the hidden user:
   `sudo sysadminctl -addUser ghrunner -fullName "GitHub runner" -password "$(openssl rand -base64 24)" && sudo createhomedir -c -u ghrunner && sudo dscl . create /Users/ghrunner IsHidden 1`
2. If the runner environment uses tools in the owner's `~/Library` (the Android SDK), let the runner user pass through it
   (search only: it cannot list or read anything else there): `sudo chmod +a "user:ghrunner allow search" ~/Library`
3. Stop the runners' LaunchAgents and keep their plists:
   `for r in runner1 runner2; do launchctl bootout gui/$(id -u)/actions.runner.StreamScapeTV.$r; mv ~/Library/LaunchAgents/actions.runner.StreamScapeTV.$r.plist ~/Library/LaunchAgents/actions.runner.StreamScapeTV.$r.plist.bak; done`
4. Move the runner folders:
   `sudo mv ~/github-runners /Users/ghrunner/ && sudo mkdir -p /Users/ghrunner/Library/Logs && sudo chown -R ghrunner:staff /Users/ghrunner/github-runners /Users/ghrunner/Library/Logs`
5. Repair the runner's own links: after self-updates `bin` and `externals` are absolute links into the old folder (a moved
   runner exits with 127). Relink them relatively and point `.service` at the daemon:
   `for r in runner1 runner2; do d=/Users/ghrunner/github-runners/$r; sudo ln -sfn bin.<version> $d/bin; sudo ln -sfn externals.<version> $d/externals; sudo chown -h ghrunner:staff $d/bin $d/externals; echo /Library/LaunchDaemons/actions.runner.StreamScapeTV.$r.plist | sudo tee $d/.service >/dev/null; done`
   (`<version>` is the newest `bin.*` folder, for example `2.338.2`.)
6. Install LaunchDaemons from the old plists (paths and `UserName` changed) and start them:
   `for r in runner1 runner2; do sed -e "s#/Users/$USER#/Users/ghrunner#g" -e "s#<string>$USER</string>#<string>ghrunner</string>#" ~/Library/LaunchAgents/actions.runner.StreamScapeTV.$r.plist.bak | sudo tee /Library/LaunchDaemons/actions.runner.StreamScapeTV.$r.plist >/dev/null; sudo launchctl bootstrap system /Library/LaunchDaemons/actions.runner.StreamScapeTV.$r.plist; done`

A new runner on a Mac: install it directly in `/Users/ghrunner` as that user (`sudo -u ghrunner ./config.sh ...`), then
step 6 with a plist written for it. If simulator or UI-test jobs fail without a login session, log `ghrunner` in once in
the background (fast user switching) and record it here.

## Linux (Ubuntu)

Run as the owner on the Linux machine.

1. Create the user (no sudo; in the `docker` group because image-build jobs need Docker, which is root-equivalent on
   that host): `sudo useradd -m -s /bin/bash ghrunner && sudo usermod -aG docker ghrunner`
2. Get a registration token (valid one hour; never paste it into chat or a file):
   `ORG=StreamScapeTV; gh api -X POST "orgs/${ORG}/actions/runners/registration-token" --jq .token`
3. Per runner (`linux-1` to `linux-N`), install and register it as `ghrunner`:
   `sudo -u ghrunner bash -c 'mkdir -p ~/github-runners/<name> && cd ~/github-runners/<name> && curl -fsSL https://github.com/actions/runner/releases/download/v<version>/actions-runner-linux-x64-<version>.tar.gz | tar xz && ./config.sh --url https://github.com/StreamScapeTV --token <token> --name <name> --labels ubuntu-latest-xl --work _work --unattended'`
4. Install and start the systemd unit for that user:
   `cd /home/ghrunner/github-runners/<name> && sudo ./svc.sh install ghrunner && sudo ./svc.sh start`

Toolchains the Linux jobs use (JDK, Android SDK, Node, Python) are installed system-wide or by the workflow's setup
steps into the runner user's home; nothing is read from the owner's home.

## Check

- GitHub: StreamScapeTV, Settings, Actions, Runners shows each runner online with the labels above.
- During a job, the owner's home has no job file: `ls -la ~/.netrc` shows nothing the job wrote.
- macOS: `launchctl print system/actions.runner.StreamScapeTV.<name>` shows `username = ghrunner`, `state = running`.
- Linux: `systemctl show -p User actions.runner.StreamScapeTV.<name>.service` shows `User=ghrunner`.

## Undo

- macOS: `sudo launchctl bootout system/<label>`, delete `/Library/LaunchDaemons/<label>.plist`, move the folder back,
  rename the `.plist.bak` files back and load them with `launchctl bootstrap gui/$(id -u) <plist>`; remove the ACL with
  `sudo chmod -a "user:ghrunner allow search" ~/Library`.
- Linux: `sudo ./svc.sh stop && sudo ./svc.sh uninstall`, then `./config.sh remove --token <removal token>` as `ghrunner`.

## Throwaway Apple development certificates (hosted TestFlight runs)

Automatic signing (`-allowProvisioningUpdates`) makes Xcode create an "Apple Development: Created via API" certificate on
every fresh github-hosted runner, and Apple caps the certificates of an account (a full account fails every archive with
"Your account has reached the maximum number of certificates"). The `apple.yml` step "Revoke this run's throwaway Apple
development certificates" runs `scripts/ci/apple_development_certificate_cleanup.py` after the product lane and before the
App Store Connect key is deleted. It revokes only certificates that are named "Created via API", are DEVELOPMENT or
IOS_DEVELOPMENT on App Store Connect and whose serial number is in this runner's own keychains, so another run's or the
owner's certificates are never touched. It admits only github-hosted macOS, never fails the release (a fixed
`APPLE_DEV_CERT_CLEANUP=WARNING` line) and prints no serial or id.

## Apple Distribution signing on the owner's Mac

`scripts/ci/apple_credential_preflight.py distribution-setup` and `distribution-cleanup` (the TestFlight signing step of
`apple.yml`) are admitted for `StreamScapeTV/ci-workflows` on macOS, on a github-hosted runner or on a self-hosted runner
whose resolved label (`CI_APPLE_RUNNER_LABEL`, set by `apple.yml` from `resolve_host`) is `macos-latest-xl`, the owner's
Mac (ci-workflows #1274). Any other repository, OS, runner environment or label is refused. A refusal prints
`PREFLIGHT_FAILED_CHECK=<check>` (`repository`, `runner_os`, `runner_environment`, `runner_label`), never a credential
value. The runner account (`ghrunner`) also needs a default (login) keychain for the private signing keychain.
