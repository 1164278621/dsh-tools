@echo off
rem insert_u.cmd -- insert-only markdown edit with verification
rem usage: insert_u.cmd --file X.md --anchor "..." --block blk.md --id speed
python "%~dp0insert_u.py" %*
exit /b %ERRORLEVEL%
