@echo off
rem phone.cmd -- Android UI via uiautomator2 (needs: pip install uiautomator2 adbutils)
rem usage: phone.cmd devices | shot | dump | tap "text" | scroll N | cleanup
python "%~dp0phone_u2.py" %*
exit /b %ERRORLEVEL%
