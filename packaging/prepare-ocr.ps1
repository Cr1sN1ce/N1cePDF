# Run once before build-windows.ps1. No installer is executed and no registry is modified.
[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$SevenZip)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$downloads = Join-Path $root 'build/downloads'
$extracted = Join-Path $root 'build/tesseract-extracted'
$target = Join-Path $root 'vendor/tesseract'
New-Item -ItemType Directory -Force $downloads, "$target/tessdata" | Out-Null
function Download-Verified($url, $path, $sha) {
    if (-not (Test-Path -LiteralPath $path)) { Invoke-WebRequest $url -OutFile $path }
    if ((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $sha) {
        throw "SHA256 mismatch: $path"
    }
}
$archive = Join-Path $downloads 'tesseract-5.5.0-setup.exe'
Download-Verified 'https://github.com/tesseract-ocr/tesseract/releases/download/5.5.0/tesseract-ocr-w64-setup-5.5.0.20241111.exe' $archive 'F3FC4236425B690C8BE756F35793F77394EE004BE0A6460A440C754D892F68BC'
& $SevenZip x $archive "-o$extracted" -y
if ($LASTEXITCODE -ne 0) { throw 'Tesseract extraction failed' }
Copy-Item -LiteralPath "$extracted/tesseract.exe" -Destination $target
Get-ChildItem -LiteralPath $extracted -Filter '*.dll' | Copy-Item -Destination $target
Copy-Item -LiteralPath "$extracted/doc" -Destination $target -Recurse -Force
Copy-Item -LiteralPath "$extracted/tessdata/configs" -Destination "$target/tessdata" -Recurse -Force
$models = @{
    eng = '7D4322BD2A7749724879683FC3912CB542F19906C83BCC1A52132556427170B2'
    ron = '9ADFDE6B51BA4B97EFD10EA37C3070FD3FC2BAD7815E81F5C3C198CD96216CC9'
    rus = 'E16E5E036CCE1D9EC2B00063CF8B54472625B9E14D893A169E2B0DEDEB4DF225'
}
foreach ($lang in $models.Keys) {
    Download-Verified "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/$lang.traineddata" "$target/tessdata/$lang.traineddata" $models[$lang]
}
Copy-Item -LiteralPath "$target/doc/LICENSE" -Destination "$target/LICENSE"
Invoke-WebRequest 'https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/LICENSE' -OutFile "$target/tessdata/LICENSE"
Get-ChildItem -LiteralPath $target -Recurse -File | Get-FileHash -Algorithm SHA256 |
    Select-Object Hash,Path | Export-Csv -NoTypeInformation "$downloads/ocr-sha256.csv"
