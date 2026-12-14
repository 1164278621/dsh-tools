@echo off
rem set-icons.cmd -- folder icon via desktop.ini
rem usage: set-icons.cmd -Folder "D:\Game" -Icon "D:\Game\game.exe"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0set-icons.ps1" %*
exit /b %ERRORLEVEL%
