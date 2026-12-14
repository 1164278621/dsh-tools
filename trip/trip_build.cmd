@echo off
rem trip_build.cmd -- itinerary JSON -> xlsx (timeline + cost formulas + todo)
rem usage: trip_build.cmd trip.json -o out.xlsx
python "%~dp0trip_build.py" %*
exit /b %ERRORLEVEL%
