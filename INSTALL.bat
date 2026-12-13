@echo off
rem AgentBox from sources: Python and Node.js check, packages, Electron, tunnel, Chromium, shortcuts.
cd /d "%~dp0"
if not exist "%~dp0scripts\install.ps1" (
  echo Setup files not found. Extract the whole archive first, then run INSTALL.bat from the extracted folder.
  pause
  exit /b 1
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install.ps1" %*
if errorlevel 1 pause