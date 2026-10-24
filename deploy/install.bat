@echo off
REM ============================================================
REM  Task Hub - One-click Deployment Installer
REM  Encoding: GBK/ANSI. Keep this file ASCII-only.
REM
REM  Steps:
REM    0. environment check (python / pip / venv)
REM    1. create .venv
REM    2. upgrade pip
REM    3. install dependencies (offline wheels preferred)
REM    4. generate .env (session secret)
REM    5. init database + default admin
REM    6. self check
REM
REM  Usage: double click, or run as admin for firewall rule.
REM ============================================================
setlocal enabledelayedexpansion
cd /d "%~dp0.."

set "PROJECT=%CD%"
set "PORT=8020"

echo.
echo ============================================================
echo   Task Hub - Deployment Installer
echo ============================================================
echo   Project : %PROJECT%
echo   Port    : %PORT%
echo ============================================================
echo.

REM ============================================================
REM  STEP 0 : find base python
REM ============================================================
echo [0/6] Checking base Python ...

set "BASE_PY="

REM 1) reuse an existing project venv if present
if exist ".venv\Scripts\python.exe" set "BASE_PY=.venv\Scripts\python.exe"

REM 2) try the py launcher (most reliable on Windows)
if not defined BASE_PY (
  where py >nul 2>&1
  if not errorlevel 1 (
    for /f "delims=" %%i in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do (
      if exist "%%i" set "BASE_PY=%%i"
    )
  )
)

REM 3) fall back to python on PATH
if not defined BASE_PY (
  where python >nul 2>&1
  if not errorlevel 1 set "BASE_PY=python"
)

REM 4) common install folders
REM    covers "python installed but 'Add to PATH' was not checked"
if not defined BASE_PY (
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
    if not defined BASE_PY if exist "%%~d\python.exe" set "BASE_PY=%%~d\python.exe"
  )
)

REM 5) last resort - ask the operator
if not defined BASE_PY (
  echo.
  echo   Python was NOT found automatically.
  echo   If Python is already installed on this server: drag python.exe
  echo   into this window ^(or paste its full path^), then press Enter.
  echo   Example: D:\Python313\python.exe
  echo   Press Enter with nothing to abort.
  echo.
  set /p "BASE_PY=  python.exe path: "
  if defined BASE_PY (
    set "BASE_PY=!BASE_PY:"=!"
    for /f "delims=" %%i in ("!BASE_PY!") do set "BASE_PY=%%~i"
  )
)

if not defined BASE_PY (
  echo.
  echo [!!] Python not found on this machine.
  echo.
  echo      HOW TO INSTALL PYTHON:
  echo        1. Get the Python 3.11 or 3.12  ^(64-bit^) installer.
  echo           Official : https://www.python.org/downloads/windows/
  echo           Offline  : ship the installer together with this project
  echo        2. Run the installer.
  echo           *** CHECK the box "Add Python to PATH" on the first page ***
  echo           Also keep "pip" and "venv" components enabled.
  echo        3. Close ALL command windows, open a NEW one.
  echo        4. Run this install.bat again.
  echo.
  echo      See deploy\DEPENDENCIES.md for the full prerequisite list.
  echo.
  pause
  exit /b 1
)

echo       Base python : %BASE_PY%
"%BASE_PY%" -c "import sys;v=sys.version_info;print('      Version     : %%d.%%d.%%d'%%(v.major,v.minor,v.micro));sys.exit(0 if (v.major,v.minor)>=(3,10) else 2)" 2>nul
if errorlevel 2 (
  echo.
  echo [!!] Python version too old. Need 3.10 or newer.
  echo      Please install Python 3.11 / 3.12 and rerun.
  echo.
  pause
  exit /b 1
)
if errorlevel 1 (
  echo.
  echo [!!] Cannot run this Python interpreter: %BASE_PY%
  echo      Try installing Python 3.11 ^(64-bit^) with "Add to PATH".
  echo.
  pause
  exit /b 1
)

REM ============================================================
REM  STEP 0b : check venv module and set install mode
REM ============================================================
"%BASE_PY%" -c "import venv" 2>nul
if errorlevel 1 (
  echo [!!] The 'venv' module is missing from this Python.
  echo      Reinstall Python with the venv component enabled.
  pause
  exit /b 1
)

set "DEPS_MODE="
if exist "deploy\wheels" (
  dir /b "deploy\wheels\*.whl" >nul 2>&1
  if not errorlevel 1 (
    echo       Offline wheels found in deploy\wheels  -^> offline install
    set "DEPS_MODE=--offline"
  )
)
if not defined DEPS_MODE (
  echo       No local wheels found  -^> online install
  set "DEPS_MODE=--online"
)

echo       Python OK.
echo.

REM ============================================================
REM  STEP 1-6 : hand over to install.py
REM ============================================================
"%BASE_PY%" "deploy\install.py" --python "%BASE_PY%" --port %PORT% !DEPS_MODE!
set "RC=%ERRORLEVEL%"

if not "%RC%"=="0" (
  echo.
  echo ============================================================
  echo   INSTALL FAILED  ^(exit %RC%^)
  echo ============================================================
  echo   Check the messages above. Common causes:
  echo     * No internet and no deploy\wheels folder
  echo       -^> download wheels on a networked PC, copy them over
  echo     * Antivirus blocked pip
  echo       -^> temporarily allow the project folder
  echo     * Corporate proxy needed for pip
  echo       -^> set HTTP_PROXY / HTTPS_PROXY then retry
  echo.
  echo   Full guide: deploy\DEPENDENCIES.md
  echo ============================================================
  pause
  exit /b %RC%
)

REM ============================================================
REM  Optional : firewall rule so LAN users can reach the port
REM ============================================================
echo.
echo ============================================================
echo   Firewall (optional)
echo ============================================================
echo   To let OTHER computers on the LAN open this system, port
echo   %PORT% must be allowed through Windows Firewall.
echo.
echo   Add rule now? (requires Administrator)   [Y/N]
set "FW="
set /p FW=
if /i "%FW%"=="Y" (
  netsh advfirewall firewall show rule name="Task Hub 8020" >nul 2>&1
  if errorlevel 1 (
    netsh advfirewall firewall add rule name="Task Hub 8020" dir=in action=allow protocol=TCP localport=%PORT% >nul 2>&1
    if errorlevel 1 (
      echo   [!!] Failed - please run this script as Administrator, or add
      echo        the rule manually in Windows Firewall.
    ) else (
      echo   [OK] Firewall rule added: allow TCP %PORT%
    )
  ) else (
    echo   [OK] Firewall rule already exists.
  )
) else (
  echo   Skipped. Local access still works; LAN access may be blocked.
)

echo.
echo ============================================================
echo   ALL DONE
echo ============================================================
echo   Start the service : run.bat
echo   Open in browser   : http://THIS-SERVER-IP:%PORT%
echo   Initial login     : admin / admin123
echo   IMPORTANT         : change that password right after login
echo.
echo   For auto start on boot, run: deploy\install_service.bat
echo   Full manual              : deploy\DEPLOY_GUIDE.md
echo ============================================================
echo.
pause
exit /b 0
