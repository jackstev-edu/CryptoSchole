#!/usr/bin/env bash
# Run CryptoSchole without Docker (WSL Ubuntu, Linux, macOS, Codespaces).
# Installs what is missing into the user's home folder: uv, Node (if absent) and kraken-cli.
#   scripts/run-native.sh            install, build, run
#   scripts/run-native.sh --setup    install and build only (devcontainer postCreate)
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd)"

SETUP_ONLY=0
[ "${1:-}" = "--setup" ] && SETUP_ONLY=1

KRAKEN_CLI_VERSION="${KRAKEN_CLI_VERSION:-v0.5.1}"
NODE_VERSION="${NODE_VERSION:-v22.12.0}"
LOCAL_BIN="$HOME/.local/bin"
# Everything this script builds or writes lives in the Linux home folder, never inside the
# project. Under WSL the project is on the Windows drive, where a Linux virtualenv,
# node_modules and SQLite's write-ahead log are slow, unreliable, or collide with Windows copies.
STATE="${CRYPTOSCHOLE_HOME:-$HOME/.local/share/cryptoschole}"
mkdir -p "$LOCAL_BIN" "$STATE"
export PATH="$LOCAL_BIN:$HOME/.cargo/bin:$STATE/node/bin:$PATH"
export UV_PROJECT_ENVIRONMENT="$STATE/venv"
export CRYPTOSCHOLE_DATA_DIR="${CRYPTOSCHOLE_DATA_DIR:-$STATE/data}"
export CRYPTOSCHOLE_FRONTEND_DIST="$STATE/frontend/dist"

say() { printf '  %s\n' "$*"; }
need() { command -v "$1" >/dev/null 2>&1; }

need curl || { say "[x] curl is required. On Ubuntu: sudo apt-get install -y curl ca-certificates"; exit 1; }

# A Kraken credential in the environment would make the app refuse to start; say so early.
if env | grep -Eiq '^KRAKEN_.*(KEY|SECRET)=.+'; then
  say "[x] A Kraken API key or secret is set in this shell. CryptoSchole is paper-only."
  say "    Unset it (for example: unset KRAKEN_API_KEY KRAKEN_API_SECRET) and run again."
  exit 1
fi

[ -f .env ] || cp .env.example .env

# ---- uv ----------------------------------------------------------------------
if ! need uv; then
  say "[..] Installing uv (Python package manager)"
  curl --proto '=https' --tlsv1.2 -LsSf https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 sh >/dev/null
fi
say "[ok] $(uv --version)"

# ---- kraken-cli (paper trading engine) ----------------------------------------
if ! need kraken; then
  os="$(uname -s)"; arch="$(uname -m)"
  case "$os" in
    Linux) target="${arch}-unknown-linux-gnu" ;;
    Darwin) [ "$arch" = "arm64" ] && arch="aarch64"; target="${arch}-apple-darwin" ;;
    *) target="" ;;
  esac
  if [ -n "$target" ]; then
    say "[..] Installing kraken-cli ${KRAKEN_CLI_VERSION} (paper trading needs no account)"
    tmp="$(mktemp -d)"
    tarball="kraken-cli-${target}.tar.gz"
    base="https://github.com/krakenfx/kraken-cli/releases/download/${KRAKEN_CLI_VERSION}"
    curl --proto '=https' --tlsv1.2 -fsSL -o "$tmp/$tarball" "$base/$tarball"
    curl --proto '=https' --tlsv1.2 -fsSL -o "$tmp/$tarball.sha256" "$base/$tarball.sha256"
    expected="$(cut -d' ' -f1 "$tmp/$tarball.sha256")"
    if need sha256sum; then actual="$(sha256sum "$tmp/$tarball" | cut -d' ' -f1)"; else actual="$(shasum -a 256 "$tmp/$tarball" | cut -d' ' -f1)"; fi
    if [ "$expected" != "$actual" ]; then say "[x] kraken-cli checksum mismatch; not installing."; rm -rf "$tmp"; exit 1; fi
    mkdir "$tmp/x" && tar -xzf "$tmp/$tarball" -C "$tmp/x"
    install -m 0755 "$(find "$tmp/x" -type f -name kraken | head -n 1)" "$LOCAL_BIN/kraken"
    rm -rf "$tmp"
  else
    say "[!] kraken-cli has no build for this system; the Kraken venue will use the built-in simulator."
  fi
fi
need kraken && say "[ok] $(kraken --version)"

# ---- Node (only to build the frontend) -----------------------------------------
if ! need npm; then
  os="$(uname -s | tr '[:upper:]' '[:lower:]')"; arch="$(uname -m)"
  case "$arch" in x86_64) narch="x64" ;; aarch64 | arm64) narch="arm64" ;; *) narch="" ;; esac
  if [ -n "$narch" ]; then
    say "[..] Installing Node ${NODE_VERSION} (only used to build the dashboard)"
    dest="$STATE/node"
    mkdir -p "$dest"
    curl --proto '=https' --tlsv1.2 -fsSL "https://nodejs.org/dist/${NODE_VERSION}/node-${NODE_VERSION}-${os}-${narch}.tar.gz" | tar -xz --strip-components=1 -C "$dest"
  fi
fi

# ---- build ---------------------------------------------------------------------
say "[..] Installing Python dependencies"
(cd backend && uv sync --frozen --no-dev >/dev/null 2>&1 || uv sync --no-dev)

if need npm; then
  # Rebuild only when the dashboard's sources changed since the last build.
  stamp="$(cd frontend && find src index.html package.json package-lock.json vite.config.ts -type f -exec cksum {} + | cksum | cut -d' ' -f1)"
  if [ ! -f "$STATE/frontend/dist/index.html" ] || [ "$(cat "$STATE/frontend/.stamp" 2>/dev/null)" != "$stamp" ]; then
    say "[..] Building the dashboard (about a minute the first time)"
    mkdir -p "$STATE/frontend"
    (cd frontend && tar -cf - --exclude=node_modules --exclude=dist --exclude=test-results .) | tar -xf - -C "$STATE/frontend"
    mkdir -p "$STATE/frontend/public" && cp assets/cryptoschole.svg "$STATE/frontend/public/cryptoschole.svg"
    if (cd "$STATE/frontend" && npm ci --no-audit --no-fund >"$STATE/npm.log" 2>&1 && npm run build >>"$STATE/npm.log" 2>&1); then
      echo "$stamp" > "$STATE/frontend/.stamp"
    else
      say "[!] The dashboard build failed (details: $STATE/npm.log). The API will still run."
    fi
  fi
  [ -f "$STATE/frontend/dist/index.html" ] && say "[ok] Dashboard built"
else
  say "[!] npm is not available, so the dashboard could not be built. The API will still run."
fi

[ "$SETUP_ONLY" = 1 ] && { say "[ok] Setup complete."; exit 0; }

# ---- run -----------------------------------------------------------------------
PORT="$(grep -E '^CRYPTOSCHOLE_PORT=' .env | tail -n 1 | cut -d= -f2- | tr -d '[:space:]' || true)"
PORT="${PORT:-8787}"
export CRYPTOSCHOLE_PORT="$PORT"
export CRYPTOSCHOLE_CONFIG_DIR="${CRYPTOSCHOLE_CONFIG_DIR:-$ROOT/config}"
say "[ok] Starting CryptoSchole at http://localhost:${PORT}   (Ctrl+C to stop)"
cd backend
exec uv run --no-dev python -m cryptoschole.main
