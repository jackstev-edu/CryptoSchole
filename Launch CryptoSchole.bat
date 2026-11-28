@echo off
rem ============================================================================
rem  CryptoSchole launcher (Windows). Double-click to start the dashboard.
rem  Paper trading only - no real money can be traded by this app.
rem
rem  Options:
rem    --dry-run   check every step without starting anything (used in CI)
rem    --wsl       Docker-free fallback: run natively inside WSL Ubuntu
rem ============================================================================
setlocal EnableExtensions EnableDelayedExpansion
title CryptoSchole
cd /d "%~dp0"

set "DRYRUN=0"
set "WSLMODE=0"
for %%A in (%*) do (
  if /i "%%~A"=="--dry-run" set "DRYRUN=1"
  if /i "%%~A"=="--wsl" set "WSLMODE=1"
)

set "PORT=8787"
if exist ".env" (
  for /f "usebackq tokens=1,* delims==" %%K in (".env") do (
    if /i "%%K"=="CRYPTOSCHOLE_PORT" if not "%%L"=="" set "PORT=%%L"
  )
)
set "URL=http://localhost:%PORT%"
set "MARKER=%~dp0.cryptoschole-shortcut-offered"

echo.
echo   CryptoSchole  -  Black-Scholes paper trading for Kalshi and Kraken
echo   PAPER MODE: simulated money only.
echo.
if "%DRYRUN%"=="1" echo   [dry-run] Checking each step. Nothing will be started.& echo.

rem ---- step 1: project files --------------------------------------------------
if not exist "docker-compose.yml" (
  echo   [x] This launcher must stay inside the CryptoSchole folder.
  echo       I could not find docker-compose.yml next to it.
  goto :fail
)
echo   [ok] Project folder: "%CD%"

rem ---- step 2: .env -----------------------------------------------------------
if exist ".env" (
  echo   [ok] Settings file .env found
) else (
  if "%DRYRUN%"=="1" (
    echo   [dry-run] would copy .env.example to .env
  ) else (
    copy /y ".env.example" ".env" >nul
    if errorlevel 1 (
      echo   [x] Could not create .env from .env.example.
      goto :fail
    )
    echo   [ok] Created .env from .env.example ^(no keys are needed^)
  )
)

rem A Kraken credential must never be configured: the app would refuse to start.
if exist ".env" (
  findstr /r /i /c:"^KRAKEN_.*KEY=..*" /c:"^KRAKEN_.*SECRET=..*" ".env" >nul 2>&1
  if not errorlevel 1 (
    echo   [x] Your .env contains a Kraken API key or secret.
    echo       CryptoSchole is paper-only and will not start with Kraken credentials.
    echo       Open .env, delete the KRAKEN_... lines, save, and launch again.
    if "%DRYRUN%"=="0" goto :fail
  )
)

if "%WSLMODE%"=="1" goto :wsl

rem ---- step 3: Docker installed? ----------------------------------------------
set "DD_EXE="
for %%P in (
  "%ProgramFiles%\Docker\Docker\Docker Desktop.exe"
  "%LOCALAPPDATA%\Programs\DockerDesktop\Docker Desktop.exe"
  "%LOCALAPPDATA%\Docker\Docker Desktop.exe"
  "%ProgramW6432%\Docker\Docker\Docker Desktop.exe"
) do (
  if not defined DD_EXE if exist "%%~P" set "DD_EXE=%%~P"
)

where docker >nul 2>&1
if errorlevel 1 (
  rem docker.exe is not on PATH; Docker Desktop keeps a copy next to itself.
  if defined DD_EXE (
    for %%D in ("!DD_EXE!") do set "PATH=%%~dpDresources\bin;!PATH!"
  )
)
where docker >nul 2>&1
if errorlevel 1 (
  echo   [x] Docker Desktop is not installed.
  echo.
  echo       CryptoSchole runs inside Docker so that it works the same on every PC.
  echo       1. Install Docker Desktop ^(free for personal use^) from the page that opens now.
  echo       2. Restart your PC if the installer asks.
  echo       3. Double-click "Launch CryptoSchole.bat" again.
  echo.
  echo       No Docker? Run:  "Launch CryptoSchole.bat" --wsl
  if "%DRYRUN%"=="1" (
    echo   [dry-run] would open https://www.docker.com/products/docker-desktop/
    goto :dryrun_done
  )
  start "" "https://www.docker.com/products/docker-desktop/"
  goto :fail
)
echo   [ok] Docker is installed

rem ---- step 4: Docker engine running? -----------------------------------------
docker info >nul 2>&1
if not errorlevel 1 goto :engine_ok

if "%DRYRUN%"=="1" (
  if defined DD_EXE (
    echo   [dry-run] Docker engine is not running; would start "!DD_EXE!" and wait up to 120 s
  ) else (
    echo   [dry-run] Docker engine is not running and Docker Desktop.exe was not found in the standard places
  )
  goto :compose_check
)
if not defined DD_EXE (
  echo   [x] Docker is installed but its engine is not running, and I could not find
  echo       "Docker Desktop.exe" to start it. Please start Docker Desktop from the
  echo       Start menu, wait until it says "Engine running", then launch again.
  goto :fail
)
echo   [..] Starting Docker Desktop ^(this can take a minute^)
start "" "!DD_EXE!"
set /a WAITED=0
:wait_engine
docker info >nul 2>&1
if not errorlevel 1 goto :engine_ok
if !WAITED! geq 120 (
  echo.
  echo   [x] Docker Desktop did not finish starting within 120 seconds.
  echo       Open Docker Desktop, wait for "Engine running", then launch again.
  echo       If it asks to enable WSL 2 or virtualization, accept and restart your PC.
  goto :fail
)
ping -n 4 127.0.0.1 >nul
set /a WAITED+=3
<nul set /p "=."
goto :wait_engine

:engine_ok
echo   [ok] Docker engine is running

:compose_check
docker compose version >nul 2>&1
if errorlevel 1 (
  echo   [x] This Docker installation has no "docker compose" command.
  echo       Please update Docker Desktop to a current version.
  if "%DRYRUN%"=="0" goto :fail
) else (
  echo   [ok] docker compose is available
)

if "%DRYRUN%"=="1" (
  docker compose config -q >nul 2>&1
  if errorlevel 1 (
    echo   [x] docker-compose.yml did not validate.
    goto :fail
  )
  echo   [ok] docker-compose.yml is valid
  echo   [dry-run] would run: docker compose up -d --build
  echo   [dry-run] would wait for %URL%/api/health and open %URL%
  goto :dryrun_done
)

rem ---- step 5: build and start ------------------------------------------------
echo.
echo   [..] Building and starting CryptoSchole.
echo        The first build downloads about 1 GB and takes a few minutes.
echo        Later starts take a few seconds.
echo.
docker compose up -d --build
if errorlevel 1 (
  echo.
  echo   [x] Docker could not build or start CryptoSchole.
  echo       The messages above say why. Common fixes:
  echo         - check your internet connection and launch again
  echo         - make sure nothing else is using port %PORT%
  echo         - in Docker Desktop choose Troubleshoot, then Restart
  goto :fail
)

rem ---- step 6: wait for health ------------------------------------------------
echo.
echo   [..] Waiting for the engine to report healthy
set /a WAITED=0
:wait_health
call :check_health
if not errorlevel 1 goto :healthy
if !WAITED! geq 120 (
  echo.
  echo   [x] CryptoSchole started but did not become healthy within 120 seconds.
  echo       Last 50 log lines:
  echo   ----------------------------------------------------------------------
  docker compose logs --tail 50
  echo   ----------------------------------------------------------------------
  goto :fail
)
ping -n 3 127.0.0.1 >nul
set /a WAITED+=2
<nul set /p "=."
goto :wait_health

:healthy
echo.
echo   [ok] CryptoSchole is running at %URL%

rem ---- step 7: open the browser -----------------------------------------------
start "" "%URL%"

rem ---- step 8: offer a desktop shortcut once ----------------------------------
if exist "%MARKER%" goto :done
> "%MARKER%" echo offered
echo.
choice /c YN /n /t 30 /d N /m "  Put a CryptoSchole icon on your desktop and Start menu? [Y/N] "
if errorlevel 2 goto :done
if errorlevel 1 (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install-shortcut.ps1"
)

:done
echo.
echo   To stop:  double-click "Stop CryptoSchole.bat"   ^(your paper balances are kept^)
echo   This window can be closed.
echo.
ping -n 6 127.0.0.1 >nul
endlocal
exit /b 0

rem ---- Docker-free fallback ---------------------------------------------------
:wsl
where wsl >nul 2>&1
if errorlevel 1 (
  echo   [x] WSL is not installed. In an administrator PowerShell run:  wsl --install -d Ubuntu
  echo       then restart your PC and try again.
  if "%DRYRUN%"=="1" goto :dryrun_done
  goto :fail
)
echo   [ok] WSL is installed
if "%DRYRUN%"=="1" (
  echo   [dry-run] would run scripts/run-native.sh inside the default WSL distribution
  goto :dryrun_done
)
echo   [..] Starting CryptoSchole inside WSL. The first run installs uv, Node and kraken-cli
echo        into your WSL home folder. Keep this window open; press Ctrl+C to stop.
echo.
start "" /b cmd /c "ping -n 40 127.0.0.1 >nul & start %URL%"
wsl.exe --cd "%CD%" -e bash scripts/run-native.sh
if errorlevel 1 (
  echo.
  echo   [x] The WSL run ended with an error. If the message says "no installed
  echo       distributions", run:  wsl --install -d Ubuntu
  goto :fail
)
endlocal
exit /b 0

:check_health
where curl >nul 2>&1
if errorlevel 1 (
  powershell -NoProfile -Command "try { $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 '%URL%/api/health'; if ($r.StatusCode -eq 200) { exit 0 } else { exit 1 } } catch { exit 1 }" >nul 2>&1
) else (
  curl -fsS --max-time 3 "%URL%/api/health" >nul 2>&1
)
exit /b %errorlevel%

:dryrun_done
echo.
echo   [dry-run] Finished. No containers were started and nothing was changed.
endlocal
exit /b 0

:fail
echo.
if "%DRYRUN%"=="1" (
  echo   [dry-run] A check failed. See the message above.
) else (
  echo   CryptoSchole did not start. Fix the item marked [x] above and try again.
  echo   Press any key to close this window.
  pause >nul
)
endlocal
exit /b 1
