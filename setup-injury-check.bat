@echo off
REM dR7 Fantasy - run this once, by double-clicking it.
REM 1) adds the PDF reader (pdfplumber), 2) schedules the 10:30 AM check, 3) runs it now.
cd /d "%~dp0"
echo Step 1 of 3: adding the PDF reader...
python -m pip install --quiet pdfplumber
if errorlevel 1 goto failed
echo Step 2 of 3: scheduling the daily 10:30 AM check...
schtasks /Create /F /SC DAILY /ST 10:30 /TN "dR7 injury check" /TR "\"%~dp0run-injuries.bat\""
if errorlevel 1 goto failed
echo Step 3 of 3: reading today's report...
python pull.py --injuries
if errorlevel 1 goto failed
echo.
echo All done. You can close this window.
pause
exit /b 0
:failed
echo.
echo Something went wrong. Take a photo of this window and send it to Claude.
pause
exit /b 1
