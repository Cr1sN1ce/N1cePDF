<#
.SYNOPSIS
  Optional end-to-end installer test: silent per-user install into a custom folder with both shortcuts,
  verify files/shortcuts, run the packaged smoke test against the INSTALLED copy, silent uninstall, verify removal.
.NOTES
  Installs and removes N1cePDF for the current user only (/CURRENTUSER). Run on a Windows machine.
  It checks the installer mechanics; the interactive wizard pages still need the manual checklist
  (docs\release-checklist.md).
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Installer,
    # Spaces, parentheses and Cyrillic letters (built from code points so this file stays pure ASCII).
    [string]$InstallDir = (Join-Path $env:TEMP ('N1cePDF Install Test (' + [string]::new([char[]](0x0442, 0x0435, 0x0441, 0x0442)) + ')')),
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
$Installer = (Resolve-Path -LiteralPath $Installer).Path
$InstallDir = [IO.Path]::GetFullPath($InstallDir)
$tempRoot = [IO.Path]::GetFullPath($env:TEMP).TrimEnd('\') + '\'
if (-not $InstallDir.StartsWith($tempRoot, [StringComparison]::OrdinalIgnoreCase)) { throw 'InstallDir must be within the test TEMP directory.' }
if (Test-Path -LiteralPath $InstallDir) { throw 'InstallDir already exists; select a new test directory.' }
$log = Join-Path $env:TEMP 'n1cepdf-install-test.log'
$desktopLnk = Join-Path ([Environment]::GetFolderPath('Desktop')) 'N1cePDF.lnk'
$startLnk = Join-Path ([Environment]::GetFolderPath('Programs')) 'N1cePDF.lnk'
$doc = Join-Path $env:TEMP 'n1cepdf-user-document.pdf'
$problems = New-Object System.Collections.Generic.List[string]
function Check($cond, $msg) { if ($cond) { Write-Host "ok   $msg" } else { Write-Host "FAIL $msg" -ForegroundColor Red; $problems.Add($msg) } }
function Association-State {
    $path = 'HKCU:\Software\Classes\N1cePDF.Document'
    if (-not (Test-Path $path)) { return 'absent' }
    $paths = @($path) + @(Get-ChildItem $path -Recurse | ForEach-Object PSPath | Sort-Object)
    return (($paths | ForEach-Object {
        Get-ItemProperty $_ | Select-Object -Property * -ExcludeProperty PSPath,PSParentPath,PSChildName,PSDrive,PSProvider | ConvertTo-Json -Compress
    }) -join "`n")
}
$associationBefore = Association-State

# WScript.Shell uses the ANSI shell-link interface and can return '?' for
# Cyrillic paths. Read the actual shortcut using IShellLinkW instead.
Add-Type -TypeDefinition @'
using System;
using System.Text;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
[ComImport, Guid("000214F9-0000-0000-C000-000000000046"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IN1ceShellLinkW {
    void GetPath([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder path, int count, IntPtr data, uint flags);
}
public static class N1ceShortcut {
    public static string Target(string path) {
        object link = Activator.CreateInstance(Type.GetTypeFromCLSID(new Guid("00021401-0000-0000-C000-000000000046")));
        try {
            ((IPersistFile)link).Load(path, 0);
            var result = new StringBuilder(32768);
            ((IN1ceShellLinkW)link).GetPath(result, result.Capacity, IntPtr.Zero, 0);
            return result.ToString();
        } finally { Marshal.FinalReleaseComObject(link); }
    }
}
'@

if (Test-Path -LiteralPath (Join-Path $InstallDir 'N1cePDF.exe')) { throw "$InstallDir already contains an installation; choose another -InstallDir." }
Set-Content -LiteralPath $doc -Value '%PDF-1.4 user document that must survive uninstall' -Encoding ASCII
$documentHash = (Get-FileHash -LiteralPath $doc -Algorithm SHA256).Hash

# --- install ---------------------------------------------------------------------------------------------
$inst = Start-Process -FilePath $Installer -WindowStyle Hidden -Wait -PassThru -ArgumentList @(
    '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/CURRENTUSER',
    ('/DIR="' + $InstallDir + '"'), '/TASKS="desktopicon,startmenuicon"', ('/LOG="' + $log + '"'))
Check ($inst.ExitCode -eq 0) "installer exit code 0 (got $($inst.ExitCode); log: $log)"
$exe = Join-Path $InstallDir 'N1cePDF.exe'
Check (Test-Path -LiteralPath $exe) "N1cePDF.exe installed in custom folder"
Check (Test-Path -LiteralPath (Join-Path $InstallDir 'unins000.exe')) "uninstaller present"
Check (Test-Path -LiteralPath $desktopLnk) "desktop shortcut created"
Check (Test-Path -LiteralPath $startLnk) "Start Menu shortcut created"
Check ((Association-State) -eq $associationBefore) "existing file association preserved without the task"
if (Test-Path -LiteralPath $desktopLnk) {
    $target = [N1ceShortcut]::Target($desktopLnk)
    Check ($target -eq $exe) "desktop shortcut points to the installed exe"
}

# --- run the packaged self-test against the installed copy ------------------------------------------------
& (Join-Path $PSScriptRoot 'smoke-test.ps1') -ExeDir $InstallDir -ReportPath (Join-Path $env:TEMP 'installed-selftest.json')
Check ($LASTEXITCODE -eq 0) "smoke test of installed copy"

# --- uninstall ---------------------------------------------------------------------------------------------
$un = Join-Path $InstallDir 'unins000.exe'
if (Test-Path -LiteralPath $un) {
    $uninstallLog = Join-Path $env:TEMP 'n1cepdf-uninstall-test.log'
    $uninstall = Start-Process -FilePath $un -WindowStyle Hidden -PassThru -ArgumentList @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', ('/LOG="' + $uninstallLog + '"'))
    $null = $uninstall.Handle
    if (-not $uninstall.WaitForExit(90000)) { throw 'Uninstaller timed out; test files and logs retained.' }
    Check ($uninstall.ExitCode -eq 0) "uninstaller exit code 0 (got $($uninstall.ExitCode))"
    $deadline = (Get-Date).AddSeconds(90)           # the uninstaller re-launches itself from %TEMP%; wait for removal
    while ((Test-Path -LiteralPath $exe) -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 500 }
}
Check (-not (Test-Path -LiteralPath $exe)) "N1cePDF.exe removed by uninstall"
Check (-not (Test-Path -LiteralPath $desktopLnk)) "desktop shortcut removed"
Check (-not (Test-Path -LiteralPath $startLnk)) "Start Menu shortcut removed"
Check (Test-Path -LiteralPath $doc) "user PDF document untouched"
if (Test-Path -LiteralPath $doc) { Check ((Get-FileHash -LiteralPath $doc -Algorithm SHA256).Hash -eq $documentHash) "test document contents unchanged" }
Check ((Association-State) -eq $associationBefore) "existing file association preserved after uninstall"
# Retain test documents, remaining files and uninstall logs as evidence. Never
# recursively delete the install directory: it may contain user-created PDFs.

if ($problems.Count -gt 0) { Write-Host "INSTALLER TEST FAILED: $($problems.Count) problem(s)" -ForegroundColor Red; exit 1 }
Write-Host "INSTALLER TEST PASSED" -ForegroundColor Green
exit 0
