# Tests the test harness only. Does not launch Setup or an uninstaller.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$results = @()
foreach ($script in 'packaging/verify-installer.ps1', 'packaging/installer-test.ps1') {
    # Deliberately omit the authorization flag. Capture child output without
    # treating the expected nonzero exit as a PowerShell terminating error.
    $savedPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $output = & powershell -NoProfile -ExecutionPolicy Bypass -File $script -Installer release/N1cePDF-Setup-1.1.0.exe 2>&1
        $code = $LASTEXITCODE
    } finally { $ErrorActionPreference = $savedPreference }
    $matched = ([string]($output -join "`n")) -match 'Explicit authorization required'
    if ($code -eq 0 -or -not $matched) { throw "Authorization guard failed: $script" }
    $results += @{ Script=$script; ExitCode=$code; AuthorizationGuardPassed=$matched }
}
. (Join-Path $PSScriptRoot 'installer-test-preflight.ps1')
$fixture = Join-Path $root ('build/preflight-fixture-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path (Join-Path $fixture 'Programs/N1cePDF') -Force | Out-Null
$savedLocal = $env:LOCALAPPDATA
$blocked = $false
try {
    $env:LOCALAPPDATA = $fixture
    try { Assert-N1cePDFTestIsolation }
    catch {
        if ($_.Exception.Message.Contains($fixture)) { $blocked=$true }
        else { throw }
    }
} finally { $env:LOCALAPPDATA=$savedLocal }
if (-not $blocked) { throw 'Existing installation directory guard failed' }
$results += @{ FixtureDirectory=$fixture; ExistingDirectoryGuardPassed=$blocked }
$results | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath 'release/installer-safety-checks.json' -Encoding UTF8
$results | ConvertTo-Json -Depth 4
