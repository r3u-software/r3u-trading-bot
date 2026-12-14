@echo off
cd /d "%~dp0"
set PY=python
where py >nul 2>nul && set "PY=py -3"
if exist "%~dp0python\python.exe" set PY="%~dp0python\python.exe"
%PY% backtest.py --compare 1m,5m,15m %*
pause
