# Windows x64 build: pinned Rust + Cargo.lock, verified native runtimes, tests,
# portable ZIP and per-user Inno Setup preview. No Python runtime is included.
# Local builds never install the result unless -VerifyInstaller is explicitly set.
[CmdletBinding()]
param(
    [string]$SevenZip,
    [string]$Iscc,
    [switch]$SkipTests,
    [switch]$SkipInstaller,
    [switch]$VerifyInstaller
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
    throw 'Run this script on Windows with the Rust MSVC toolchain and Visual Studio C++ Build Tools.'
}
if ($VerifyInstaller -and $SkipInstaller) { throw '-VerifyInstaller cannot be combined with -SkipInstaller.' }
$repositoryRoot = $PSScriptRoot
$rustVersion = '1.100.1'
$targetTriple = 'x86_64-pc-windows-msvc'
$buildDirectory = Join-Path $repositoryRoot 'build/rust'
$logDirectory = Join-Path $buildDirectory 'logs'
$runtimeDirectory = Join-Path $buildDirectory 'runtime'
$stageDirectory = Join-Path $repositoryRoot 'dist-rust/N1cePDF'
$releaseDirectory = Join-Path $repositoryRoot 'release-rust'
New-Item -ItemType Directory -Force $buildDirectory, $logDirectory, $releaseDirectory | Out-Null
$cargo = (Get-Command cargo.exe -ErrorAction Stop).Source
$rustup = (Get-Command rustup.exe -ErrorAction Stop).Source

function Invoke-Checked([string]$Program, [string[]]$NativeArguments, [string]$LogName) {
    # PowerShell 5.1 represents native stderr as ErrorRecord; retain it in the log
    # while using the native exit code as the command's result.
    $previousPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        & $Program @NativeArguments 2>&1 | Tee-Object -FilePath (Join-Path $logDirectory $LogName)
        $nativeExitCode = $LASTEXITCODE
    } finally { $ErrorActionPreference = $previousPreference }
    if ($nativeExitCode -ne 0) { throw "$Program failed with exit code $nativeExitCode. See $LogName." }
}

function Copy-CrateLicenses([string]$Destination) {
    $metadataLines = & $cargo "+$rustVersion" metadata --locked --format-version 1 --filter-platform $targetTriple
    if ($LASTEXITCODE -ne 0) { throw 'Could not read locked Cargo dependency metadata.' }
    $metadata = ($metadataLines -join "`n") | ConvertFrom-Json
    $licenseRoot = Join-Path $Destination 'licenses/rust-crates'
    New-Item -ItemType Directory -Force $licenseRoot | Out-Null
    $inventory = @()
    foreach ($package in $metadata.packages) {
        if ($package.name -like 'n1ce-*') { continue }
        $packageRoot = Split-Path -Parent $package.manifest_path
        $packageTarget = Join-Path $licenseRoot "$($package.name)-$($package.version)"
        New-Item -ItemType Directory -Force $packageTarget | Out-Null
        $files = @(Get-ChildItem -LiteralPath $packageRoot -File | Where-Object {
            $_.Name -match '^(LICENSE|LICENCE|COPYING|COPYRIGHT|NOTICE|AUTHORS)([._-].*)?$'
        })
        foreach ($license in $files) { Copy-Item -LiteralPath $license.FullName -Destination $packageTarget -Force }
        foreach ($directory in @(Get-ChildItem -LiteralPath $packageRoot -Directory | Where-Object { $_.Name -match '^licenses?$' })) {
            Copy-Item -LiteralPath $directory.FullName -Destination $packageTarget -Recurse -Force
        }
        if ($package.license_file) {
            $declared = $package.license_file
            if (-not [IO.Path]::IsPathRooted($declared)) { $declared = Join-Path $packageRoot $declared }
            if (Test-Path -LiteralPath $declared -PathType Leaf) { Copy-Item -LiteralPath $declared -Destination $packageTarget -Force }
        }
        $inventory += [ordered]@{
            name = $package.name; version = $package.version
            license = $package.license; repository = $package.repository
        }
    }
    $inventory | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $Destination 'licenses/rust-dependencies.json') -Encoding UTF8
    $rustcPath = & $rustup which --toolchain $rustVersion rustc
    if ($LASTEXITCODE -eq 0) {
        $toolchainRoot = Split-Path -Parent (Split-Path -Parent $rustcPath)
        $rustNotices = Join-Path $toolchainRoot 'share/doc/rust'
        if (Test-Path -LiteralPath $rustNotices) {
            $rustTarget = Join-Path $Destination 'licenses/rust-standard-library'
            New-Item -ItemType Directory -Force $rustTarget | Out-Null
            Get-ChildItem -LiteralPath $rustNotices -File | Where-Object {
                $_.Name -match '^(LICENSE|COPYRIGHT)'
            } | Copy-Item -Destination $rustTarget -Force
        }
    }
}

$savedEnvironment = @{}
foreach ($name in @('RUSTFLAGS', 'N1CEPDF_PDFIUM', 'N1CEPDF_TESSERACT', 'TESSDATA_PREFIX')) {
    $savedEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}
Push-Location $repositoryRoot
try {
    if (-not (& $rustup toolchain list | Select-String -SimpleMatch "$rustVersion-")) {
        Invoke-Checked $rustup @('toolchain', 'install', $rustVersion, '--profile', 'minimal') 'rustup.log'
    }
    if ($targetTriple -notin @(& $rustup target list --installed --toolchain $rustVersion)) {
        Invoke-Checked $rustup @('target', 'add', '--toolchain', $rustVersion, $targetTriple) 'rust-target.log'
    }
    $metadataLines = & $cargo "+$rustVersion" metadata --no-deps --locked --format-version 1
    if ($LASTEXITCODE -ne 0) { throw 'Could not read workspace metadata.' }
    $metadata = ($metadataLines -join "`n") | ConvertFrom-Json
    $desktopPackage = @($metadata.packages | Where-Object { $_.name -eq 'n1ce-desktop' })
    if ($desktopPackage.Count -ne 1) { throw 'The workspace must contain exactly one n1ce-desktop package.' }
    $version = $desktopPackage[0].version
    if ($version -notmatch '^\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?$') { throw "Invalid package version: $version" }
    $numericVersion = (($version -split '-')[0] + '.0')

    # This is the script-owned generated runtime folder, not installed software.
    if (Test-Path -LiteralPath $runtimeDirectory) { Remove-Item -LiteralPath $runtimeDirectory -Recurse -Force }
    $runtimeArguments = @{
        OutputDirectory = $runtimeDirectory
        DownloadDirectory = (Join-Path $buildDirectory 'downloads')
    }
    if ($SevenZip) { $runtimeArguments.SevenZip = $SevenZip }
    & (Join-Path $repositoryRoot 'packaging/rust/prepare-runtime.ps1') @runtimeArguments
    $env:N1CEPDF_PDFIUM = Join-Path $runtimeDirectory 'pdfium/pdfium.dll'
    $env:N1CEPDF_TESSERACT = Join-Path $runtimeDirectory 'ocr/tesseract.exe'
    $env:TESSDATA_PREFIX = Join-Path $runtimeDirectory 'ocr/tessdata'
    Invoke-Checked $env:N1CEPDF_TESSERACT @('--version') 'tesseract-version.log'
    Invoke-Checked $env:N1CEPDF_TESSERACT @('--list-langs') 'tesseract-languages.log'
    # An explicit target keeps host proc-macros separate. The app statically
    # links the MSVC C runtime; PDFium's pinned binary imports Windows system DLLs.
    $env:RUSTFLAGS = (($savedEnvironment.RUSTFLAGS + ' -C target-feature=+crt-static').Trim())
    if (-not $SkipTests) {
        Invoke-Checked $cargo @("+$rustVersion", 'test', '--locked', '--workspace', '--target', $targetTriple) 'cargo-test.log'
    }
    Invoke-Checked $cargo @("+$rustVersion", 'build', '--locked', '--release', '--package', 'n1ce-desktop', '--bin', 'n1cepdf', '--target', $targetTriple) 'cargo-build.log'

    if (Test-Path -LiteralPath $stageDirectory) { Remove-Item -LiteralPath $stageDirectory -Recurse -Force }
    New-Item -ItemType Directory -Force $stageDirectory, (Join-Path $stageDirectory 'licenses/fonts') | Out-Null
    $builtExe = Join-Path $metadata.target_directory "$targetTriple/release/n1cepdf.exe"
    Copy-Item -LiteralPath $builtExe -Destination (Join-Path $stageDirectory "N1cePDF.exe")
    Copy-Item -LiteralPath $runtimeDirectory -Destination (Join-Path $stageDirectory 'runtime') -Recurse
    Copy-Item -LiteralPath (Join-Path $repositoryRoot 'assets/n1cepdf.ico') -Destination $stageDirectory
    Copy-Item -LiteralPath (Join-Path $repositoryRoot 'LICENSE') -Destination $stageDirectory
    Copy-Item -LiteralPath (Join-Path $repositoryRoot 'assets/fonts/LICENSE-DejaVu.txt') -Destination (Join-Path $stageDirectory 'licenses/fonts')
    Copy-Item -LiteralPath (Join-Path $repositoryRoot 'packaging/rust/THIRD_PARTY_NOTICES.md') -Destination $stageDirectory
    Copy-Item -LiteralPath (Join-Path $repositoryRoot 'packaging/rust/PORTABLE-README.txt') -Destination (Join-Path $stageDirectory 'README.txt')
    Copy-CrateLicenses $stageDirectory

    # Check discovery from the staged executable, not developer environment paths.
    Remove-Item Env:N1CEPDF_PDFIUM -ErrorAction SilentlyContinue
    Remove-Item Env:N1CEPDF_TESSERACT -ErrorAction SilentlyContinue
    Remove-Item Env:TESSDATA_PREFIX -ErrorAction SilentlyContinue
    $smokeDirectory = Join-Path $logDirectory 'portable-self-test'
    $smoke = Start-Process -FilePath (Join-Path $stageDirectory 'n1cepdf.exe') -ArgumentList @('--self-test', ('"{0}"' -f $smokeDirectory)) -PassThru -Wait
    if ($smoke.ExitCode -ne 0) { throw "Packaged application self-test failed with exit code $($smoke.ExitCode)." }
    $reportPath = Join-Path $smokeDirectory 'self-test.json'
    if (-not (Test-Path -LiteralPath $reportPath)) { throw 'Packaged self-test did not create its result report.' }
    $report = Get-Content -LiteralPath $reportPath -Raw | ConvertFrom-Json
    if ($report.status -notin @('ok', 'passed')) { throw "Packaged self-test reported $($report.status)." }

    $commit = & git rev-parse HEAD
    if ($LASTEXITCODE -ne 0) { $commit = 'unknown' }
    $worktreeDirty = @(& git -c core.filemode=false status --porcelain).Count -gt 0
    [ordered]@{
        version = $version; commit = $commit; rust = $rustVersion; target = $targetTriple
        worktree_dirty = $worktreeDirty
        built_at_utc = [DateTime]::UtcNow.ToString('o'); offline_ocr = $true
        tests_requested = (-not $SkipTests); packaged_self_test = $report.status
    } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $stageDirectory 'build-info.json') -Encoding UTF8
    $baseLength = $stageDirectory.TrimEnd('\', '/').Length + 1
    $stageChecksums = Join-Path $stageDirectory 'SHA256SUMS.txt'
    $stagedFiles = @(Get-ChildItem -LiteralPath $stageDirectory -Recurse -File | Where-Object {
        $_.FullName -ne $stageChecksums
    } | Sort-Object FullName)
    $stagedFiles | ForEach-Object {
        $relative = $_.FullName.Substring($baseLength).Replace('\', '/')
        '{0}  {1}' -f (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant(), $relative
    } | Set-Content -LiteralPath $stageChecksums -Encoding ASCII
    $portableZip = Join-Path $releaseDirectory "N1cePDF-$version-win-x64-portable.zip"
    Compress-Archive -LiteralPath $stageDirectory -DestinationPath $portableZip -Force

    $installerPath = $null
    if (-not $SkipInstaller) {
        if (-not $Iscc) {
            $isccCommand = Get-Command ISCC.exe -ErrorAction SilentlyContinue
            if ($isccCommand) { $Iscc = $isccCommand.Source }
            else {
                $candidate = Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6/ISCC.exe'
                if (Test-Path -LiteralPath $candidate) { $Iscc = $candidate }
            }
        }
        if (-not $Iscc -or -not (Test-Path -LiteralPath $Iscc)) { throw 'Inno Setup 6.3 or newer is required. Pass -Iscc or use -SkipInstaller.' }
        Invoke-Checked $Iscc @("/DAppVersion=$version", "/DNumericVersion=$numericVersion", "/DStageDir=$stageDirectory", "/DReleaseDir=$releaseDirectory", (Join-Path $repositoryRoot 'packaging/N1cePDF.iss')) 'inno-setup.log'
        $installerPath = Join-Path $releaseDirectory "N1cePDF-Setup-$version-win-x64.exe"
        if (-not (Test-Path -LiteralPath $installerPath)) { throw 'Inno Setup did not produce the expected installer.' }
        if ($VerifyInstaller) {
            & (Join-Path $repositoryRoot 'packaging/rust/test-installer.ps1') -Installer $installerPath -LogDirectory (Join-Path $logDirectory 'installer')
        }
    }
    $artifacts = @($portableZip)
    if ($installerPath) { $artifacts += $installerPath }
    $artifacts | ForEach-Object {
        '{0}  {1}' -f (Get-FileHash -LiteralPath $_ -Algorithm SHA256).Hash.ToLowerInvariant(), (Split-Path -Leaf $_)
    } | Set-Content -LiteralPath (Join-Path $releaseDirectory 'SHA256SUMS.txt') -Encoding ASCII
    Write-Host "Portable: $portableZip"
    if ($installerPath) { Write-Host "Installer: $installerPath" }
    Write-Host "Logs: $logDirectory"
} finally {
    foreach ($name in $savedEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($name, $savedEnvironment[$name], 'Process')
    }
    Pop-Location
}
