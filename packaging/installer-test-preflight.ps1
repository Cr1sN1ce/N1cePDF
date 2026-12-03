# Read-only guard shared by installation tests. A different /DIR does not isolate
# Inno Setup's AppId, shortcuts or file associations from a real installation.
function Assert-N1cePDFTestIsolation {
    $conflicts = New-Object System.Collections.Generic.List[string]
    $subkey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{E2E2DFF2-7F7E-450D-A602-53E414E1F1EA}_is1'
    foreach ($hive in [Microsoft.Win32.RegistryHive]::CurrentUser, [Microsoft.Win32.RegistryHive]::LocalMachine) {
        foreach ($view in [Microsoft.Win32.RegistryView]::Registry32, [Microsoft.Win32.RegistryView]::Registry64) {
            $base = $null; $key = $null
            try {
                $base = [Microsoft.Win32.RegistryKey]::OpenBaseKey($hive, $view)
                $key = $base.OpenSubKey($subkey)
                if ($null -ne $key) { $conflicts.Add("Registered installation: $hive / $view") }
            } finally {
                if ($null -ne $key) { $key.Dispose() }
                if ($null -ne $base) { $base.Dispose() }
            }
        }
    }
    $paths = @((Join-Path $env:LOCALAPPDATA 'Programs\N1cePDF'))
    foreach ($folder in $env:ProgramFiles, ${env:ProgramFiles(x86)}) {
        if ($folder) { $paths += Join-Path $folder 'N1cePDF' }
    }
    foreach ($folder in 'Desktop', 'Programs', 'CommonDesktopDirectory', 'CommonPrograms') {
        $directory = [Environment]::GetFolderPath($folder)
        if ($directory) { $paths += Join-Path $directory 'N1cePDF.lnk' }
    }
    foreach ($path in ($paths | Select-Object -Unique)) {
        try {
            $null = Get-Item -LiteralPath $path -ErrorAction Stop
            $conflicts.Add("Existing installation directory or shortcut: $path")
        } catch {
            if ($_.CategoryInfo.Category -ne 'ObjectNotFound') { throw }
        }
    }
    if (Get-Process -Name N1cePDF -ErrorAction SilentlyContinue) { $conflicts.Add('N1cePDF is running') }
    if ($conflicts.Count) {
        throw ("Installation test refused. Use a disposable Windows account or VM; existing installations must not be overwritten or uninstalled by this test.`n" + ($conflicts -join "`n"))
    }
}
