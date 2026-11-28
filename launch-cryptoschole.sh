#!/usr/bin/env bash
# CryptoSchole launcher for macOS and Linux. Paper trading only.
#   ./launch-cryptoschole.sh            start and open the dashboard
#   ./launch-cryptoschole.sh --dry-run  check each step without starting or installing anything
#   ./launch-cryptoschole.sh --build    build the app from this folder instead of downloading it
#   ./launch-cryptoschole.sh --pull     download the ready-made app even inside a git clone
#   ./launch-cryptoschole.sh --native   no Docker: run directly on this machine
set -u
cd "$(dirname "$0")" || exit 1

DRYRUN=0
NATIVE=0
SOURCE=""
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRYRUN=1 ;;
    --native | --wsl) NATIVE=1 ;;
    --build) SOURCE=build ;;
    --pull) SOURCE=pull ;;
  esac
done
# A git clone builds from source; an installed copy downloads the ready-made image.
if [ -z "$SOURCE" ]; then
  if [ -e .git ]; then SOURCE=build; else SOURCE=pull; fi
fi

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
ask() { # ask "question"  -> 0 for yes
  local reply=""
  [ -t 0 ] || return 1
  printf '  %s [y/N] ' "$1"
  read -r reply || return 1
  case "$reply" in y | Y | yes | Yes) return 0 ;; *) return 1 ;; esac
}

install_docker() {
  echo
  if [ "$(uname -s)" = "Darwin" ]; then
    if command -v brew >/dev/null 2>&1; then
      say "Docker Desktop is free for personal use. I can install it with Homebrew (about 5 minutes)."
      if ask "Install Docker Desktop now?"; then
        brew install --cask docker || return 1
        return 0
      fi
    fi
    arch="amd64"; [ "$(uname -m)" = "arm64" ] && arch="arm64"
    say "To install Docker Desktop yourself:"
    say "  1. The download starts in your browser now."
    say "  2. Open Docker.dmg and drag Docker into Applications."
    say "  3. Run this launcher again."
    open_url "https://desktop.docker.com/mac/main/${arch}/Docker.dmg"
    return 1
  fi
  say "Docker Engine is free. I can install it with Docker's official script (needs your password for sudo)."
  if ask "Install Docker now?"; then
    curl --proto '=https' --tlsv1.2 -fsSL https://get.docker.com | sh || return 1
    sudo usermod -aG docker "$USER" 2>/dev/null || true
    sudo systemctl enable --now docker 2>/dev/null || true
    if ! docker info >/dev/null 2>&1; then
      say "[!] Docker is installed. Log out and back in (so your user can use it), then run this launcher again."
      return 1
    fi
    return 0
  fi
  say "To install it yourself, see https://docs.docker.com/engine/install/ and run this launcher again."
  return 1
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
  say "[..] Docker is not installed yet. CryptoSchole runs inside it."
  if [ "$DRYRUN" = 1 ]; then
    say "[dry-run] would offer to install Docker"; echo; say "[dry-run] Finished. Nothing was started."; exit 0
  fi
  if ! install_docker; then
    say "    No Docker? You can also run:  ./launch-cryptoschole.sh --native"
    fail
  fi
fi
say "[ok] Docker is installed"

if ! docker info >/dev/null 2>&1; then
  if [ "$DRYRUN" = 1 ]; then
    say "[dry-run] Docker engine is not running; would start Docker Desktop and wait up to 180 s"
  else
    if [ "$(uname -s)" = "Darwin" ] && [ -d "/Applications/Docker.app" ]; then
      say "[..] Starting Docker Desktop (this can take a minute)."
      say "     The first time, click Accept on its terms; you can skip the sign-in."
      open -a Docker
    else
      say "[..] Waiting for the Docker engine. If it is not running as a service, start it now."
    fi
    waited=0
    until docker info >/dev/null 2>&1; do
      if [ "$waited" -ge 180 ]; then
        echo; say "[x] Docker did not start within 180 seconds. Start Docker, then launch again."; fail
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
  if [ "$SOURCE" = pull ]; then
    say "[dry-run] would run: docker compose pull, then docker compose up -d"
    say "[dry-run] (falls back to a local build if the download is not available)"
  else
    say "[dry-run] would run: docker compose up -d --build"
  fi
  say "[dry-run] would wait for ${URL}/api/health and open ${URL}"
  echo; say "[dry-run] Finished. No containers were started and nothing was changed."
  exit 0
fi

echo
started=0
if [ "$SOURCE" = pull ]; then
  say "[..] Downloading the newest CryptoSchole (about 300 MB the first time, seconds after that)"
  echo
  if docker compose pull; then
    docker compose up -d --no-build && started=1
  else
    image="$(docker compose config --images 2>/dev/null | head -n 1)"
    if [ -n "$image" ] && docker image inspect "$image" >/dev/null 2>&1; then
      say "[!] Could not check for a newer version (offline?). Starting the copy you already have."
      docker compose up -d --no-build && started=1
    else
      say "[!] The ready-made download is not available right now. Building it on this machine instead."
      SOURCE=build
    fi
  fi
fi
if [ "$SOURCE" = build ] && [ "$started" = 0 ]; then
  say "[..] Building and starting CryptoSchole on this machine."
  say "     The first build downloads about 1 GB and takes a few minutes."
  echo
  docker compose up -d --build && started=1
fi
if [ "$started" = 0 ]; then
  echo
  say "[x] Docker could not start CryptoSchole. The messages above say why."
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
say "To stop:    docker compose down          (your paper balances are kept)"
say "To update:  bash scripts/install.sh"
