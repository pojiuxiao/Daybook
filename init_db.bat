@echo off
REM ============================================================
REM  Task Hub - reset the database to sample data
REM  WARNS: this DELETES the current database.
REM
REM  Encoding: GBK/ANSI. Keep this file ASCII-only.
REM
REM  Usage:
REM    init_db.bat
REM    init_db.bat "D:\Python313\python.exe"
REM ============================================================
setlocal enabledelayedexpansion
cd /d "%~dp0"

REM ---- locate python ------------------------------------------
set "PY="

if not "%~1"=="" (
  set "PY=%~1"
  if not exist "!PY!" (
    echo [ERROR] No python.exe at: %~1
    pause
    exit /b 1
  )
)

if not defined PY (
  if exist ".venv\Scripts\python.exe" set "PY=%CD%\.venv\Scripts\python.exe"
)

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

if not defined PY (
  for %%d in (
    "%LOCALAPPDATA%\Programs\Python\Python313"
    "%LOCALAPPDATA%\Programs\Python\Python312"
    "%LOCALAPPDATA%\Programs\Python\Python311"
    "%LOCALAPPDATA%\Programs\Python\Python310"
    "C:\Program Files\Python313"
    "C:\Program Files\Python312"
    "C:\Program Files\Python311"
    "C:\Python313"
    "C:\Python312"
    "C:\Python311"
    "D:\Python313"
    "D:\Python312"
    "D:\Python311"
  ) do (
    if not defined PY if exist "%%~d\python.exe" set "PY=%%~d\python.exe"
  )
)

if not defined PY (
  echo.
  echo [ERROR] Python not found.
  echo         Run setup.bat first ^(it creates .venv^), or pass the
  echo         path:  init_db.bat "D:\Python313\python.exe"
  echo.
  pause
  exit /b 1
)

echo.
echo This will DELETE the existing database and rebuild sample data.
set /p CONFIRM=Type YES to continue:
if /i not "%CONFIRM%"=="YES" (
  echo Cancelled.
  pause
  exit /b 0
)

"%PY%" -m app.seed --reset

echo.
echo Done. Now run run.bat to start the service.
pause
