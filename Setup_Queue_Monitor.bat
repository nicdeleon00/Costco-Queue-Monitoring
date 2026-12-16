@echo off
cd /d "%~dp0"
py -m pip install pywinauto
echo.
echo Setup finished. Use "Queue Monitor.vbs" to start the app. You only need to run this once.
pause
