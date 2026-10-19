@echo off
setlocal
cd /d "%~dp0"

set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=C:\Users\Y\.workbuddy\binaries\python\envs\default\Scripts\python.exe"

if not exist "%PY%" (
  echo [ERROR] Python not found.
  echo   %PY%
  echo Please run setup.bat first.
  pause
  exit /b 1
)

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
