@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === Assistant.AI PC Agent: build ===
where python >nul 2>nul
if errorlevel 1 (
  echo Python not found. Install Python from python.org and tick "Add python.exe to PATH".
  pause & exit /b 1
)
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
if errorlevel 1 ( echo pip install failed & pause & exit /b 1 )
python -m PyInstaller --noconfirm --clean --onefile --windowed --name AssistantAI-Agent --collect-all cryptography --collect-all qrcode --hidden-import PIL.ImageTk assistant_agent.py
if errorlevel 1 ( echo Build failed & pause & exit /b 1 )
if not exist "%LOCALAPPDATA%\AssistantAI" mkdir "%LOCALAPPDATA%\AssistantAI"
copy /Y dist\AssistantAI-Agent.exe "%LOCALAPPDATA%\AssistantAI\AssistantAI-Agent.exe" >nul
powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\Assistant.AI Agent.lnk'); $s.TargetPath=$env:LOCALAPPDATA+'\AssistantAI\AssistantAI-Agent.exe'; $s.Save()"
echo.
echo DONE. EXE: %CD%\dist\AssistantAI-Agent.exe
echo A shortcut "Assistant.AI Agent" was added to your Desktop.
pause
