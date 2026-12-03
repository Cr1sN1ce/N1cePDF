# Test only on a clean disposable Windows account/VM. Never try to isolate the
# release AppId by backing up and restoring an existing install's registry key.
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$Installer,
    [switch]$PreflightOnly,
    [switch]$AllowInstallAndUninstall
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'installer-test-preflight.ps1')
if ($PreflightOnly) {
    Assert-N1cePDFTestIsolation
    Write-Host 'Read-only preflight passed. No installation or uninstallation performed.'
    exit 0
}
if (-not $AllowInstallAndUninstall) { throw 'Explicit authorization required: pass -AllowInstallAndUninstall only after the user approves installation and removal of the disposable test copy.' }
Assert-N1cePDFTestIsolation
$root = Split-Path -Parent $PSScriptRoot
$work = Join-Path $root ('build/installer-test-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $work | Out-Null
$savedTemp=$env:TEMP; $savedTmp=$env:TMP
$code = 1
try {
    $env:TEMP=$work; $env:TMP=$work
    $customName = 'N1cePDF custom (' + [string]::new([char[]](0x0442,0x0435,0x0441,0x0442,0x20,0x021a,0x0061,0x0072,0x0103)) + ')'
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'installer-test.ps1') -Installer $Installer -InstallDir (Join-Path $work $customName) -AllowInstallAndUninstall
    $code=$LASTEXITCODE
    if (Test-Path -LiteralPath (Join-Path $work 'installed-selftest.json')) {
        Copy-Item -LiteralPath (Join-Path $work 'installed-selftest.json') -Destination (Join-Path $root 'release/installed-selftest.json') -Force
    }
} finally {
    $env:TEMP=$savedTemp; $env:TMP=$savedTmp
}
if ($code -ne 0) { throw "Installer test failed ($code); evidence retained in $work" }
Write-Host "Disposable installation tested; evidence retained in $work"
exit 0
