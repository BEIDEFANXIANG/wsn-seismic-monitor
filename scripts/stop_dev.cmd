@echo off
rem One-click stop: dev.json first, then port sweep (see run_dev.ps1 -Stop).
chcp 65001 >nul 2>&1
setlocal
set "SCRIPT_DIR=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT_DIR%run_dev.ps1" -Stop
set "RC=%ERRORLEVEL%"
endlocal & exit /b %RC%
