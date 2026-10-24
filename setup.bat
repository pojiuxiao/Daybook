@echo off
REM ============================================================
REM  Task Hub - first time setup
REM  Creates .venv, installs dependencies, seeds the database.
REM
REM  Encoding: GBK/ANSI. Keep this file ASCII-only.
REM
REM  Usage:
REM    setup.bat                            auto-detect python
REM    setup.bat "D:\Python313\python.exe"  use this interpreter
REM ============================================================
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo ============================================================
echo   Task Hub - setup
echo ============================================================
echo   Folder : %CD%
echo ============================================================
echo.

REM ============================================================
REM  [0/4] locate a base python
REM  Order: CLI argument -^> project .venv -^> py launcher -^>
REM         python on PATH -^> common install folders -^> ask user
REM ============================================================
echo [0/4] Locating Python ...
set "BASEPY="

REM ---- 1) interpreter given on the command line -----------------
if not "%~1"=="" (
  set "BASEPY=%~1"
  if not exist "!BASEPY!" (
    echo.
    echo [ERROR] No python.exe at the path you gave:
    echo         %~1
    echo.
    pause
    exit /b 1
  )
)

REM ---- 2) existing project virtual environment ------------------
if not defined BASEPY (
  if exist ".venv\Scripts\python.exe" set "BASEPY=%CD%\.venv\Scripts\python.exe"
)

REM ---- 3) py launcher (most reliable on Windows) ----------------
if not defined BASEPY (
  where py >nul 2>&1
  if not errorlevel 1 (
    for /f "delims=" %%i in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do (
      if not defined BASEPY if exist "%%i" set "BASEPY=%%i"
    )
  )
)

REM ---- 4) python on PATH ---------------------------------------
if not defined BASEPY (
  where python >nul 2>&1
  if not errorlevel 1 (
    for /f "delims=" %%i in ('python -c "import sys;print(sys.executable)" 2^>nul') do (
      if not defined BASEPY if exist "%%i" set "BASEPY=%%i"
    )
  )
)

REM ---- 5) common install folders -------------------------------
REM  Covers "installed but 'Add to PATH' was not checked".
if not defined BASEPY (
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
    if not defined BASEPY if exist "%%~d\python.exe" set "BASEPY=%%~d\python.exe"
  )
)

REM ---- 6) ask the user -----------------------------------------
if not defined BASEPY (
  echo.
  echo   Python was NOT found automatically.
  echo.
  echo   If Python is already installed on this server: drag python.exe
  echo   into this window, or paste its full path, then press Enter.
  echo   Example: D:\Python313\python.exe
  echo   Press Enter with nothing to abort.
  echo.
  set /p "BASEPY=  python.exe path: "
  if defined BASEPY (
    set "BASEPY=!BASEPY:"=!"
    for /f "delims=" %%i in ("!BASEPY!") do set "BASEPY=%%~i"
  )
)

if not defined BASEPY (
  echo.
  echo ============================================================
  echo   [ERROR] Base Python not found.
  echo ============================================================
  echo   FIX 1 - install Python 3.11 / 3.12 / 3.13 ^(64-bit^):
  echo           https://www.python.org/downloads/windows/
  echo           On the first page CHECK "Add python.exe to PATH".
  echo           Close ALL cmd windows, open a new one, run again.
  echo.
  echo   FIX 2 - Python is already installed but not on PATH:
  echo           setup.bat "D:\Python313\python.exe"
  echo           ^(or drag python.exe into this window when asked^)
  echo.
  echo   Tip: deploy\install.bat does the full deployment -
  echo        venv + dependencies + .env secret + admin account.
  echo ============================================================
  pause
  exit /b 1
)

REM ============================================================
REM  Verify the interpreter and its version
REM ============================================================
echo       Python  : %BASEPY%
"%BASEPY%" -c "import sys;v=sys.version_info;print('      Version : %%d.%%d.%%d'%%(v.major,v.minor,v.micro));sys.exit(0 if (v.major,v.minor)>=(3,10) else 2)"
if errorlevel 2 (
  echo.
  echo [ERROR] Python 3.10 or newer is required.
  echo         Too old: %BASEPY%
  echo.
  pause
  exit /b 1
)
if errorlevel 1 (
  echo.
  echo [ERROR] This interpreter cannot be executed:
  echo         %BASEPY%
  echo         Install Python 3.11 ^(64-bit^) and check "Add to PATH".
  echo.
  pause
  exit /b 1
)
echo.

echo [1/4] Creating virtual environment .venv ...
if not exist ".venv\Scripts\python.exe" (
  "%BASEPY%" -m venv ".venv"
  if errorlevel 1 (
    echo.
    echo [ERROR] Failed to create .venv
    echo         Reinstall Python with the "venv" component enabled.
    echo.
    pause
    exit /b 1
  )
)

echo [2/4] Upgrading pip ...
".venv\Scripts\python.exe" -m pip install --upgrade pip

REM ---- offline wheels, if shipped with the project --------------
set "PIPOPT="
if exist "deploy\wheels" (
  dir /b "deploy\wheels\*.whl" >nul 2>&1
  if not errorlevel 1 set "PIPOPT=--no-index --find-links deploy\wheels"
)

echo [3/4] Installing dependencies ...
".venv\Scripts\python.exe" -m pip install %PIPOPT% -r requirements.txt
if errorlevel 1 (
  echo.
  echo [ERROR] Dependency installation failed.
  echo         No internet? Put the .whl files into deploy\wheels
  echo         and run this script again ^(offline install^).
  echo.
  pause
  exit /b 2
)

echo [4/4] Initializing database ...
".venv\Scripts\python.exe" -m app.seed
if errorlevel 1 (
  echo.
  echo [ERROR] Database initialisation failed.
  echo.
  pause
  exit /b 3
)

echo.
echo ============================================================
echo   Setup finished.
echo ============================================================
echo   Start the service  : run.bat
echo   Full deployment    : deploy\install.bat
echo     ^(adds .env secret, admin account, firewall rule^)
echo ============================================================
pause
