@echo off
cd /d "%~dp0"
python probe.py health
if errorlevel 1 goto done
python probe.py rounds
:done
pause
