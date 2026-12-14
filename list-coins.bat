@echo off
cd /d "%~dp0"
set PY=python
where py >nul 2>nul && set "PY=py -3"
if exist "%~dp0python\python.exe" set PY="%~dp0python\python.exe"
%PY% bot.py --list-coins %*
pause
