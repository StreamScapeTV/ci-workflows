#!/usr/bin/env bash
# The amd64 Debian package of the Flutter Linux release bundle (build/linux/x64/release/bundle), installed under /opt/<name>
# with /usr/bin/<name> starting it. Usage: package-deb.sh <name> <output .deb>; the version is CI_VERSION. Not a stage.
set -euo pipefail
name="$1"; root="$(mktemp -d)"; trap 'rm -rf "${root}"' EXIT; bundle=build/linux/x64/release/bundle
mkdir -p "${root}/DEBIAN" "${root}/opt/${name}" "${root}/usr/bin" && chmod -R u+rwX,go+rX,go-w "${root}" && cp -R "${bundle}/." "${root}/opt/${name}/"
exe="$(find "${bundle}" -maxdepth 1 -type f -perm -u+x | head -n 1)"; test -n "${exe}" || { echo "no executable in ${bundle}" >&2; exit 2; }
ln -s "/opt/${name}/$(basename "${exe}")" "${root}/usr/bin/${name}"
printf 'Package: %s\nVersion: %s\nArchitecture: amd64\nMaintainer: %s\nDepends: libgtk-3-0\nDescription: %s\n' "${name}" "${CI_VERSION}" "${name}" "${name}" > "${root}/DEBIAN/control"
dpkg-deb --root-owner-group --build "${root}" "$2"
