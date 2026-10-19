@echo off
REM ============================================================
REM  Task Hub - Environment Check (read only, changes nothing)
REM  Encoding: GBK/ANSI. Keep this file ASCII-only.
REM  Usage: double click, or run: deploy\check_env.bat
REM ============================================================
setlocal
cd /d "%~dp0.."

echo.
echo ============================================================
echo   Task Hub - Environment Check
echo ============================================================
echo   Project : %CD%
echo ============================================================
echo.

REM --- Step 1: find a usable python interpreter ------------------
REM  Priority: project .venv  -^>  py launcher  -^>  python in PATH
set "PY="
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"

if not defined PY (
  where py >nul 2>&1
  if not errorlevel 1 set "PY=py -3"
)

if not defined PY (
  where python >nul 2>&1
  if not errorlevel 1 set "PY=python"
)

if not defined PY (
  echo [!!] Python not found on this machine.
  echo.
  echo      How to install Python:
  echo        1. Download Python 3.11 or 3.12 (64-bit) installer
  echo           from https://www.python.org/downloads/windows/
  echo        2. Run it and CHECK the box "Add Python to PATH"
  echo        3. Close this window, open a NEW one, run this script again
  echo.
  echo      The installer package should be shipped with this project
  echo      for offline servers (see deploy\DEPENDENCIES.md).
  echo.
  pause
  exit /b 1
)

echo Using interpreter: %PY%
echo.

REM --- Step 2: hand over to the Python checker -------------------
%PY% "deploy\check_env.py"
set "RC=%ERRORLEVEL%"

echo.
if "%RC%"=="0" (
  echo Environment check PASSED. Next step: run deploy\install.bat
) else (
  echo Environment check FAILED. Fix the items listed above, then retry.
)
echo.
pause
exit /b %RC%
