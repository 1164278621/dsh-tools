@echo off
rem dl2.cmd -- multi-connection downloader (flags are in dl2.py)
rem usage: dl2.cmd URL [outdir] [name] [--conns=8]
python "%~dp0dl2.py" %*
exit /b %ERRORLEVEL%
