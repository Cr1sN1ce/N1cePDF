@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0build-rust-windows.ps1" %*
exit /b %errorlevel%
