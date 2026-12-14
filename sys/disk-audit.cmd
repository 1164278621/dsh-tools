@echo off
rem disk-audit.cmd -- read-only survey of what is eating the drives
rem usage: disk-audit.cmd -Drives C,D,E,F -Top 20
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0disk-audit.ps1" %*
exit /b %ERRORLEVEL%
