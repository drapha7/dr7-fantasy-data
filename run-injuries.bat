@echo off
REM dR7 Fantasy - NBA injury report only. Called by Windows Task Scheduler at 10:30 AM.
cd /d "%~dp0"
python pull.py --injuries >> pull-task.log 2>&1
exit /b %errorlevel%
