# Publish the Windows control centre. Run on Windows: this is the only platform that can produce
# (and run) the binary. On Linux use ../../scripts/check-control-center.sh, which only compiles.
#
#   pwsh apps\control-center\build.ps1 -Runtime win-x64
#   pwsh apps\control-center\build.ps1 -Runtime win-x64 -SelfContained
#
# ASCII only, on purpose: PowerShell 5.1 reads a file without BOM as ANSI and an umlaut breaks
# the script mid-parse (see the windows-host skill).

param(
    [string]$Runtime = "win-x64",
    [switch]$SelfContained
)

$ErrorActionPreference = "Stop"

$repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$project = Join-Path $PSScriptRoot "QRIL.Connect.Desktop\QRIL.Connect.Desktop.csproj"
$output = Join-Path $repo "dist\control-center"

if (-not (Get-Command dotnet -ErrorAction SilentlyContinue)) {
    Write-Error "dotnet is not on PATH"
    exit 1
}

$buildArgs = @(
    "publish", $project,
    "-c", "Release",
    "-r", $Runtime,
    "-o", $output,
    "-p:DebugType=None",
    "-p:DebugSymbols=false"
)

if ($SelfContained) {
    $buildArgs += "--self-contained"
    $buildArgs += "true"
}
else {
    $buildArgs += "--self-contained"
    $buildArgs += "false"
}

& dotnet @buildArgs
if ($LASTEXITCODE -ne 0) {
    Write-Error "dotnet publish failed with exit code $LASTEXITCODE"
    exit $LASTEXITCODE
}

# The exit code is a claim; the artifact is the proof.
$exe = Join-Path $output "QRIL.Connect.Desktop.exe"
if (-not (Test-Path $exe)) {
    Write-Error "publish reported success but $exe does not exist"
    exit 1
}

$info = Get-Item $exe
Write-Host ("published {0} ({1:N0} bytes, {2})" -f $info.FullName, $info.Length, $info.LastWriteTime)
Write-Host "The app needs a running agent: qrconnect agent"
