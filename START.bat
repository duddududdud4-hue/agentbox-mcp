@echo off
rem Opens AgentBox installed from sources by INSTALL.bat.
cd /d "%~dp0"
if not exist "%~dp0source\electron\node_modules\electron\dist\electron.exe" (
  echo AgentBox is not installed yet. Run INSTALL.bat first.
  pause
  exit /b 1
)
start "" "%~dp0source\electron\node_modules\electron\dist\electron.exe" "%~dp0source\electron"