@echo off
REM ============================================================
REM  Make release package (Task Management System)
REM  Builds a FULL release zip (complete package) for install or in-app upgrade.
REM
REM  NOTE: intentionally pure ASCII, saved as GBK/ANSI, because
REM  cmd.exe on Chinese Windows uses code page 936. Do NOT put
REM  Chinese characters in this file -- put them in the .md docs.
REM ============================================================
setlocal

cd /d "%~dp0.."

set "PY="
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if not defined PY (
  for %%P in (py) do @if not "%%~$PATH:P"=="" set "PY=py -3"
)
if not defined PY set "PY=python"

echo ============================================================
echo   Task Management System - Build Release Package
echo ============================================================
echo.

%PY% "%~dp0make_release.py" %*
set "RC=%ERRORLEVEL%"

echo.
if "%RC%"=="0" (
  echo [OK] Done.
  echo    Next: copy the zip to the server, then
  echo    Admin -gt System -gt Code Upgrade -gt Upload and check.
) else if "%RC%"=="2" (
  echo [X] _VERSION.txt missing or its first line is not a valid version.
  echo     Fix the first line, for example: 0.8.0
) else if "%RC%"=="3" (
  echo [X] Version mismatch between _VERSION.txt and app\__init__.py
  echo     Sync them, or run again with --force
) else (
  echo [X] Failed. Exit code %RC%
)

echo.
pause
exit /b %RC%
