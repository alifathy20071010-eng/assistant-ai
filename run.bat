@echo off
cd /d "%~dp0"
set "PYW="
where pythonw >nul 2>nul && set "PYW=pythonw"
if not defined PYW (
    where pyw >nul 2>nul && set "PYW=pyw -3"
)
if not defined PYW (
    where python >nul 2>nul && set "PYW=python"
)
if not defined PYW (
    echo Python is not installed yet. Run install.bat first.
    pause
    exit /b 1
)
start "" %PYW% assistant_agent.py
exit /b 0
