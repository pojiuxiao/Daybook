@echo off
REM ============================================================
REM  DEV mode - auto reload on Python / template changes
REM  Use run.bat for normal (stable) startup.
REM  Encoding: GBK/ANSI. Keep this file ASCII-only.
REM ============================================================
setlocal enabledelayedexpansion
cd /d "%~dp0"

set "PY="
set "PYARGS="

if exist ".venv\Scripts\python.exe" (
  set "PY=.venv\Scripts\python.exe"
  goto :have_py
)
where py >nul 2>&1
if not errorlevel 1 (
  set "PY=py"
  set "PYARGS=-3"
  goto :have_py
)
where python >nul 2>&1
if not errorlevel 1 (
  set "PY=python"
  goto :have_py
)

echo [ERROR] No usable Python environment. Run deploy\install.bat first.
pause
exit /b 1

:have_py
set "PORT=8020"
if exist ".env" (
  for /f "usebackq tokens=1,* delims==" %%a in (".env") do (
    set "K=%%a"
    set "V=%%b"
    for /f "tokens=* delims= " %%k in ("!K!") do set "K=%%k"
    if not "!K:~0,1!"=="#" (
      if not "!K!"=="" (
        if /i "!K!"=="SESSION_SECRET" set "SESSION_SECRET=!V!"
        if /i "!K!"=="PORT" set "PORT=!V!"
      )
    )
  )
)

echo ============================================================
echo   Task Hub  -  DEV MODE (auto reload)
echo ============================================================
echo   Python : %PY% %PYARGS%
echo   Local  : http://127.0.0.1:%PORT%
echo   Reload : watches app\ and templates\ automatically
echo   Press Ctrl+C to stop.
echo ============================================================
echo.

"%PY%" %PYARGS% -m uvicorn app.main:app --host 0.0.0.0 --port %PORT% --reload

echo.
echo Service stopped.
pause
