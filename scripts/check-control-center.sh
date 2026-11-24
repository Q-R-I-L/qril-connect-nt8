#!/usr/bin/env bash
# Compile-check the Windows control centre on whatever host is at hand.
#
# The interesting part is `EnableWindowsTargeting`: with it, .NET SDK 8 restores the Windows
# desktop reference packs and runs the XAML markup compiler on Linux, so a typo in a resource key
# fails here instead of on the trading host. It cannot *run* the app — that needs Windows.
#
# Usage: scripts/check-control-center.sh
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PATH="${HOME}/.dotnet:${PATH}"
export DOTNET_NOLOGO=1
export DOTNET_CLI_TELEMETRY_OPTOUT=1
export DOTNET_CLI_HOME="${DOTNET_CLI_HOME:-/tmp/dotnethome}"

if ! command -v dotnet >/dev/null 2>&1; then
  echo "no dotnet on PATH (looked in \$HOME/.dotnet too)" >&2
  exit 1
fi

echo "dotnet $(dotnet --version) on $(uname -s)"

dotnet build "${REPO}/apps/control-center/QRIL.Connect.DesignSystem/QRIL.Connect.DesignSystem.csproj" -v q --nologo
dotnet build "${REPO}/apps/control-center/QRIL.Connect.Desktop/QRIL.Connect.Desktop.csproj" -v q --nologo

# The generated dictionaries must match the tokens — a build with stale colours is a green build
# that renders the old design.
python3 "${REPO}/design/tools/gen_theme.py" --check

echo "control centre: compiled, theme in sync"
