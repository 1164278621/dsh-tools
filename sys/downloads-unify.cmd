@echo off
rem downloads-unify.cmd -- one download folder for IDM / qBittorrent / BitComet
rem usage: downloads-unify.cmd -Dir "F:\Downloads" [-Apply]
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0downloads-unify.ps1" %*
exit /b %ERRORLEVEL%
