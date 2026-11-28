#!/usr/bin/env bash
# Installs or updates CryptoSchole on macOS / Linux, then starts it.
#
#   curl -fsSL https://github.com/jackstev-edu/CryptoSchole/releases/latest/download/install-cryptoschole.sh | bash
#
# It puts the newest RELEASE of the app in ~/CryptoSchole (override with CRYPTOSCHOLE_DIR),
# keeps your settings on updates, and runs the launcher (which helps install Docker if
# needed). A release is a fixed, tested version; set CRYPTOSCHOLE_REF to choose another
# (a tag such as v0.2.0, or a branch).
# Paper trading only - no real money can be traded by this app.
set -euo pipefail

REPO="jackstev-edu/CryptoSchole"
# The copy attached to a release has its version written on the next line by the Release
# workflow, so that file installs exactly that release. Empty here = the newest release.
PINNED_REF=""
REF="${CRYPTOSCHOLE_REF:-$PINNED_REF}"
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
  if [ -z "$REF" ]; then
    # .../releases/latest redirects to .../releases/tag/<tag>: no API token, no rate limit.
    latest="$(curl --proto '=https' --tlsv1.2 -fsSLI -o /dev/null -w '%{url_effective}' "https://github.com/${REPO}/releases/latest" 2>/dev/null || true)"
    case "$latest" in
      */releases/tag/*) REF="${latest##*/}" ;;
      *) say "[!] Could not find a published release (offline, or none yet). Using the development version."; REF="main" ;;
    esac
  fi
  case "$REF" in *[!A-Za-z0-9._/-]*) say "[x] '$REF' is not a valid version."; exit 1 ;; esac
  if [ -f "$DIR/docker-compose.yml" ]; then say "[..] Updating to CryptoSchole $REF in $DIR"; else say "[..] Installing CryptoSchole $REF in $DIR"; fi
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' EXIT
  curl --proto '=https' --tlsv1.2 -fsSL "https://github.com/${REPO}/archive/${REF}.tar.gz" | tar -xz -C "$tmp"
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
