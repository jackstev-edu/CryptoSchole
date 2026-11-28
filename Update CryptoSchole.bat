@echo off
rem Updates CryptoSchole to the newest version and restarts it.
rem Your settings (.env, config, keys), ledger and paper balances are kept.
setlocal EnableExtensions
title Update CryptoSchole
set "HERE=%~dp0"
cd /d "%HERE%"
rem The next line is ONE line on purpose: the update replaces this very file while it
rem runs, and cmd reads batch files line by line. Nothing may follow it.
powershell -NoProfile -ExecutionPolicy Bypass -File "%HERE%scripts\install.ps1" -Update %* || (echo. & echo   The update stopped. Read the message above, then try again. & echo   Press any key to close this window. & pause >nul) & exit /b
