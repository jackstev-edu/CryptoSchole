#!/usr/bin/env bash
# CryptoSchole launcher for macOS and Linux. Paper trading only.
#   ./launch-cryptoschole.sh            start with Docker and open the dashboard
#   ./launch-cryptoschole.sh --dry-run  check each step without starting anything
#   ./launch-cryptoschole.sh --native   no Docker: run directly on this machine
set -u
cd "$(dirname "$0")" || exit 1

DRYRUN=0
NATIVE=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRYRUN=1 ;;
    --native | --wsl) NATIVE=1 ;;
  esac
done

PORT=8787
if [ -f .env ]; then
  value="$(grep -E '^CRYPTOSCHOLE_PORT=' .env | tail -n 1 | cut -d= -f2- | tr -d '[:space:]')"
  [ -n "${value:-}" ] && PORT="$value"
fi
URL="http://localhost:${PORT}"

say() { printf '  %s\n' "$*"; }
fail() {
  echo
  if [ "$DRYRUN" = 1 ]; then say "[dry-run] A check failed. See the message above."; else say "CryptoSchole did not start. Fix the item marked [x] above and try again."; fi
  exit 1
}
open_url() {
  if command -v open >/dev/null 2>&1; then open "$1"
  elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$1" >/dev/null 2>&1 &
  else say "Open $1 in your browser."; fi
}

echo
say "CryptoSchole  -  Black-Scholes paper trading for Kalshi and Kraken"
say "PAPER MODE: simulated money only."
echo
[ "$DRYRUN" = 1 ] && say "[dry-run] Checking each step. Nothing will be started." && echo

[ -f docker-compose.yml ] || { say "[x] Run this script from inside the CryptoSchole folder."; fail; }
say "[ok] Project folder: $(pwd)"

if [ -f .env ]; then
  say "[ok] Settings file .env found"
elif [ "$DRYRUN" = 1 ]; then
  say "[dry-run] would copy .env.example to .env"
else
  cp .env.example .env || { say "[x] Could not create .env from .env.example."; fail; }
  say "[ok] Created .env from .env.example (no keys are needed)"
fi

if [ -f .env ] && grep -Eiq '^KRAKEN_.*(KEY|SECRET)=.+' .env; then
  say "[x] Your .env contains a Kraken API key or secret."
  say "    CryptoSchole is paper-only and will not start with Kraken credentials."
  say "    Delete the KRAKEN_... lines from .env and launch again."
  [ "$DRYRUN" = 1 ] || fail
fi

if [ "$NATIVE" = 1 ]; then
  if [ "$DRYRUN" = 1 ]; then say "[dry-run] would run scripts/run-native.sh"; echo; say "[dry-run] Finished. Nothing was started."; exit 0; fi
  (sleep 25 && open_url "$URL") &
  exec bash scripts/run-native.sh
fi

if ! command -v docker >/dev/null 2>&1; then
  say "[x] Docker is not installed."
  say "    Install Docker Desktop (macOS) or Docker Engine (Linux), then run this again:"
  say "    https://www.docker.com/products/docker-desktop/"
  say "    No Docker? Run:  ./launch-cryptoschole.sh --native"
  if [ "$DRYRUN" = 1 ]; then echo; say "[dry-run] Finished. Nothing was started."; exit 0; fi
  open_url "https://www.docker.com/products/docker-desktop/"
  fail
fi
say "[ok] Docker is installed"

if ! docker info >/dev/null 2>&1; then
  if [ "$DRYRUN" = 1 ]; then
    say "[dry-run] Docker engine is not running; would start Docker Desktop and wait up to 120 s"
  else
    if [ "$(uname -s)" = "Darwin" ] && [ -d "/Applications/Docker.app" ]; then
      say "[..] Starting Docker Desktop (this can take a minute)"
      open -a Docker
    else
      say "[..] Waiting for the Docker engine. If it is not installed as a service, start it now."
    fi
    waited=0
    until docker info >/dev/null 2>&1; do
      if [ "$waited" -ge 120 ]; then
        echo; say "[x] Docker did not start within 120 seconds. Start Docker, then launch again."; fail
      fi
      sleep 3; waited=$((waited + 3)); printf '.'
    done
    echo
    say "[ok] Docker engine is running"
  fi
else
  say "[ok] Docker engine is running"
fi

if docker compose version >/dev/null 2>&1; then
  say "[ok] docker compose is available"
else
  say "[x] This Docker installation has no 'docker compose' command. Please update Docker."
  [ "$DRYRUN" = 1 ] || fail
fi

if [ "$DRYRUN" = 1 ]; then
  if docker compose config -q >/dev/null 2>&1; then say "[ok] docker-compose.yml is valid"; else say "[x] docker-compose.yml did not validate."; fail; fi
  say "[dry-run] would run: docker compose up -d --build"
  say "[dry-run] would wait for ${URL}/api/health and open ${URL}"
  echo; say "[dry-run] Finished. No containers were started and nothing was changed."
  exit 0
fi

echo
say "[..] Building and starting CryptoSchole."
say "     The first build downloads about 1 GB and takes a few minutes."
echo
if ! docker compose up -d --build; then
  echo
  say "[x] Docker could not build or start CryptoSchole. The messages above say why."
  say "    Check your internet connection and that port ${PORT} is free, then launch again."
  fail
fi

echo
say "[..] Waiting for the engine to report healthy"
waited=0
until curl -fsS --max-time 3 "${URL}/api/health" >/dev/null 2>&1; do
  if [ "$waited" -ge 120 ]; then
    echo
    say "[x] CryptoSchole started but did not become healthy within 120 seconds."
    say "    Last 50 log lines:"
    docker compose logs --tail 50
    fail
  fi
  sleep 2; waited=$((waited + 2)); printf '.'
done
echo
say "[ok] CryptoSchole is running at ${URL}"
open_url "$URL"
echo
say "To stop:  docker compose down   (your paper balances are kept)"
