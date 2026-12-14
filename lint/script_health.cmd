@echo off
rem script_health.cmd -- one-pass health check for a script tree
rem usage: script_health.cmd [-Root DIR] [-Quiet]
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0script_health.ps1" %*
exit /b %ERRORLEVEL%
