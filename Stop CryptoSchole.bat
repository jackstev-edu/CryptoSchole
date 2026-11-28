@echo off
rem Stops CryptoSchole. Data volumes (ledger and paper balances) are kept.
setlocal EnableExtensions
title Stop CryptoSchole
cd /d "%~dp0"

where docker >nul 2>&1
if errorlevel 1 (
  for %%P in (
    "%ProgramFiles%\Docker\Docker\resources\bin"
    "%LOCALAPPDATA%\Programs\DockerDesktop\resources\bin"
  ) do if exist "%%~P\docker.exe" set "PATH=%%~P;%PATH%"
)
where docker >nul 2>&1
if errorlevel 1 (
  echo   Docker is not installed, so CryptoSchole is not running in Docker.
  goto :end
)
docker info >nul 2>&1
if errorlevel 1 (
  echo   Docker is not running, so CryptoSchole is already stopped.
  goto :end
)
echo   Stopping CryptoSchole ^(your ledger and paper balances are kept^) ...
docker compose down
if errorlevel 1 (
  echo   Docker reported a problem while stopping. See the message above.
) else (
  echo   Stopped. Double-click "Launch CryptoSchole.bat" to start again.
)

:end
echo.
ping -n 4 127.0.0.1 >nul
endlocal
exit /b 0
