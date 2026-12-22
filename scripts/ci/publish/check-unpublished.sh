#!/usr/bin/env bash
# Refuse a release whose version is already published, so a re-dispatch never publishes twice: the GitHub release
# <version> or v<version>, or a tag of that name other than ALLOW_TAG (the tag a tag-started release is built from).
# Env: GH_TOKEN, REPOSITORY (owner/name), VERSION, ALLOW_TAG (optional).
set -euo pipefail
test -n "${VERSION:-}" || { echo "options.version is required for a release" >&2; exit 2; }
exists() {
  code="$(curl -sS -o /dev/null -w '%{http_code}' -H "Authorization: Bearer ${GH_TOKEN}" \
    -H 'Accept: application/vnd.github+json' "https://api.github.com/repos/${REPOSITORY}/$1")"
  case "${code}" in 200) return 0 ;; 404) return 1 ;; *) echo "GitHub answered ${code} for $1" >&2; exit 2 ;; esac
}
for tag in "${VERSION}" "v${VERSION}"; do
  if exists "releases/tags/${tag}"; then echo "version ${VERSION} is already published (GitHub release ${tag})" >&2; exit 1; fi
  if test "${tag}" != "${ALLOW_TAG:-}" && exists "git/ref/tags/${tag}"; then
    echo "version ${VERSION} is already published (tag ${tag})" >&2; exit 1
  fi
done
echo "version ${VERSION} is not published yet"
