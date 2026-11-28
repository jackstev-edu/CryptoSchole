# Decisions

Choices made while building CryptoSchole without a human in the loop, and every
place where the live documentation contradicted the build brief. Live docs win.
Facts were checked against the live APIs on **28 Nov 2026**.

## Where the live docs / live APIs differed from the brief

| # | Brief said | What is actually true | What we did |
|---|---|---|---|
| 1 | Kalshi's legacy `/portfolio/orders` is "being deprecated" | The legacy write endpoints are **removed** and answer `410 Gone` (`deprecated_v1_order_endpoint`) | Demo adapter only uses the V2 paths `/portfolio/events/orders[...]` |
| 2 | `GET /markets?status=open` | The *filter* is `open` / `settled`, but market objects carry `status: "active"` / `"finalized"` | Parser accepts both vocabularies |
| 3 | Contract counts are integers | Counts are fixed-point strings with 2 decimals (`"12.26"`); fractional contracts trade | Quantities are `Decimal`, quantized to 0.01 |
| 4 | Fee = `ceil_to_cent(0.07·C·P·(1−P))` | The trade fee is rounded up to `$0.000001`, then a *rounding fee* aligns the balance to the member's precision (`$0.01` for non-direct members) with a per-order accumulator | We charge `ceil_to_cent` on each order's total (the brief's formula). It equals the documented result for a single-fill order and is an upper bound otherwise — conservative for a paper engine |
| 5 | Fee multipliers "from series metadata where available" | Every series has `fee_type` (`quadratic`, `quadratic_with_maker_fees`, `quadratic_with_combo_maker_fees`, `flat`) and `fee_multiplier` | Taker rate = `0.07 × fee_multiplier`; maker rate = `0.0175 × multiplier` only for the maker-fee types (×2 for combo); otherwise makers pay 0 |
| 6 | Poll order books per market | `GET /markets/orderbooks?tickers=…` returns up to 100 books per call, keyless | Used for all near-the-money strikes of an event in one request |
| 7 | "Check whether trades and candlesticks are public" | Both are public: `GET /markets/trades`, `GET /series/{s}/markets/{t}/candlesticks` | Trades drive pessimistic maker fills; candlesticks drive the backtest |
| 8 | 15-minute strike is "unknown until that window closes" | Kalshi opens the market at the start of the window and publishes the strike in `floor_strike` (`strike_type: greater_or_equal`) | We use `floor_strike` when present and fall back to our own 60 s average (and to a two-average model before the window closes) |
| 9 | Sub-cent ticks "near 0 and 1" | True for some series only: `KXBTC15M` is `tapered_deci_cent` (0.1¢ below 10¢ and above 90¢); hourlies are `linear_cent` | Tick size is read per market from `price_ranges[].step` |
| 10 | — | Settled markets expose `expiration_value` (the actual 60 s BRTI average) | Stored per settlement and compared with our proxy average: the **proxy basis** is measured, not assumed |
| 11 | — | Public REST responses are cached (`Cache-Control: max-age=5`) | Default book poll is 4 s; faster polling would only re-read the cache |
| 12 | Install kraken-cli with `curl … installer.sh \| sh` | Works, but is unpinned | The Dockerfile downloads the **pinned v0.5.1 tarball and verifies its SHA-256** (`KRAKEN_CLI_VERSION` build arg to change) |
| 13 | Forbid `kraken order …` | Inside a paper workspace `kraken order buy` is *simulated*, but with no workspace (or a live one) it is real | Still forbidden outright. We only use the `paper` verbs, which always simulate |
| 14 | Start `Docker Desktop.exe` "from its standard install path" | Current Docker Desktop also installs per-user under `%LOCALAPPDATA%\Programs\DockerDesktop` (this is where it lives on the owner's PC) | The launcher checks four locations and also finds `docker.exe` next to Docker Desktop when it is not on `PATH` |

## Safety decisions

- **No production Kalshi credentials are accepted anywhere.** The only credentials
  the app understands are for the Kalshi *demo* exchange. The production client
  refuses to be constructed with a signer, refuses signed requests, and refuses
  every method except GET/HEAD. The guard runs in the client *and* in an httpx
  request hook.
- **Kalshi WebSocket** needs an authenticated connection even for public channels,
  so production market data is polled over REST (keyless). The WebSocket client
  (with sequence-gap detection and REST resync) is only used against the demo host.
- **Kraken**: deny-by-default argv allowlist; the child process environment has
  every `KRAKEN_*` variable removed; each mutating command's JSON must carry
  `mode: "paper"` / `"futures_paper"` or the engine raises `SafetyViolation` and
  trips the kill switch. The app refuses to start if any Kraken credential
  variable is set, and the launchers check `.env` for one before starting.
- The **kill switch** is latched in SQLite, so it survives restarts until re-armed.

## Installation decisions (owner request: one or two clicks for a non-technical user)

- **One file to download.** `Install CryptoSchole.bat` (published as the release
  asset `Install-CryptoSchole.bat`) fetches the app into `%USERPROFILE%\CryptoSchole`
  — no git, no unzipping — and runs the launcher. macOS / Linux have the same
  flow as `scripts/install.sh`. Running either again is the **update**: `.env`,
  `keys/`, `data/` and an existing `config/` are never overwritten.
- **The launcher installs Docker Desktop itself** when it is missing: it explains
  what will happen, asks once, uses `winget` (falling back to Docker's own
  installer), tells the user exactly which prompts to accept, and if Windows needs
  a restart it registers a one-time `RunOnce` entry so the launch resumes by itself.
  We do **not** pass `--accept-license` for the user; accepting Docker's terms stays
  their own click.
- **Ready-made image.** CI publishes `ghcr.io/jackstev-edu/cryptoschole:latest`
  (amd64 + arm64) on every green push to `main`. An *installed* copy downloads it
  (~300 MB, about a minute) instead of building (~1 GB of downloads, several
  minutes). This deviates from the brief's literal `docker compose up -d --build`:
  - inside a **git clone** the launcher still builds from source (`--build`), so
    what you see in the folder is what runs;
  - an **installed copy** pulls (`--pull`), and if the download is unavailable it
    falls back to the copy already on disk (offline) or to a local build.
- **Staying streamlined as the project grows:** there is one install script per OS
  and the `.bat` files are thin wrappers around it; CI really runs the installer
  into a fresh folder, checks that an update preserves `.env`, and dry-runs every
  launcher on Windows and Linux on each push. New runtime dependencies go into the
  image, not onto the user's PC, so the click count does not grow.
- `%~dp0` is captured once at the top of each batch file. cmd re-evaluates it
  against the *current* directory when a script was started through a relative
  path, which broke the launcher after its own `cd` (found by testing).

## Product decisions

- **Shadow mode is the default** for Kalshi (simulated fills against the real
  production book). Demo mode exists but demo liquidity is synthetic.
- **Engine autostarts on first launch** (it is paper money, and the definition of
  done asks for scored trades after an hour). The Start/Stop toggle is remembered
  across restarts. Model-vs-market checkpoints are recorded even when the engine
  is stopped, because they are measurements, not trades.
- **Kalshi paper bankroll: $1,000**; Kraken spot and futures paper: $10,000 each.
- **Volatility blend.** `σ = w·DVOL + (1−w)·realized`, with `w = 0.5 · min(1, τ / 4 h)`.
  The brief asks for 50/50 "linearly re-weighted toward realized as τ shrinks";
  the 4-hour reference horizon is our choice (configurable). Realized is a
  weighted mix of EWMA(1 s), EWMA(1 m), Parkinson and Garman–Klass.
- **Spot proxy for BRTI** = median of Kraken, Coinbase, Bitstamp and Gemini.
  The CF Benchmarks pass-through is not used (entitled accounts only).
- **Protective put** in the replicator is "hold Q BTC + a put", which by put–call
  parity has the same delta as a call, `Q·N(d1)`. A spot paper account cannot go
  short, so a naked long put is not offered.
- **Native Windows development** has no `kraken-cli` (Linux/macOS only). There the
  Kraken venue runs on a small built-in simulator (same fee rates) and the UI
  labels it "simulator". In Docker, WSL and Codespaces the real `kraken-cli`
  paper engine is used.
- **Hand-written shadcn-style components** instead of running the interactive
  `shadcn` CLI: same primitives (Radix, CVA, tailwind-merge), reproducible build.
- **TypeScript 5.9 and React Router 7** rather than the just-released TS 7 /
  Router 8: `typescript-eslint` does not yet support TS ≥ 6.1.
- **Playwright smoke tests run against the real container** (in CI, after the
  health check) instead of against mocks, so they prove the shipped image works.
