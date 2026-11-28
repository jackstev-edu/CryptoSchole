@echo off
rem ============================================================================
rem  CryptoSchole installer for Windows - the only file you need to download.
rem  Double-click it. It downloads CryptoSchole into your user folder, installs
rem  Docker Desktop if you do not have it (it asks first), and opens the dashboard.
rem  Paper trading only - no real money can be traded by this app.
rem ============================================================================
setlocal EnableExtensions
title Install CryptoSchole
set "CS_HERE=%~dp0"
set "CS_ARGS=%*"
rem The copy attached to a release has its version written on the next line by the Release
rem workflow, so that file installs exactly that release. Empty here = the newest release.
set "CS_REF="

where powershell >nul 2>&1
if errorlevel 1 (
  echo   Windows PowerShell was not found. CryptoSchole needs Windows 10 or 11.
  pause
  exit /b 1
)

rem Everything from here to the end is ONE logical line on purpose: when this file sits
rem inside an installed copy, the update replaces it while it runs, and cmd reads batch
rem files line by line. Nothing may follow it.
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference='Stop';" ^
  "$extra = @{}; if ($env:CS_ARGS -match '--dry-run') { $extra['DryRun'] = $true };" ^
  "if ($env:CS_REF) { $extra['Ref'] = $env:CS_REF }; $from = if ($env:CS_REF) { $env:CS_REF } else { 'main' };" ^
  "$local = Join-Path $env:CS_HERE 'scripts\install.ps1';" ^
  "if (Test-Path -LiteralPath $local) { & $local -Update @extra; exit $LASTEXITCODE }" ^
  "try { [Net.ServicePointManager]::SecurityProtocol = 'Tls12' } catch { };" ^
  "try { $code = (Invoke-WebRequest -UseBasicParsing ('https://raw.githubusercontent.com/jackstev-edu/CryptoSchole/' + $from + '/scripts/install.ps1')).Content }" ^
  "catch { Write-Host '  [x] Could not reach GitHub. Check your internet connection and try again.'; exit 1 };" ^
  "& ([scriptblock]::Create($code)) @extra; exit $LASTEXITCODE" || (echo. & echo   The installer stopped. Read the message above, then run it again. & echo   Press any key to close this window. & pause >nul) & exit /b
