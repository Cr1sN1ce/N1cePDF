# Isolated Windows CI smoke: starts the actual WGPU/Win32 window, opens a
# synthetic PDF, checks responsiveness, then closes only the process it started.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Executable,
    [Parameter(Mandatory = $true)][string]$Pdf,
    [Parameter(Mandatory = $true)][string]$LogDirectory
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) { throw 'Native window verification requires Windows.' }
$Executable = (Resolve-Path -LiteralPath $Executable).Path
$Pdf = (Resolve-Path -LiteralPath $Pdf).Path
$LogDirectory = [IO.Path]::GetFullPath($LogDirectory)
New-Item -ItemType Directory -Force $LogDirectory | Out-Null
$process = $null
$result = [ordered]@{ status = 'failed'; window_created = $false; responsive = $false; clean_exit = $false; screenshot = $null; error = $null }
try {
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $process = Start-Process -FilePath $Executable -ArgumentList ('"{0}"' -f $Pdf) -WorkingDirectory (Split-Path -Parent $Executable) -PassThru `
        -RedirectStandardOutput (Join-Path $LogDirectory 'stdout.log') -RedirectStandardError (Join-Path $LogDirectory 'stderr.log')
    $deadline = [DateTime]::UtcNow.AddSeconds(45)
    while ([DateTime]::UtcNow -lt $deadline) {
        $process.Refresh()
        if ($process.HasExited) { throw "Application exited before a window appeared (exit $($process.ExitCode))." }
        if ($process.MainWindowHandle -ne [IntPtr]::Zero) { break }
        Start-Sleep -Milliseconds 200
    }
    $process.Refresh()
    if ($process.MainWindowHandle -eq [IntPtr]::Zero) { throw 'The application did not create a native window within 45 seconds.' }
    $result["first_window_ms"] = $timer.ElapsedMilliseconds
    $result.window_created = $true
    Start-Sleep -Seconds 3
    $process.Refresh()
    if ($process.HasExited) { throw "Application exited immediately after window creation (exit $($process.ExitCode))." }
    if (-not $process.Responding) { throw 'The native application window is not responding.' }
    $result["working_set_bytes_after_three_seconds"] = $process.WorkingSet64
    $result.responsive = $true
    try {
        Add-Type -AssemblyName System.Drawing
        Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class N1cePreviewWindowCapture {
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr window, IntPtr dc, uint flags);
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr window, out RECT rectangle);
}
'@
        $rectangle = New-Object N1cePreviewWindowCapture+RECT
        if ([N1cePreviewWindowCapture]::GetWindowRect($process.MainWindowHandle, [ref]$rectangle)) {
            $width = $rectangle.Right - $rectangle.Left
            $height = $rectangle.Bottom - $rectangle.Top
            if ($width -gt 0 -and $height -gt 0 -and $width -le 8192 -and $height -le 8192) {
                $bitmap = New-Object System.Drawing.Bitmap($width, $height)
                try {
                    $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
                    try {
                        $dc = $graphics.GetHdc()
                        try {
                            if (-not [N1cePreviewWindowCapture]::PrintWindow($process.MainWindowHandle, $dc, 2)) { throw 'PrintWindow failed.' }
                        } finally { $graphics.ReleaseHdc($dc) }
                    }
                    finally { $graphics.Dispose() }
                    $screenshot = Join-Path $LogDirectory 'native-window.png'
                    $bitmap.Save($screenshot, [System.Drawing.Imaging.ImageFormat]::Png)
                    $result.screenshot = 'native-window.png'
                } finally { $bitmap.Dispose() }
            }
        }
    } catch {
        Write-Warning "Window screenshot is unavailable: $($_.Exception.Message)"
    }
    if (-not $process.CloseMainWindow()) { throw 'The application rejected its normal window-close request.' }
    if (-not $process.WaitForExit(8000)) { throw 'The application did not close within eight seconds.' }
    if ($process.ExitCode -ne 0) { throw "The application closed with exit code $($process.ExitCode)." }
    $result.clean_exit = $true
    $result.status = 'passed'
} catch {
    $result.error = $_.Exception.Message
    throw
} finally {
    if ($null -ne $process) {
        $process.Refresh()
        if (-not $process.HasExited) {
            # Never stop other N1cePDF instances by name.
            $process.Kill()
            $null = $process.WaitForExit(5000)
        }
        $process.Dispose()
    }
    $result | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $LogDirectory 'native-window-test.json') -Encoding UTF8
}
