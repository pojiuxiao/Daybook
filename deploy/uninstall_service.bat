@echo off
REM ============================================================
REM  Task Hub - Uninstall the Windows service
REM  Encoding: GBK/ANSI. Keep this file ASCII-only.
REM  MUST be run as Administrator.
REM ============================================================
setlocal
set "SVCNAME=TaskHub"

echo.
echo ============================================================
echo   Task Hub - Uninstall Windows Service
echo ============================================================
echo.

net session >nul 2>&1
if errorlevel 1 (
  echo [!!] This script must run as Administrator.
  echo      Right click uninstall_service.bat -^> Run as administrator
  echo.
  pause
  exit /b 1
)

sc query %SVCNAME% >nul 2>&1
if errorlevel 1 (
  echo [--] Service "%SVCNAME%" is not installed. Nothing to do.
  echo.
  pause
  exit /b 0
)

echo Stopping service ...
sc stop %SVCNAME% >nul 2>&1
timeout /t 3 /nobreak >nul

echo Deleting service ...
sc delete %SVCNAME% >nul 2>&1
if errorlevel 1 (
  echo [!!] Failed to delete the service.
  echo      Check that the service is fully stopped, then retry.
) else (
  echo [OK] Service removed.
  echo.
  echo Note: your data is untouched. Start manually with run.bat
  echo       if you need it again.
)
echo.
pause
