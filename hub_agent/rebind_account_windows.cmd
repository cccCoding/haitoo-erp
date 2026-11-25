@echo off
setlocal
set "HAITOO_CONNECTOR=%~dp0HaitooHubAgent\HaitooHubAgent.exe"
if not exist "%HAITOO_CONNECTOR%" (
  echo Haitoo Hub connector was not found. Extract the entire ZIP and run this tool from the extracted folder.
  pause
  exit /b 1
)
start "" "%HAITOO_CONNECTOR%" rebind-account
