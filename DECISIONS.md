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
- **Ready-made image.** Each release publishes `ghcr.io/jackstev-edu/cryptoschole:vX.Y.Z`
  (amd64 + arm64). An *installed* copy downloads the one for its own version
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

## Decisions made while building and watching it run

**Modelling**

- **Two EWMA decays.** The brief's λ = 0.94 is applied to 1-minute returns. On
  1-second returns 0.94 would remember about 16 seconds, which is noise, so that
  estimator has its own `ewma_lambda_1s` (default 0.995). Both are configurable.
- **Strike types are exact.** Kalshi rounds the settlement value to cents, so
  "above 59,199.99" means the raw average is ≥ 59,199.995. Every strike type is
  mapped to a real-valued interval with half-tick shifts; adjacent contracts of an
  event then sum to exactly 1 (tested).
- **15-minute contracts** have four strike states: *known* (Kalshi published it),
  *estimated* (window over, use our own average), *forming* (inside the starting
  window; partial observation, with the covariance between the two averages), and
  *future* (variance σ²(D − w/3)). The strategy only trades the *known* state.
- **Fee per order.** Fills at several price levels are summed exactly and rounded up
  to the cent once per order, which is what Kalshi's per-order accumulator converges to.
- **Whalley–Wilmott band** uses the position's gamma (Q·Γ), and the default risk
  aversion is 1.0 per dollar; the first default made the band wider than the whole
  position, so nothing ever rebalanced (caught by a test).
- **The replicator's hedging error includes the final liquidation**, so
  error ≈ −gamma P&L − fees holds to the end (tested on simulated paths).
- **Verdict tone.** Worse calibration with positive P&L (or the reverse) is shown as
  mixed, not as a verdict either way. "Better" or "worse" is only claimed when the
  evidence supports it (see "Changes after the independent review" below).

**Engine**

- **Checkpoints are measurements.** They are recorded whether or not the engine is
  trading, and scored when Kalshi publishes results.
- **Kelly sizes against available cash**, and the order may walk deeper into the book
  only while each level still leaves the minimum edge.
- **Maker orders** (shadow) are limit buys only, filled when a later public trade
  prints strictly through the price, up to the size that printed.
- **The delta hedge is off by default.** Watching it live: a $25 fifteen-minute
  contract had a delta worth about $11,000 of BTC, the hedge was capped at $5,000,
  and its round-trip fee was several times the trade's edge. Since v0.2 it only
  hedges positions with more than 30 minutes to run and a modest gamma.
- **At least nine strikes are tracked per event** even when vol is low; ±4σ alone
  left three or four rows in the ladder on a quiet afternoon.
- **Orphan recovery.** Restarting the container while positions were open showed
  that events which expire during downtime are never rediscovered (they are no
  longer "open"). Tickers with open positions or unscored checkpoints are now
  looked up directly and settled.
- **Kraken orders run as background tasks.** Each `kraken-cli` call takes one to
  three seconds, so they must not hold up evaluation of the Kalshi book.
- **Clock-bound defaults.** Timestamps are read through `clock.now()` at call time
  everywhere, so the simulated clock in backtests and tests is always honoured
  (two bugs of this kind were found by tests).

**Backtest**

- Runs in a **separate process** with a simulated clock, building the same `Engine`,
  strategy classes, risk manager and shadow-fill adapter as live. Replayed markets
  have their results stripped until settlement time (tested).
- Kraken's public REST history gives about 12 hours of 1-minute bars, which bounds
  how far back a backtest can go. Results carry a "bar data, optimistic fills" label.

**Product and interface**

- **The dashboard binds to 127.0.0.1.** The API has no login, so it is not exposed
  to the network unless `CRYPTOSCHOLE_BIND=0.0.0.0` is set.
- **Chart colours** are a validated colour-blind-safe set (blue = model, orange =
  market, aqua = Student-t); gains and losses always carry ▲/▼ as well as colour;
  health dots differ in shape as well as colour. Equity is plotted as P&L since each
  account's start so three accounts of different size share one axis.
- **Sentiment tagging** (optional, off) defaults to `claude-haiku-5-5`: labelling a
  headline is a small job, so the smallest model is the default. Any Claude model id
  can be set in `config/news.yaml`. The SDK is included in the image so that turning the feature
  on needs no rebuild. Only headline text is ever sent.
- **No license file.** Choosing a license is the repository owner's decision.
- **`npm test` goes through a small wrapper** because vitest loads itself twice when
  the working directory has a lower-case drive letter (`c:\…`), which VS Code
  terminals on Windows often use.
- **Kalshi demo mode was not exercised against the live demo exchange** (no demo key
  was available during the build). Its request shapes, signing, fill handling and
  the WebSocket book with gap resync are unit-tested against the documented formats.

## Changes after the independent review (v0.2.0)

An independent review of v0.1.0 found no safety problems and six things to improve.
What was done about each, and where the review was not followed to the letter:

1. **Correlated bets were sized as if independent.** Fixed. A new risk limit,
   `kalshi.max_exposure_per_event_usd` (default $50), caps the total cost of contracts
   on one coin that settle at the same time, and the edge strategy sizes inside it
   (best edge first, sharing what is left) instead of being refused. The key is
   *coin + settlement minute*, not Kalshi's event ticker, because the above/below
   ladder and the range ladder for the same hour are separate Kalshi events that pay
   off on the same number. Resting bids count toward it. Not covered: neighbouring
   hours, and BTC against ETH.
2. **The verdict counted checkpoints, not independent observations.** Fixed. The
   card reports settlement times and a paired cluster bootstrap of the Brier
   difference (2,000 resamples of whole settlement times, fixed seed). It says
   "better" or "worse" only with at least 20 settlement times and a 95% interval
   that excludes zero; otherwise "too early to judge" or "cannot be told apart".
   Clusters are settlement *minutes* rather than event tickers, which is stricter
   than the review asked: BTC and ETH contracts settling together share one draw.
3. **Delta hedge.** Kept (the brief asks for it), still off by default, now gated:
   only positions with more than 30 minutes to expiry and with less than $2,500 of
   delta change per 1% move in the coin are hedged. Both are strategy parameters.
4. **Final-minute averaging used a continuous approximation.** Changed to the exact
   discrete sums, with one departure from the review. The review's
   `k(k+1)(2k+1)/6` assumes the last print falls on the close. Kalshi's rule text
   reads "the sixty seconds … before" the close, and the app's own settlement proxy
   already averages `[close − 60 s, close)`, so the default puts the last print one
   second *before* the close. Under that reading the discrete variance at 30 s to go
   is about 5% *below* the continuous formula, not above it. The continuous formula
   sits exactly between the two readings. Which one is right is not settled by
   anything public that was found; it is one config value
   (`averaging_last_print_offset_seconds`: 1 = before the close, 0 = on it), both
   are tested against Monte Carlo, and the effect is confined to the last minute,
   where the strategy does not open positions.
5. **The installer tracked `main` and `:latest`.** Fixed. Installers resolve the
   newest *release*; the copies attached to a release are stamped with its tag;
   `docker-compose.yml` names the image of its own version. `scripts/version.py`
   keeps the eight copies of the version number in step, CI fails if they drift, and
   the Release workflow refuses a tag that does not match. CI still publishes
   `:latest` from `main` as a development image; installed copies do not use it.
6. **Housekeeping.** The sentiment model default is `claude-haiku-5-5`. The restart
   policy is unchanged (a week-long run should survive a reboot) but is now
   documented and switchable with `CRYPTOSCHOLE_RESTART`. The image no longer
   carries an MIT licence label, because the repository has no licence yet; that
   choice remains the owner's.

## Dashboard (v0.2.0)

Requested by the owner: friendlier for a high-school classroom, larger type, lighter
colours, classic red/green, and dense information behind buttons.

- **One number scales the app.** Everything is sized in rem and the root is 18px
  (16.5px on phones), with every text style moved up one step.
- **Light theme is the default** (soft blue-grey page, white cards). The dark theme
  is still one click away. The saved-theme key changed so an earlier dark choice does
  not hide the new default.
- **Up is green, down is red**, always with ▲ / ▼ so it never depends on colour
  alone. Chart series colours are unchanged: they were validated on a white surface,
  and cards are still white.
- **Explanations are buttons, not hover tips.** Every card's hint is a "What is
  this?" button that opens a plain-English note in place; every page has "How to read
  this page". Hover tooltips do not work on a projector or a phone.
- **Detail is folded away.** Dense tables (the strike ladder, score breakdowns,
  futures account, data-feed status, fills) sit behind Show / Hide and remember the
  reader's choice on that computer. Page and card names changed to plain words; the
  technical term is kept in the explanation so it can still be looked up.

