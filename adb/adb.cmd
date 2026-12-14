@echo off
rem adb.cmd -- start the adb server quietly, then run adb.
rem Uses ..\platform-tools\adb.exe if present, otherwise adb from PATH.
setlocal
set "ADB=adb"
if exist "%~dp0..\platform-tools\adb.exe" set "ADB=%~dp0..\platform-tools\adb.exe"
if /I not "%~1"=="start-server" "%ADB%" start-server >nul 2>&1
"%ADB%" %*
exit /b %ERRORLEVEL%
