@echo off
rem phone.cmd -- phone.ps1 with ExecutionPolicy bypass
rem usage: phone.cmd devices
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0phone.ps1" %*
exit /b %ERRORLEVEL%
