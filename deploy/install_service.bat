@echo off
REM ============================================================
REM  Task Hub - Register as a Windows service (auto start on boot)
REM  Encoding: GBK/ANSI. Keep this file ASCII-only.
REM
REM  Uses built-in sc.exe with a wrapper VBS so the service can
REM  run a console app without extra third-party tools (nssm).
REM
REM  MUST be run as Administrator.
REM
REM  Usage: right click -^> Run as administrator
REM ============================================================
setlocal
cd /d "%~dp0.."

set "PROJECT=%CD%"
set "SVCNAME=TaskHub"
set "PORT=8020"
set "PYPATH=%PROJECT%\.venv\Scripts\python.exe"

echo.
echo ============================================================
echo   Task Hub - Install as Windows Service
echo ============================================================
echo   Project : %PROJECT%
echo   Service : %SVCNAME%
echo   Python  : %PYPATH%
echo ============================================================
echo.

REM ---- admin check -------------------------------------------
net session >nul 2>&1
if errorlevel 1 (
  echo [!!] This script must run as Administrator.
  echo      Right click install_service.bat -^> Run as administrator
  echo.
  pause
  exit /b 1
)

REM ---- venv must exist --------------------------------------
if not exist "%PYPATH%" (
  echo [!!] Virtual environment not found:
  echo      %PYPATH%
  echo      Run deploy\install.bat first.
  echo.
  pause
  exit /b 1
)

REM ---- create the VBS launcher -------------------------------
REM  The VBS reads .env, exports SESSION_SECRET / PORT as process
REM  environment variables, then launches python hidden.
set "VBS=%PROJECT%\deploy\run_hidden.vbs"
> "%VBS%" echo Set fso = CreateObject("Scripting.FileSystemObject")
>>"%VBS%" echo Set WshShell = CreateObject("WScript.Shell")
>>"%VBS%" echo WshShell.CurrentDirectory = "%PROJECT%"
>>"%VBS%" echo secret = ""
>>"%VBS%" echo port = "%PORT%"
>>"%VBS%" echo envPath = "%PROJECT%\.env"
>>"%VBS%" echo If fso.FileExists(envPath) Then
>>"%VBS%" echo   Set f = fso.OpenTextFile(envPath, 1)
>>"%VBS%" echo   Do Until f.AtEndOfStream
>>"%VBS%" echo     ln = Trim(f.ReadLine)
>>"%VBS%" echo     If Left(ln,1) ^<^> "#" And InStr(ln, "=") ^> 0 Then
>>"%VBS%" echo       k = Trim(Left(ln, InStr(ln,"=")-1))
>>"%VBS%" echo       v = Trim(Mid(ln, InStr(ln,"=")+1))
>>"%VBS%" echo       If k = "SESSION_SECRET" Then secret = v
>>"%VBS%" echo       If k = "PORT" Then port = v
>>"%VBS%" echo     End If
>>"%VBS%" echo   Loop
>>"%VBS%" echo   f.Close
>>"%VBS%" echo End If
>>"%VBS%" echo Set env = WshShell.Environment("PROCESS")
>>"%VBS%" echo If secret ^<^> "" Then env("SESSION_SECRET") = secret
>>"%VBS%" echo env("PORT") = port
>>"%VBS%" echo WshShell.Run """%PYPATH%"" -m uvicorn app.main:app --host 0.0.0.0 --port " ^& port, 0, False

echo [1/3] Launcher created: %VBS%

REM ---- remove old service if any -----------------------------
sc query %SVCNAME% >nul 2>&1
if not errorlevel 1 (
  echo [2/3] Removing existing service ...
  sc stop %SVCNAME% >nul 2>&1
  timeout /t 2 /nobreak >nul
  sc delete %SVCNAME% >nul 2>&1
  timeout /t 2 /nobreak >nul
) else (
  echo [2/3] No existing service to remove.
)

REM ---- create the service ------------------------------------
REM  binPath runs wscript with our VBS; the VBS launches python hidden.
echo [3/3] Creating service ...
sc create %SVCNAME% binPath= "wscript.exe \"%VBS%\"" start= auto DisplayName= "Task Hub (Task Management System)" >nul
if errorlevel 1 (
  echo [!!] Failed to create service.
  pause
  exit /b 1
)

sc description %SVCNAME% "Task management and document ledger system (port %PORT%)." >nul 2>&1
sc start %SVCNAME% >nul 2>&1

echo.
echo ============================================================
echo   Service installed : %SVCNAME%
echo ============================================================
echo   It will now start automatically when Windows boots.
echo.
echo   Start now    : sc start %SVCNAME%
echo   Stop         : sc stop  %SVCNAME%
echo   Status       : sc query %SVCNAME%
echo   Uninstall    : deploy\uninstall_service.bat
echo.
echo   Wait a few seconds, then open: http://THIS-SERVER-IP:%PORT%
echo ============================================================
echo.
pause
