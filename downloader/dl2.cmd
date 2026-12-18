@echo off
rem dl2.cmd -- download through dl2d queue (visible in tray); falls back to direct engine if helper is down
rem usage: dl2.cmd URL [outdir] [name] [--conns=8]
python "%~dp0dl2send.py" %*
exit /b %ERRORLEVEL%
