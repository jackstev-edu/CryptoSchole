#!/usr/bin/env bash
# Installs or updates CryptoSchole on macOS / Linux, then starts it.
#
#   curl -fsSL https://raw.githubusercontent.com/jackstev-edu/CryptoSchole/main/scripts/install.sh | bash
#
# It puts the app in ~/CryptoSchole (override with CRYPTOSCHOLE_DIR), keeps your
# settings on updates, and runs the launcher (which helps install Docker if needed).
# Paper trading only - no real money can be traded by this app.
set -euo pipefail

REPO="jackstev-edu/CryptoSchole"
REF="${CRYPTOSCHOLE_REF:-main}"
DIR="${CRYPTOSCHOLE_DIR:-$HOME/CryptoSchole}"
NO_LAUNCH="${CRYPTOSCHOLE_NO_LAUNCH:-0}"
NO_GIT="${CRYPTOSCHOLE_NO_GIT:-0}"

say() { printf '  %s\n' "$*"; }
need() { command -v "$1" >/dev/null 2>&1; }

echo
say "CryptoSchole installer  -  paper trading only, no real money."
echo

need curl || { say "[x] curl is required. Install it and run this again."; exit 1; }
need tar || { say "[x] tar is required. Install it and run this again."; exit 1; }

if [ -d "$DIR/.git" ] && need git && [ "$NO_GIT" != 1 ]; then
  say "[..] Updating (git pull) in $DIR"
  git -C "$DIR" pull --ff-only || say "[!] git pull did not succeed (local changes?). Continuing with the current files."
else
  if [ -f "$DIR/docker-compose.yml" ]; then say "[..] Updating CryptoSchole in $DIR"; else say "[..] Installing CryptoSchole in $DIR"; fi
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' EXIT
  curl --proto '=https' --tlsv1.2 -fsSL "https://github.com/${REPO}/archive/refs/heads/${REF}.tar.gz" | tar -xz -C "$tmp"
  src="$(find "$tmp" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
  [ -f "$src/docker-compose.yml" ] || { say "[x] The download did not contain CryptoSchole."; exit 1; }
  mkdir -p "$DIR"
  # Your own files survive updates: .env, keys/, data/ always; config/ once it exists.
  for item in "$src"/* "$src"/.[!.]*; do
    [ -e "$item" ] || continue
    name="$(basename "$item")"
    case "$name" in
      .env | keys | data | .cryptoschole-shortcut-offered) continue ;;
      config) [ -d "$DIR/config" ] && continue ;;
    esac
    rm -rf "${DIR:?}/$name"
    cp -R "$item" "$DIR/$name"
  done
  chmod +x "$DIR/launch-cryptoschole.sh" "$DIR/Launch CryptoSchole.command" "$DIR"/scripts/*.sh 2>/dev/null || true
fi
say "[ok] CryptoSchole is in $DIR"

[ "$NO_LAUNCH" = 1 ] && exit 0
echo
cd "$DIR"
# When piped from curl, stdin is the script itself; give the launcher the terminal for its questions.
if [ -r /dev/tty ]; then exec bash ./launch-cryptoschole.sh "$@" </dev/tty; else exec bash ./launch-cryptoschole.sh "$@"; fi
