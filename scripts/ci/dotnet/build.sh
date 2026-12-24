#!/usr/bin/env bash
# .NET build.
set -euo pipefail
. "$(dirname "$0")/../report-common.sh"
# One SARIF log of the C# compiler per project and framework. It is set through the environment, so a project's own ErrorLog or
# targets file wins (and then there is no report of it).
cat > "${report_dir}/errorlog.targets" <<XML
<Project>
  <PropertyGroup Condition="'\$(ErrorLog)' == ''">
    <ErrorLog>${report_dir}/\$(MSBuildProjectName)-\$(TargetFramework).sarif,version=2.1</ErrorLog>
  </PropertyGroup>
</Project>
XML
run_tool env "CustomAfterMicrosoftCommonTargets=${report_dir}/errorlog.targets" dotnet build -c Release
files=()
for file in "${report_dir}"/*.sarif; do if test -f "${file}"; then files+=("${file}"); fi; done
report sarif ${files[@]+"${files[@]}"} --tool dotnet-build
exit "${tool_code}"
