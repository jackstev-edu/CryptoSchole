# syntax=docker/dockerfile:1
# CryptoSchole: one container, one port (8787). Paper trading only.

# ---- stage 1: build the frontend ---------------------------------------------
# (built once on the build machine's own architecture; the output is plain static files)
FROM --platform=$BUILDPLATFORM node:22-bookworm-slim AS frontend
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund
COPY frontend/ ./
COPY assets/cryptoschole.svg ./public/cryptoschole.svg
RUN npm run build

# ---- stage 2: runtime ----------------------------------------------------------
FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:${PATH}"

RUN apt-get update \
 && apt-get install -y --no-install-recommends curl ca-certificates tini \
 && rm -rf /var/lib/apt/lists/*

# Official kraken-cli (MIT), pinned and checksum-verified. Paper mode needs no account.
ARG KRAKEN_CLI_VERSION=v0.5.1
RUN set -eux; \
    arch="$(uname -m)"; \
    tarball="kraken-cli-${arch}-unknown-linux-gnu.tar.gz"; \
    base="https://github.com/krakenfx/kraken-cli/releases/download/${KRAKEN_CLI_VERSION}"; \
    cd /tmp; \
    curl --proto '=https' --tlsv1.2 -fsSL -o "${tarball}" "${base}/${tarball}"; \
    curl --proto '=https' --tlsv1.2 -fsSL -o "${tarball}.sha256" "${base}/${tarball}.sha256"; \
    sha256sum -c "${tarball}.sha256"; \
    mkdir kraken-x; tar -xzf "${tarball}" -C kraken-x; \
    install -m 0755 "$(find kraken-x -type f -name kraken | head -n 1)" /usr/local/bin/kraken; \
    rm -rf /tmp/kraken-x "/tmp/${tarball}" "/tmp/${tarball}.sha256"; \
    kraken --version

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv

WORKDIR /app/backend
COPY backend/pyproject.toml backend/uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project
COPY backend/cryptoschole ./cryptoschole
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev

COPY config /app/config
COPY --from=frontend /src/frontend/dist /app/frontend/dist

ENV CRYPTOSCHOLE_DATA_DIR=/data \
    CRYPTOSCHOLE_CONFIG_DIR=/app/config \
    CRYPTOSCHOLE_FRONTEND_DIST=/app/frontend/dist \
    CRYPTOSCHOLE_PORT=8787

VOLUME ["/data", "/root/.config/kraken"]
EXPOSE 8787

HEALTHCHECK --interval=10s --timeout=5s --start-period=25s --retries=6 \
  CMD curl -fsS "http://127.0.0.1:${CRYPTOSCHOLE_PORT}/api/health" > /dev/null || exit 1

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "cryptoschole.main"]
