@echo off
rem AgentBox setup for a new PC: tunnels, account sign-in, Chromium, Blender add-on, shortcuts.
cd /d "%~dp0"
if not exist "%~dp0resources\setup\setup.ps1" (
  echo Setup files not found. Extract the whole AgentBox_Clean.zip first, then run SETUP.bat from the extracted folder.
  pause
  exit /b 1
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0resources\setup\setup.ps1" %*
if errorlevel 1 pause
