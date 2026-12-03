@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"
title Assistant.AI - installer

echo ============================================================
echo    Assistant.AI  -  one-click installer
echo ============================================================
echo.

REM ---------- 1. find Python ----------
set "PY="
py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
if not defined PY (
    python -c "import sys" >nul 2>nul && set "PY=python"
)
if not defined PY goto NOPYTHON
for /f "delims=" %%v in ('%PY% -c "import sys;print(sys.version.split()[0])"') do set "PYVER=%%v"
echo [1/4] Python found: %PYVER%

REM ---------- 2. Python packages ----------
echo [2/4] Installing required packages (needs internet, one time only)...
%PY% -m pip install --disable-pip-version-check --quiet --upgrade pip
%PY% -m pip install --disable-pip-version-check --quiet -r requirements.txt
if errorlevel 1 goto PIPFAIL
%PY% -m pip install --disable-pip-version-check --quiet "qrcode>=7.4" "pillow>=10.0"
if errorlevel 1 echo       (QR code picture skipped - the app still works without it)

REM ---------- 3. first-run settings ----------
echo [3/4] Writing first-run settings...
%PY% first_run.py
if errorlevel 1 goto FAIL

REM ---------- 4. desktop shortcut ----------
echo [4/4] Creating desktop shortcut...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ws=New-Object -ComObject WScript.Shell; $lnk=$ws.CreateShortcut([Environment]::GetFolderPath('Desktop')+'\Assistant.AI Agent.lnk'); $lnk.TargetPath='%~dp0run.bat'; $lnk.WorkingDirectory='%~dp0'; $lnk.Description='Assistant.AI Agent'; $lnk.Save()" >nul 2>nul
if exist "%USERPROFILE%\Desktop\Assistant.AI Agent.lnk" echo       Shortcut created on the Desktop.
if not exist "%USERPROFILE%\Desktop\Assistant.AI Agent.lnk" echo       (Could not create the shortcut - use run.bat instead.)

echo.
echo DONE. Starting Assistant.AI...
start "" "%~dp0run.bat"
exit /b 0

:NOPYTHON
echo.
echo Python is not installed on this PC.
echo Trying to install it automatically with winget (this can take a few minutes)...
winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
echo.
echo If Python finished installing: CLOSE this window and run install.bat again.
echo If winget failed: install Python from https://www.python.org/downloads/windows/
echo    (tick "Add python.exe to PATH" during setup), then run install.bat again.
pause
exit /b 1

:PIPFAIL
echo.
echo Could not install the Python packages.
echo Check the internet connection, then run install.bat again.
pause
exit /b 1

:FAIL
echo.
echo Setup failed. Take a screenshot of this window and send it to Ali.
pause
exit /b 1
