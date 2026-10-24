@echo off
REM ============================================================
REM  Task Hub - Environment Check (read only, changes nothing)
REM  Encoding: GBK/ANSI. Keep this file ASCII-only.
REM  Usage: double click, or run: deploy\check_env.bat
REM ============================================================
setlocal enabledelayedexpansion
cd /d "%~dp0.."

echo.
echo ============================================================
echo   Task Hub - Environment Check
echo ============================================================
echo   Project : %CD%
echo ============================================================
echo.

REM ============================================================
REM  Step 1: find a usable python interpreter
REM  Order: project .venv -^> py launcher -^> python on PATH
REM         -^> common install folders -^> ask the operator
REM ============================================================
set "PY="
if exist ".venv\Scripts\python.exe" set "PY=%CD%\.venv\Scripts\python.exe"

if not defined PY (
  where py >nul 2>&1
  if not errorlevel 1 (
    for /f "delims=" %%i in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do (
      if not defined PY if exist "%%i" set "PY=%%i"
    )
  )
)

if not defined PY (
  where python >nul 2>&1
  if not errorlevel 1 (
    for /f "delims=" %%i in ('python -c "import sys;print(sys.executable)" 2^>nul') do (
      if not defined PY if exist "%%i" set "PY=%%i"
    )
  )
)

REM  installed but "Add to PATH" was not checked
if not defined PY (
  for %%d in (
    "%LOCALAPPDATA%\Programs\Python\Python313"
    "%LOCALAPPDATA%\Programs\Python\Python312"
    "%LOCALAPPDATA%\Programs\Python\Python311"
    "%LOCALAPPDATA%\Programs\Python\Python310"
    "%LOCALAPPDATA%\Programs\Python\Python39"
    "C:\Program Files\Python313"
    "C:\Program Files\Python312"
    "C:\Program Files\Python311"
    "C:\Program Files\Python310"
    "C:\Program Files\Python39"
    "C:\Python313"
    "C:\Python312"
    "C:\Python311"
    "C:\Python310"
    "C:\Python39"
    "D:\Python313"
    "D:\Python312"
    "D:\Python311"
    "D:\Python310"
    "D:\Python39"
    "D:\Tools\Python\Python313"
    "D:\Tools\Python\Python312"
    "D:\Tools\Python\Python311"
    "D:\Programs\Python\Python313"
    "D:\Programs\Python\Python312"
    "D:\Programs\Python\Python311"
    "E:\Python313"
    "E:\Python312"
    "E:\Python311"
  ) do (
    if not defined PY if exist "%%~d\python.exe" set "PY=%%~d\python.exe"
  )
)

if not defined PY (
  echo   Python was NOT found automatically.
  echo   If Python is already installed: drag python.exe into this window
  echo   ^(or paste its full path^), then press Enter.
  echo   Example: D:\Python313\python.exe
  echo.
  set /p "PY=  python.exe path: "
  if defined PY (
    set "PY=!PY:"=!"
    for /f "delims=" %%i in ("!PY!") do set "PY=%%~i"
  )
)

if not defined PY (
  echo.
  echo [!!] Python not found on this machine.
  echo.
  echo      How to install Python:
  echo        1. Download Python 3.11 / 3.12 / 3.13 ^(64-bit^) from
  echo           https://www.python.org/downloads/windows/
  echo        2. Run it and CHECK the box "Add python.exe to PATH"
  echo        3. Close this window, open a NEW one, run this script again
  echo.
  echo      Already installed but not on PATH^? Run deploy\install.bat,
  echo      it looks in the common install folders as well.
  echo.
  pause
  exit /b 1
)

echo Using interpreter: %PY%
echo.

REM ============================================================
REM  Step 2: hand over to the Python checker
REM ============================================================
"%PY%" "deploy\check_env.py"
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
