@echo off
rem ---------------------------------------------------------------
rem  One-click launcher (ASCII only, CRLF line endings).
rem  Usage: scripts\run_dev.cmd [ -Bootstrap ] [ -Force ] [ -Clean ] [ -Stop ]
rem  Exit codes: 0 ok / 1 failed (rolled back) / 2 partial / 3 lock held
rem  Chinese text lives in run_dev.ps1 (UTF-8 with BOM) instead,
rem  because cmd.exe reads .cmd files in the OEM code page.
rem ---------------------------------------------------------------
chcp 65001 >nul 2>&1
setlocal
set "SCRIPT_DIR=%~dp0"
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1

powershell -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT_DIR%run_dev.ps1" %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
  echo.
  if "%RC%"=="2" (
    echo [WARN] partial startup: web is up, compute service is not ready.
  ) else if "%RC%"=="3" (
    echo [WARN] another run_dev is starting ^(dev.lock held^).
  ) else (
    echo [ERROR] startup failed, see messages above.
  )
)
endlocal & exit /b %RC%
