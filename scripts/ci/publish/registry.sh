#!/usr/bin/env bash
# Push one release file to the owner's private package registry (Forgejo packages), never over a version it already has.
#   registry.sh generic <file.msix> [--check]  PUT <root>/generic/<package>/<version>/<file name>, the file named
#                                              <package>_<version>_<arch>.<ext>
#   registry.sh debian <file.deb> [--check]    PUT <root>/debian/pool/<distribution>/<component>/upload, the file named
#                                              <package>_<version>_amd64.deb (distribution: options.debian_distribution,
#                                              else stable; component: options.debian_component, else main)
# --check only refuses a version that is already there (before the build); the file need not exist yet.
# <root> is PACKAGE_REGISTRY, else options.package_registry (Agent State's global setting package_registry): the owner's
# package root, https://<host>/api/packages/<owner>. Env: REGISTRY_USERNAME, REGISTRY_WRITE_TOKEN (never on a command line).
set -euo pipefail
kind="${1:-}"; file="${2:-}"; check="${3:-}"
opt() { printf '%s' "${CI_OPTIONS_JSON:-}" | jq -r --arg k "$1" '.[$k] // empty' 2>/dev/null || true; }
root="${PACKAGE_REGISTRY:-$(opt package_registry)}"; root="${root%/}"
[[ "${root}" =~ ^https://([^/[:space:]@]+)(/[^[:space:]@]*)?$ ]] || { echo "package_registry (https://<host>/api/packages/<owner>) is not set" >&2; exit 2; }
host="${BASH_REMATCH[1]}"
test -n "${REGISTRY_USERNAME:-}" && test -n "${REGISTRY_WRITE_TOKEN:-}" || { echo "REGISTRY_USERNAME and REGISTRY_WRITE_TOKEN are required" >&2; exit 2; }
base="$(basename "${file}")"
[[ "${base}" =~ ^([a-z0-9][a-z0-9.+-]*)_([0-9][A-Za-z0-9.+~-]*)_([A-Za-z0-9]+)\.[a-z]+$ ]] || { echo "release file must be <package>_<version>_<arch>.<ext>: ${base}" >&2; exit 2; }
package="${BASH_REMATCH[1]}"; version="${BASH_REMATCH[2]}"; arch="${BASH_REMATCH[3]}"
case "${kind}" in
  generic) here="${root}/generic/${package}/${version}/${base}"; put="${here}" ;;
  debian)
    test "${arch}" = amd64 || { echo "only amd64 Debian packages are released" >&2; exit 2; }
    pool="${root}/debian/pool/$(opt debian_distribution | grep . || echo stable)/$(opt debian_component | grep . || echo main)"
    here="${pool}/${package}/${version}/${arch}"; put="${pool}/upload" ;;
  *) echo "usage: registry.sh generic|debian <file> [--check]" >&2; exit 2 ;;
esac
work="$(mktemp -d)"; trap 'rm -rf "${work}"' EXIT
(umask 077 && printf 'machine %s\n  login %s\n  password %s\n' "${host}" "${REGISTRY_USERNAME}" "${REGISTRY_WRITE_TOKEN}" > "${work}/netrc")
code="$(curl -sS -o /dev/null -w '%{http_code}' --netrc-file "${work}/netrc" "${here}")"
case "${code}" in
  200) echo "${package} ${version} (${arch}) is already in the ${kind} registry: refused, never overwritten" >&2; exit 1 ;;
  404) ;;
  *) echo "the package registry answered ${code} for ${package} ${version}" >&2; exit 2 ;;
esac
if test "${check}" = --check; then echo "${package} ${version} (${arch}) is not in the ${kind} registry yet"; exit 0; fi
test -f "${file}" || { echo "no release file ${file}" >&2; exit 2; }
code="$(curl -sS -o "${work}/reply" -w '%{http_code}' --netrc-file "${work}/netrc" --upload-file "${file}" "${put}")"
case "${code}" in
  200|201) echo "pushed ${base} to the ${kind} registry" ;;
  409) echo "${package} ${version} (${arch}) is already in the ${kind} registry: refused, never overwritten" >&2; exit 1 ;;
  *) echo "the package registry refused ${base} (${code}): $(head -c 300 "${work}/reply")" >&2; exit 1 ;;
esac
