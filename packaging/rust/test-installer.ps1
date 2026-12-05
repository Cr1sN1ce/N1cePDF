# Explicit CI-only/isolated-account acceptance test. Never invoked by a normal
# local build. Refuses to run when this preview is already registered for the user.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Installer,
    [Parameter(Mandatory = $true)][string]$LogDirectory
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) { throw 'Installer verification requires Windows.' }
if (-not (Test-Path -LiteralPath $Installer -PathType Leaf)) { throw "Installer not found: $Installer" }
$Installer = (Resolve-Path -LiteralPath $Installer).Path
$LogDirectory = [IO.Path]::GetFullPath($LogDirectory)
$uninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{3E983C7B-1C2B-4696-A13F-681990B47E5C}_is1'
if (Test-Path -LiteralPath $uninstallKey) {
    throw 'N1cePDF 2 Preview is already installed for this account. Use an isolated test account or CI runner.'
}
New-Item -ItemType Directory -Force $LogDirectory | Out-Null
$testRoot = Join-Path ([IO.Path]::GetTempPath()) ('N1cePDF-2Preview-install-test-' + [Guid]::NewGuid().ToString('N'))
$installation = Join-Path $testRoot 'application'
$smokeDirectory = Join-Path $LogDirectory 'installed-self-test'
New-Item -ItemType Directory -Force $testRoot | Out-Null
$uninstalled = $false
try {
    $arguments = @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/SP-', '/TASKS=""',
        ('/DIR="{0}"' -f $installation), ('/LOG="{0}"' -f (Join-Path $LogDirectory 'install.log')))
    $process = Start-Process -FilePath $Installer -ArgumentList $arguments -Wait -PassThru
    if ($process.ExitCode -ne 0) { throw "Installer failed with exit code $($process.ExitCode)." }
    $executable = Join-Path $installation 'n1cepdf.exe'
    foreach ($relative in @('n1cepdf.exe', 'runtime/pdfium/pdfium.dll', 'runtime/ocr/tesseract.exe',
        'runtime/ocr/tessdata/eng.traineddata', 'runtime/ocr/tessdata/rus.traineddata', 'runtime/ocr/tessdata/ron.traineddata')) {
        if (-not (Test-Path -LiteralPath (Join-Path $installation $relative) -PathType Leaf)) {
            throw "Installed package is missing $relative"
        }
    }
    $process = Start-Process -FilePath $executable -ArgumentList @('--self-test', ('"{0}"' -f $smokeDirectory)) -Wait -PassThru
    if ($process.ExitCode -ne 0) { throw "Installed application self-test failed: $($process.ExitCode)." }
    $report = Get-Content -LiteralPath (Join-Path $smokeDirectory 'self-test.json') -Raw | ConvertFrom-Json
    if ($report.status -notin @('ok', 'passed')) { throw 'Installed application self-test reported failure.' }
    $uninstaller = Join-Path $installation 'unins000.exe'
    $process = Start-Process -FilePath $uninstaller -ArgumentList @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART',
        ('/LOG="{0}"' -f (Join-Path $LogDirectory 'uninstall.log'))) -Wait -PassThru
    if ($process.ExitCode -ne 0) { throw "Uninstaller failed with exit code $($process.ExitCode)." }
    if ((Test-Path -LiteralPath $executable) -or (Test-Path -LiteralPath $uninstallKey)) {
        throw 'Uninstall left the application executable or preview registration behind.'
    }
    $uninstalled = $true
    [ordered]@{ status = 'passed'; installed_self_test = $report.status; uninstall = 'passed' } |
        ConvertTo-Json | Set-Content -LiteralPath (Join-Path $LogDirectory 'installer-test.json') -Encoding UTF8
} finally {
    if ($uninstalled) { Remove-Item -LiteralPath $testRoot -Recurse -Force -ErrorAction SilentlyContinue }
    else { Write-Warning "Installer test did not finish. Isolated files retained at $testRoot; see $LogDirectory." }
}
