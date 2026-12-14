@echo off
setlocal EnableExtensions
rem ============================================================
rem  R3U Scalper: double-click this file. It does everything:
rem   1. finds Python, or downloads the official one from python.org
rem      into the "python" folder next to this file (checked by its
rem      SHA-256 fingerprint, nothing is installed on Windows)
rem   2. runs the self-test (first time only)
rem   3. starts the bot in the mode set in config.json (paper by default)
rem      and opens the dashboard in your browser
rem ============================================================
cd /d "%~dp0"
title R3U Scalper
rem Windows consoles default to an old text encoding; make Python use UTF-8 everywhere.
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PYVER=3.14.11"
set "PYSHA=52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"
set "PYDIR=%~dp0python"
set "PY="

rem --- 1. Python: the bot's own copy first, then one already on this PC ---
if exist "%PYDIR%\python.exe" set PY="%PYDIR%\python.exe"
if defined PY goto have_python
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if defined PY goto have_python
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if not errorlevel 1 set "PY=python"
if defined PY goto have_python

echo.
set "R3U_PYDIR=%PYDIR%"
echo [1/3] Python not found. Downloading Python %PYVER% from python.org (about 12 MB)...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference='Stop';" ^
  "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12;" ^
  "$z=Join-Path $env:TEMP 'r3u-python-%PYVER%.zip';" ^
  "Invoke-WebRequest -UseBasicParsing -Uri 'https://www.python.org/ftp/python/%PYVER%/python-%PYVER%-embed-amd64.zip' -OutFile $z;" ^
  "$h=(Get-FileHash -Algorithm SHA256 -LiteralPath $z).Hash.ToLower();" ^
  "if($h -ne '%PYSHA%'){Remove-Item -LiteralPath $z; Write-Host 'The download does not match python.org''s fingerprint, so it was deleted.'; exit 2};" ^
  "Expand-Archive -Force -LiteralPath $z -DestinationPath $env:R3U_PYDIR;" ^
  "Remove-Item -LiteralPath $z;" ^
  "$pth=Get-ChildItem -LiteralPath $env:R3U_PYDIR -Filter 'python*._pth' | Select-Object -First 1;" ^
  "Add-Content -LiteralPath $pth.FullName -Value '..'"
if errorlevel 1 goto python_failed
if not exist "%PYDIR%\python.exe" goto python_failed
set PY="%PYDIR%\python.exe"
echo       Python is ready in the "python" folder.

:have_python
rem --- 2. Self-test, first run only ---
if exist ".setup-done" goto start_bot
echo.
echo [2/3] First run: checking the bot's maths and safety rules (takes about 2 minutes)...
%PY% -m unittest discover -s tests >logs-selftest.txt 2>&1
if errorlevel 1 goto selftest_failed
del /q logs-selftest.txt >nul 2>nul
echo ok>".setup-done"
echo       All checks passed.

:start_bot
echo.
echo [3/3] Starting the bot. The dashboard opens in your browser in a moment.
echo       Leave this window open. Close it, or press Ctrl+C, to stop the bot.
echo.
%PY% bot.py %*
echo.
echo The bot has stopped.
pause
exit /b 0

:python_failed
echo.
echo Could not get Python automatically. Check your internet connection and run this file again.
echo Or install Python 3.10 or newer from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
pause
exit /b 1

:selftest_failed
echo.
echo The self-test found a problem. The last lines of logs-selftest.txt:
echo ------------------------------------------------------------
powershell -NoProfile -Command "Get-Content -LiteralPath 'logs-selftest.txt' -Tail 25 -Encoding UTF8"
echo ------------------------------------------------------------
echo.
echo Please send logs-selftest.txt (in this folder) so it can be fixed.
echo.
echo You can still start the bot in DEMO mode (pretend money, no real orders).
choice /c YN /n /m "Start in demo mode anyway? Press Y for yes or N to quit: "
if errorlevel 2 exit /b 1
echo.
echo [3/3] Starting the bot in DEMO mode. The dashboard opens in your browser in a moment.
echo       Leave this window open. Close it, or press Ctrl+C, to stop the bot.
echo.
%PY% bot.py --demo %*
echo.
echo The bot has stopped.
pause
exit /b 1
