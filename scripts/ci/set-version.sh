#!/usr/bin/env bash
# Stamp release version X.Y.Z (and build number N, if given) into the project in the current directory
# (prepare-release.yml; agent-client can run it locally the same way). Env: CI_VERSION, CI_BUILD_NUMBER, CI_KIND.
# A project's own .ci/set-version.sh wins (called as: .ci/set-version.sh --version X.Y.Z --build-number N, N 0 for a plain
# SemVer project, as the project scripts written for the earlier central preparation expect).
# Otherwise the standard place of the kind (CI_KIND, else detected from the files). Nothing to stamp is fine.
set -Eeuo pipefail
version="${CI_VERSION:?CI_VERSION is required}"
build="${CI_BUILD_NUMBER:-}"
kind="${CI_KIND:-}"
[[ "${version}" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "set-version: version must be X.Y.Z" >&2; exit 2; }
[[ -z "${build}" || "${build}" =~ ^[0-9]+$ ]] || { echo "set-version: build number must be digits" >&2; exit 2; }

if [[ -f .ci/set-version.sh ]]; then
  echo "set-version: running the project's .ci/set-version.sh"
  exec bash .ci/set-version.sh --version "${version}" --build-number "${build:-0}"
fi

if [[ -z "${kind}" ]]; then
  if [[ -f pubspec.yaml ]]; then kind=flutter
  elif compgen -G '*.xcodeproj' > /dev/null; then kind=xcode
  elif [[ -f Package.swift ]]; then kind=swiftpm
  elif [[ -f gradle.properties || -f build.gradle || -f build.gradle.kts || -f settings.gradle.kts ]]; then kind=gradle
  elif [[ -f package.json ]]; then kind=node
  elif [[ -f pyproject.toml ]]; then kind=python
  fi
fi

# Replace the first line matching $2 in file $1 with $3, or append $3 if $4 = append and nothing matched.
replace_line() {
  local file="$1" pattern="$2" line="$3" mode="${4:-}" tmp
  tmp="$(mktemp)"
  if LINE="${line}" awk -v re="${pattern}" 'BEGIN{done=0} !done && $0 ~ re {print ENVIRON["LINE"]; done=1; next} {print} END{exit done ? 0 : 3}' "${file}" > "${tmp}"; then
    cat "${tmp}" > "${file}"
  elif [[ "${mode}" == append ]]; then
    [[ -s "${file}" && -n "$(tail -c1 "${file}")" ]] && echo >> "${file}"
    echo "${line}" >> "${file}"
  fi
  rm -f "${tmp}"
}

case "${kind}" in
  flutter)
    current="$(sed -n 's/^version:[[:space:]]*//p' pubspec.yaml | head -1)"
    keep="${current#*+}"; [[ "${current}" == *+* ]] || keep=""
    number="${build:-${keep}}"
    replace_line pubspec.yaml '^version:' "version: ${version}${number:++${number}}" append
    ;;
  node)
    tmp="$(mktemp)"
    VERSION="${version}" node -e 'const fs=require("fs");const p=JSON.parse(fs.readFileSync("package.json","utf8"));p.version=process.env.VERSION;process.stdout.write(JSON.stringify(p,null,2)+"\n")' > "${tmp}"
    cat "${tmp}" > package.json && rm -f "${tmp}"
    ;;
  python)
    # The version line of [project] or [tool.poetry]; a dynamic version is left to the VERSION file or the project.
    tmp="$(mktemp)"
    VERSION="${version}" awk '
      /^\[/ { in_table = ($0 == "[project]" || $0 == "[tool.poetry]") }
      in_table && /^version[[:space:]]*=/ { print "version = \"" ENVIRON["VERSION"] "\""; next }
      { print }' pyproject.toml > "${tmp}"
    cat "${tmp}" > pyproject.toml && rm -f "${tmp}"
    ;;
  gradle)
    touch gradle.properties
    replace_line gradle.properties '^versionName[[:space:]]*=' "versionName=${version}" append
    [[ -z "${build}" ]] || replace_line gradle.properties '^versionCode[[:space:]]*=' "versionCode=${build}" append
    ;;
  xcode)
    agvtool new-marketing-version "${version}"
    [[ -z "${build}" ]] || agvtool new-version -all "${build}"
    ;;
esac

# A VERSION file carries the plain version whatever the kind (swiftpm, dotnet and others keep it there).
[[ ! -f VERSION ]] || echo "${version}" > VERSION
echo "set-version: ${version}${build:+ (build ${build})} for kind ${kind:-none}"
