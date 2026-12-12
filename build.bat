@echo off
rem ====================================================================
rem  PreSpool - one-click build.  Created by rhshourav.
rem
rem  Finds a real python.org Python 3.11+ (MSYS2/MinGW Python is skipped),
rem  creates a venv, installs requirements.txt, and builds dist\PreSpool.exe.
rem
rem  Usage:   build.bat            (pauses at the end)
rem           build.bat nopause    (no pause, for scripts)
rem  From PowerShell:   .\build.bat
rem ====================================================================
setlocal EnableExtensions
cd /d "%~dp0"
title PreSpool build

set "PYCHECK=import sys,sysconfig; sys.exit(0 if sysconfig.get_platform().startswith('win') and sys.version_info[:2]>=(3,11) else 1)"
set "PY="
set "RC=0"

echo.
echo [0/3] Looking for Python 3.11 or newer (python.org build)...
call :try py -3.13
call :try py -3.12
call :try py -3.14
call :try py -3.11
call :try "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
call :try "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
call :try "%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
call :try "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
call :try "%ProgramFiles%\Python313\python.exe"
call :try "%ProgramFiles%\Python312\python.exe"
call :try "%ProgramFiles%\Python314\python.exe"
call :try python
if not defined PY goto :nopython
echo       Using: %PY%

set "VPY=%~dp0venv\Scripts\python.exe"

rem A leftover venv built from an unusable Python is deleted and rebuilt.
if exist "%VPY%" "%VPY%" -c "%PYCHECK%" >nul 2>&1 || rmdir /s /q "%~dp0venv"

if exist "%VPY%" goto :have_venv
echo [1/3] Creating virtual environment (venv)...
%PY% -m venv "%~dp0venv"
if errorlevel 1 goto :fail
:have_venv

echo [2/3] Installing dependencies...
"%VPY%" -m pip install --upgrade pip >nul 2>&1
"%VPY%" -m pip install -r "%~dp0requirements.txt"
if errorlevel 1 goto :fail

echo [3/3] Building dist\PreSpool.exe ...
"%VPY%" "%~dp0build_exe.py"
if errorlevel 1 goto :fail
if not exist "%~dp0dist\PreSpool.exe" goto :fail

echo.
echo  Success: %~dp0dist\PreSpool.exe
goto :end

:nopython
echo.
echo  No usable Python found. This PC has none, or only MSYS2/MinGW Python,
echo  which cannot install pywin32 or PyMuPDF.
echo  Install the official one, then CLOSE this window, open a new one
echo  and run build.bat again:
echo.
echo      winget install Python.Python.3.13
echo.
set "RC=1"
goto :end

:fail
echo.
echo  Build failed. Read the messages above for the cause.
set "RC=1"

:end
if /i not "%~1"=="nopause" pause
exit /b %RC%

rem ---- :try <python command...>  sets PY to the first command that passes the check
:try
if defined PY exit /b 0
%* -c "%PYCHECK%" >nul 2>&1
if not errorlevel 1 set "PY=%*"
exit /b 0
