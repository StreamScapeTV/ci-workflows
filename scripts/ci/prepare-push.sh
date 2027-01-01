#!/usr/bin/env bash
# The publish step of release preparation, run in the stamped checkout (a fresh one of the branch head: it is committed in and
# may be detached): commit the version, tag it, push branch and tag together. It runs git only, never a file of the project.
# When the branch moved meanwhile, the finished commit is moved onto the new head (cherry-pick, nothing is stamped again),
# tagged again and pushed again, at most PUSH_ATTEMPTS times. Every other refusal fails at once. Never forced; the two refs go
# together or not at all.
# On an own machine (no TOKEN) it needs BRANCH and TAG only, and uses this machine's git sign-in and identity, its own
# temporary folder when RUNNER_TEMP is not set, and prints what git said when it fails; a failed run leaves no local tag.
# On GitHub (prepare-release.yml) it needs TOKEN, BRANCH, TAG, RUNNER_TEMP (with ci-work/) and writes tag and commit to
# GITHUB_OUTPUT.
set -Eeuo pipefail
attempts="${PUSH_ATTEMPTS:-5}"
fail() { say "prepare failed: $1" >&2; exit 1; }
repo() { git -c core.hooksPath=/dev/null "$@"; }

if [[ -n "${TOKEN:-}" ]]; then
  work="${RUNNER_TEMP}/ci-work"
  log="${work}/prepare.log"
  where="see the prepare log in Grafana"
  depth=(--depth=1)
  say() { echo "$1" | tee -a "${log}"; }
  header="AUTHORIZATION: basic $(printf 'x-access-token:%s' "${TOKEN}" | base64 | tr -d '\n')"
  echo "::add-mask::${header#AUTHORIZATION: basic }"
  printf '%s' "${TOKEN}" | python3 "$(dirname "${BASH_SOURCE[0]}")/log_redact.py" register --basic x-access-token
  remote() {
    GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.https://github.com/.extraheader GIT_CONFIG_VALUE_0="${header}" \
      git -c core.hooksPath=/dev/null "$@"
  }
  git config user.name "github-actions[bot]"
  git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
else
  ! git rev-parse --quiet --verify "refs/tags/${TAG}" > /dev/null || { echo "prepare failed: tag ${TAG} already exists" >&2; exit 1; }
  work="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/prepare.XXXXXX")"
  log="${work}/prepare.log"  # a file: the output can be a socket, which Linux does not open again by its /dev/fd name
  where="see the output of git below"
  depth=()  # a shallow fetch would cut the history of this machine's repository
  say() { echo "$1"; }
  remote() { repo "$@"; }
  trap 'code=$?; test "${code}" = 0 || { git tag -d "${TAG}" > /dev/null 2>&1; cat "${log}" >&2; } || true; rm -rf -- "${work}"' EXIT
fi
base="$(git rev-parse HEAD)"
version_commit=""
git add --all
if git diff --cached --quiet; then
  say "nothing to stamp: tagging the branch head as it is"
else
  repo commit --quiet --no-verify -m "Prepare release ${TAG}"
  version_commit="$(git rev-parse HEAD)"
fi
attempt=1
while :; do
  git tag -f -a "${TAG}" -m "Release ${TAG}" > /dev/null
  status="${work}/push-status.txt"
  code=0
  remote push --porcelain --atomic --no-verify origin "HEAD:refs/heads/${BRANCH}" "refs/tags/${TAG}:refs/tags/${TAG}" \
    > "${status}" 2>> "${log}" || code=$?
  cat "${status}" >> "${log}"
  test "${code}" != 0 || break
  branch_line="$(grep -F "HEAD:refs/heads/${BRANCH}"$'\t' "${status}" || true)"
  tag_line="$(grep -F "refs/tags/${TAG}:refs/tags/${TAG}"$'\t' "${status}" || true)"
  refused="the push was refused: ${branch_line##*$'\t'}; tag: ${tag_line##*$'\t'} (${where})"
  [[ "${tag_line}" != *"already exists"* ]] || fail "tag ${TAG} already exists"
  case "${branch_line}" in
    *"(fetch first)"*|*"(non-fast-forward)"*|*"cannot lock ref"*) ;;
    *) fail "${refused}" ;;
  esac
  remote fetch --quiet --no-tags ${depth[@]+"${depth[@]}"} origin "refs/heads/${BRANCH}" >> "${log}" 2>&1 || fail "cannot fetch ${BRANCH}"
  head="$(git rev-parse FETCH_HEAD)"
  test "${head}" != "${base}" || fail "${refused}"
  test "${attempt}" -lt "${attempts}" || fail "${BRANCH} kept moving: ${attempts} attempts to push were refused"
  attempt=$((attempt + 1))
  say "${BRANCH} moved to ${head}: attempt ${attempt} of ${attempts}"
  sleep "${PUSH_WAIT:-5}"
  repo checkout --quiet --detach "${head}"
  if [[ -n "${version_commit}" ]]; then
    if ! repo cherry-pick --allow-empty --keep-redundant-commits "${version_commit}" >> "${log}" 2>&1; then
      conflicts="$(git diff --name-only --diff-filter=U | tr '\n' ' ')"
      repo cherry-pick --abort >> "${log}" 2>&1 || true
      fail "the version commit does not apply to the new head of ${BRANCH}; conflict in: ${conflicts:-${where}}"
    fi
  fi
  base="${head}"
done

commit="$(git rev-parse HEAD)"
[[ "${commit}" =~ ^[0-9a-f]{40}$ ]]
say "pushed ${BRANCH} and ${TAG} at ${commit}"
test -n "${TOKEN:-}" || exit 0
echo "tag=${TAG}" >> "${GITHUB_OUTPUT}"
echo "commit=${commit}" >> "${GITHUB_OUTPUT}"
