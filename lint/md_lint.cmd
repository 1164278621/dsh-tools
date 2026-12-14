@echo off
rem md_lint.cmd -- lint markdown / TTS scripts
rem usage: md_lint.cmd file.md [--profile tts] [--json]
python "%~dp0md_lint.py" %*
exit /b %ERRORLEVEL%
