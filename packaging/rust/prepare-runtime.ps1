# Fetch pinned Windows runtime assets. Extracts the OCR installer as an archive;
# it never executes that installer or changes system PATH/registry settings.
[CmdletBinding()]
param(
    [string]$OutputDirectory,
    [string]$DownloadDirectory,
    [string]$SevenZip,
    [switch]$WithoutOcr
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$repositoryRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../..'))
if (-not $OutputDirectory) { $OutputDirectory = Join-Path $repositoryRoot 'build/rust/runtime' }
if (-not $DownloadDirectory) { $DownloadDirectory = Join-Path $repositoryRoot 'build/rust/downloads' }
$OutputDirectory = [IO.Path]::GetFullPath($OutputDirectory)
$DownloadDirectory = [IO.Path]::GetFullPath($DownloadDirectory)
New-Item -ItemType Directory -Force $OutputDirectory, $DownloadDirectory | Out-Null

function Get-VerifiedDownload([string]$Url, [string]$FileName, [string]$Sha256) {
    $destination = Join-Path $DownloadDirectory $FileName
    if (Test-Path -LiteralPath $destination) {
        if ((Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash -ne $Sha256) {
            throw "Cached download checksum mismatch: $destination. Remove this file and retry."
        }
        return $destination
    }
    $pending = "$destination.$([Guid]::NewGuid().ToString('N')).part"
    try {
        Write-Host "Downloading $FileName"
        Invoke-WebRequest -Uri $Url -OutFile $pending -UseBasicParsing
        if ((Get-FileHash -LiteralPath $pending -Algorithm SHA256).Hash -ne $Sha256) {
            throw "SHA256 mismatch for $FileName; the download will not be used."
        }
        Move-Item -LiteralPath $pending -Destination $destination
    } finally {
        if (Test-Path -LiteralPath $pending) { Remove-Item -LiteralPath $pending -Force }
    }
    return $destination
}

$pdfiumUrl = 'https://github.com/bblanchon/pdfium-binaries/releases/download/chromium/8193/pdfium-win-x64.tgz'
$pdfiumHash = '7af887b8d1644395b5b2f536c67e58c8901e6cd5d3ae78b6d1aa94e6cb92017f'
$pdfiumArchive = Get-VerifiedDownload $pdfiumUrl 'pdfium-chromium-8193-win-x64.tgz' $pdfiumHash
$pdfiumExtract = Join-Path $DownloadDirectory ('pdfium-extract-' + [Guid]::NewGuid().ToString('N'))
$pdfiumTarget = Join-Path $OutputDirectory 'pdfium'
New-Item -ItemType Directory -Force $pdfiumExtract, $pdfiumTarget | Out-Null
try {
    & tar.exe -xzf $pdfiumArchive -C $pdfiumExtract
    if ($LASTEXITCODE -ne 0) { throw 'PDFium archive extraction failed.' }
    Copy-Item -LiteralPath (Join-Path $pdfiumExtract 'bin/pdfium.dll') -Destination $pdfiumTarget -Force
    Copy-Item -LiteralPath (Join-Path $pdfiumExtract 'LICENSE') -Destination $pdfiumTarget -Force
    Copy-Item -LiteralPath (Join-Path $pdfiumExtract 'VERSION') -Destination $pdfiumTarget -Force
    Copy-Item -LiteralPath (Join-Path $pdfiumExtract 'licenses') -Destination $pdfiumTarget -Recurse -Force
} finally {
    Remove-Item -LiteralPath $pdfiumExtract -Recurse -Force
}

$manifest = [ordered]@{
    architecture = 'windows-x86_64'
    pdfium = [ordered]@{ version = 'chromium/8193'; url = $pdfiumUrl; archive_sha256 = $pdfiumHash }
    ocr = $null
}

if (-not $WithoutOcr) {
    if (-not $SevenZip) {
        $candidate = Join-Path $env:ProgramFiles '7-Zip/7z.exe'
        if (Test-Path -LiteralPath $candidate) { $SevenZip = $candidate }
        else {
            $command = Get-Command 7z.exe -ErrorAction SilentlyContinue
            if ($command) { $SevenZip = $command.Source }
        }
    }
    if (-not $SevenZip -or -not (Test-Path -LiteralPath $SevenZip)) {
        throw '7-Zip is required to extract the pinned OCR installer. Pass -SevenZip with its 7z.exe path.'
    }
    $tesseractUrl = 'https://github.com/tesseract-ocr/tesseract/releases/download/5.5.0/tesseract-ocr-w64-setup-5.5.0.20241111.exe'
    $tesseractHash = 'f3fc4236425b690c8be756f35793f77394ee004be0a6460a440c754d892f68bc'
    $tesseractArchive = Get-VerifiedDownload $tesseractUrl 'tesseract-5.5.0-setup.exe' $tesseractHash
    $ocrExtract = Join-Path $DownloadDirectory ('tesseract-extract-' + [Guid]::NewGuid().ToString('N'))
    $ocrTarget = Join-Path $OutputDirectory 'ocr'
    $tessdata = Join-Path $ocrTarget 'tessdata'
    New-Item -ItemType Directory -Force $ocrExtract, $tessdata | Out-Null
    try {
        & $SevenZip x $tesseractArchive "-o$ocrExtract" -y
        if ($LASTEXITCODE -ne 0) { throw 'Tesseract archive extraction failed.' }
        Copy-Item -LiteralPath (Join-Path $ocrExtract 'tesseract.exe') -Destination $ocrTarget -Force
        Get-ChildItem -LiteralPath $ocrExtract -Filter '*.dll' -File | Copy-Item -Destination $ocrTarget -Force
        Copy-Item -LiteralPath (Join-Path $ocrExtract 'doc') -Destination $ocrTarget -Recurse -Force
        Copy-Item -LiteralPath (Join-Path $ocrExtract 'tessdata/configs') -Destination $tessdata -Recurse -Force
        Copy-Item -LiteralPath (Join-Path $ocrExtract 'doc/LICENSE') -Destination (Join-Path $ocrTarget 'LICENSE') -Force
    } finally {
        Remove-Item -LiteralPath $ocrExtract -Recurse -Force
    }
    $models = [ordered]@{
        eng = '7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2'
        rus = 'e16e5e036cce1d9ec2b00063cf8b54472625b9e14d893a169e2b0dedeb4df225'
        ron = '9adfde6b51ba4b97efd10ea37c3070fd3fc2bad7815e81f5c3c198cd96216cc9'
    }
    foreach ($language in $models.Keys) {
        $model = Get-VerifiedDownload "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/$language.traineddata" "tessdata-fast-4.1.0-$language.traineddata" $models[$language]
        Copy-Item -LiteralPath $model -Destination (Join-Path $tessdata "$language.traineddata") -Force
    }
    $modelLicense = Get-VerifiedDownload 'https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/LICENSE' 'tessdata-fast-4.1.0-LICENSE' 'cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30'
    Copy-Item -LiteralPath $modelLicense -Destination (Join-Path $tessdata 'LICENSE') -Force
    $manifest.ocr = [ordered]@{
        version = '5.5.0.20241111'; url = $tesseractUrl; archive_sha256 = $tesseractHash
        model_version = 'tessdata_fast/4.1.0'; models = $models
    }
}

$manifest | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath (Join-Path $OutputDirectory 'runtime-manifest.json') -Encoding UTF8
Write-Host "Verified Windows runtime prepared in $OutputDirectory"
