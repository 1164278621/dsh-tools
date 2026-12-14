@echo off
rem figgen.cmd -- render a figure from a JSON spec
rem usage: figgen.cmd spec.json [-o out.png]
python "%~dp0figgen.py" %*
exit /b %ERRORLEVEL%
