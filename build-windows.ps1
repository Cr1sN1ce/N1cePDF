# Compatibility entry point for the Rust build.
[CmdletBinding()]
param([string]$SevenZip,[string]$Iscc,[switch]$SkipTests,[switch]$SkipInstaller,[switch]$VerifyInstaller)
& (Join-Path $PSScriptRoot 'build-rust-windows.ps1') @PSBoundParameters
