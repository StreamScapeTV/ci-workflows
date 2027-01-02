#!/usr/bin/env bash
# Sourced by the stages that start Gradle: the project's Java (options.java_version, else 25, as the workflows set up on a
# GitHub runner). Flutter gives Gradle the Java of the machine's own Flutter setting; Gradle's option wins over it (CW#1359).
# Without the options of a job (a walk's lab) the project's Java is not known: the machine's own stays.
# JAVA_FOLDERS: where a machine keeps its Javas (tests name their own).
test -n "${CI_OPTIONS_JSON:-}" || return 0
java_wanted="$(jq -r '.java_version // 25' 2>/dev/null <<<"${CI_OPTIONS_JSON}" || true)"
java_wanted="${java_wanted:-25}"
java_found=""
for java_home in "${JAVA_HOME:-}" ${JAVA_FOLDERS:-/opt/homebrew/opt/openjdk@"${java_wanted}"/libexec/openjdk.jdk/Contents/Home \
  /Library/Java/JavaVirtualMachines/*/Contents/Home "${HOME:-}"/Library/Java/JavaVirtualMachines/*/Contents/Home /usr/lib/jvm/*}; do
  # The release file of a Java names its version: JAVA_VERSION="25.0.5", Java 8 "1.8.0_4". One without javac cannot build.
  if test -x "${java_home}/bin/javac" && grep -qsE "^JAVA_VERSION=\"(1\.)?${java_wanted}[.\"]" "${java_home}/release"; then java_found="${java_home}"; break; fi
done
if test -n "${java_found}"; then
  export JAVA_HOME="${java_found}" GRADLE_OPTS="${GRADLE_OPTS:+${GRADLE_OPTS} }-Dorg.gradle.java.home=${java_found}"
else
  echo "Java ${java_wanted} is not on this machine: Gradle runs on the machine's own Java"
fi
