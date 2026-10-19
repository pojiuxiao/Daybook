@echo off
setlocal
cd /d "%~dp0"

set "BASEPY=%~dp0.venv\Scripts\python.exe"
if not exist "%BASEPY%" set "BASEPY=C:\Users\Y\.workbuddy\binaries\python\versions\3.13.12\python.exe"

if not exist "%BASEPY%" (
  echo [ERROR] Base Python not found.
  echo   %BASEPY%
  echo Edit setup.bat and point BASEPY to your python.exe
  pause
  exit /b 1
)

echo [1/3] Creating virtual environment .venv ...
if not exist "%~dp0.venv\Scripts\python.exe" (
  "%BASEPY%" -m venv "%~dp0.venv"
)

echo [2/3] Installing dependencies ...
"%~dp0.venv\Scripts\python.exe" -m pip install --upgrade pip
"%~dp0.venv\Scripts\python.exe" -m pip install -r requirements.txt

echo [3/3] Initializing database ...
"%~dp0.venv\Scripts\python.exe" -m app.seed

echo.
echo Setup finished. Run run.bat to start the service.
pause
