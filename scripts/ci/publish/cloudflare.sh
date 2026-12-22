#!/usr/bin/env bash
# Deploy the Flutter web build (build/web) to the project's Cloudflare Pages or Workers project with Wrangler, straight from
# the job (never a repository integration), and never a version that is already deployed:
#   a Pages project:   wrangler pages deploy, commit message "release <version>", on the project's production branch
#   a Workers project: wrangler deploy with build/web as static assets, version tag <version> (the project's own
#                      wrangler.toml/.json/.jsonc when it has one)
# cloudflare.sh --check only refuses a deployed version (before the build). Settings: CLOUDFLARE_PROJECT, else
# options.cloudflare_project, and CLOUDFLARE_DOMAIN, else options.cloudflare_domain (Agent State's project settings; web is
# released only with both). Env: CLOUDFLARE_API_TOKEN, CLOUDFLARE_ACCOUNT_ID, CI_VERSION.
set -euo pipefail
opt() { printf '%s' "${CI_OPTIONS_JSON:-}" | jq -r --arg k "$1" '.[$k] // empty' 2>/dev/null || true; }
project="${CLOUDFLARE_PROJECT:-$(opt cloudflare_project)}"; domain="${CLOUDFLARE_DOMAIN:-$(opt cloudflare_domain)}"
test -n "${project}" && test -n "${domain}" || { echo "web is released only with cloudflare_project and cloudflare_domain" >&2; exit 2; }
test -n "${CLOUDFLARE_API_TOKEN:-}" && test -n "${CLOUDFLARE_ACCOUNT_ID:-}" || { echo "CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID are required" >&2; exit 2; }
test -n "${CI_VERSION:-}" || { echo "options.version is required for a release" >&2; exit 2; }
work="$(mktemp -d)"; trap 'rm -rf "${work}"' EXIT
(umask 077 && printf 'Authorization: Bearer %s\n' "${CLOUDFLARE_API_TOKEN}" > "${work}/auth")
# get <path>: the reply body into work/reply, the HTTP code on stdout
get() { curl -sS -o "${work}/reply" -w '%{http_code}' -H @"${work}/auth" "https://api.cloudflare.com/client/v4/accounts/${CLOUDFLARE_ACCOUNT_ID}/$1"; }
message="release ${CI_VERSION}"
case "$(get "pages/projects/${project}")" in
  200) type=pages; branch="$(jq -r '.result.production_branch // "main"' "${work}/reply")"
       list="pages/projects/${project}/deployments?env=production&per_page=25"
       seen='any(.result[]?; .deployment_trigger.metadata.commit_message == $m)'; count='.result | length'; full=25 ;;
  404) type=workers
       list="workers/scripts/${project}/versions?per_page=100"
       seen='any((.result.items // .result // [])[]?; .annotations["workers/tag"] == $v)'; count='(.result.items // .result // []) | length'; full=100 ;;
  *) echo "Cloudflare did not answer for the Pages project ${project}: $(head -c 300 "${work}/reply")" >&2; exit 2 ;;
esac
for page in $(seq 1 40); do
  code="$(get "${list}&page=${page}")"
  test "${code}" = 404 && break
  test "${code}" = 200 || { echo "Cloudflare answered ${code} for the deployments of ${project}" >&2; exit 2; }
  if jq -e --arg m "${message}" --arg v "${CI_VERSION}" "${seen}" "${work}/reply" >/dev/null; then
    echo "${project} already has version ${CI_VERSION} (${type}): refused, never deployed again" >&2; exit 1
  fi
  test "$(jq "${count}" "${work}/reply")" -ge "${full}" || break
done
if test "${1:-}" = --check; then echo "${project} does not have version ${CI_VERSION} yet (${type})"; exit 0; fi
test -d build/web || { echo "no build/web: run flutter build web first" >&2; exit 2; }
if test "${type}" = pages; then
  npx --yes wrangler@4 pages deploy build/web --project-name "${project}" --branch "${branch}" \
    --commit-hash "$(git rev-parse HEAD)" --commit-message "${message}" --commit-dirty=true
elif test -f wrangler.toml || test -f wrangler.json || test -f wrangler.jsonc; then
  npx --yes wrangler@4 deploy --tag "${CI_VERSION}" --message "${message}"
else
  npx --yes wrangler@4 deploy --name "${project}" --assets build/web --compatibility-date 2026-12-01 \
    --tag "${CI_VERSION}" --message "${message}"
fi
curl -fsS -o /dev/null --retry 6 --retry-delay 10 --retry-all-errors "https://${domain}/"
echo "deployed ${project} ${CI_VERSION} (${type}); https://${domain}/ answers"
