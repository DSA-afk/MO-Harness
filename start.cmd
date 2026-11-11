@echo off
REM Local environment only; avoid leaking batch variables to the caller.
setlocal
REM Forward all original arguments to the PowerShell launcher next to this file.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
REM Keep the original behavior: pause on failure so double-click users can read the error.
if errorlevel 1 pause