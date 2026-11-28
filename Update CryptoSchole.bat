@echo off
rem Updates CryptoSchole to the newest version and restarts it.
rem Your settings (.env, config, keys), ledger and paper balances are kept.
setlocal EnableExtensions
title Update CryptoSchole
set "HERE=%~dp0"
cd /d "%HERE%"
powershell -NoProfile -ExecutionPolicy Bypass -File "%HERE%scripts\install.ps1" -Update %*
set "RC=%errorlevel%"
if not "%RC%"=="0" (
  echo.
  echo   The update stopped. Read the message above, then try again.
  echo   Press any key to close this window.
  pause >nul
)
endlocal & exit /b %RC%
