# CryptoSchole

[![CI](https://github.com/jackstev-edu/CryptoSchole/actions/workflows/ci.yml/badge.svg)](https://github.com/jackstev-edu/CryptoSchole/actions/workflows/ci.yml)
[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/jackstev-edu/CryptoSchole?quickstart=1)

A Black–Scholes **paper-trading** engine and dashboard for Kalshi crypto contracts and Kraken.
**Simulated money only.** There is no code path that can place a real-money order, and tests prove it.

![Kalshi Desk: model probability versus the market across strikes](docs/screenshots/02-kalshi-desk.png)

## 🚀 Launch

**Windows — nothing installed yet?** Download **[Install-CryptoSchole.bat](https://github.com/jackstev-edu/CryptoSchole/releases/latest/download/Install-CryptoSchole.bat)** and double-click it.
That is the whole install. It downloads CryptoSchole, installs Docker Desktop if you don't have it (it asks first), opens the dashboard, and offers a desktop icon.

**Windows — already have this folder?** Install Docker Desktop once (the launcher offers to do it for you), then double-click **`Launch CryptoSchole.bat`** (it offers to put a CryptoSchole icon on your desktop).

**Mac / Linux:** double-click `Launch CryptoSchole.command` / run `./launch-cryptoschole.sh` — or, with nothing downloaded yet, paste this into Terminal:

```bash
curl -fsSL https://github.com/jackstev-edu/CryptoSchole/releases/latest/download/install-cryptoschole.sh | bash
```

Both installers install the **newest release**: a fixed, tested version whose files and app image were built from the same commit. They never install whatever happens to be on `main`.

**No install (browser):**
[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/jackstev-edu/CryptoSchole?quickstart=1)

No API keys, no accounts. The dashboard opens at <http://localhost:8787>.

<details>
<summary><b>What you will be asked to click (Windows)</b></summary>

| When | What you see | What to do |
|---|---|---|
| Opening the downloaded installer | "Windows protected your PC" or "Open File – Security Warning" | **More info → Run anyway** (or **Run**). Windows shows this for any downloaded script. |
| Only if Docker Desktop is missing | "Install Docker Desktop now? [Y/N]" | Press **Y** |
| | "Do you want to allow this app to make changes?" | **Yes** |
| | Docker Desktop opens for the first time | **Accept** its terms. Skip the sign-in and survey. |
| | "Please restart your PC" (some PCs) | Restart. CryptoSchole continues by itself after you sign in. |
| First successful start | "Put a CryptoSchole icon on your desktop?" | **Y** |

After that, starting CryptoSchole is one double-click on the desktop icon.

- **Stop:** double-click `Stop CryptoSchole.bat` (your ledger and paper balances are kept).
- **Update:** double-click `Update CryptoSchole.bat` to move to the newest release (your settings are kept).
- **Runs until you stop it.** Once started, CryptoSchole comes back by itself after a reboot (whenever Docker starts), so a week-long run is not interrupted. `Stop CryptoSchole.bat` ends that; `CRYPTOSCHOLE_RESTART=no` in `.env` turns it off.
- **Where is it?** `C:\Users\<you>\CryptoSchole`.
- **No keys needed.** Do not add Kraken API keys anywhere; the app refuses to start if it finds one.

</details>

<details>
<summary><b>Launcher options and timings</b></summary>

| Command | What it does |
|---|---|
| `Launch CryptoSchole.bat` | Start (installs Docker Desktop on request, waits for it, opens the browser) |
| `Launch CryptoSchole.bat --build` | Build the app from this folder instead of downloading the ready-made image |
| `Launch CryptoSchole.bat --pull` | Download the ready-made image even inside a git clone |
| `Launch CryptoSchole.bat --wsl` | No Docker: run natively inside WSL Ubuntu (installs uv, Node and kraken-cli in your WSL home) |
| `Launch CryptoSchole.bat --dry-run` | Check every step without starting or installing anything |

An installed copy downloads the ready-made image for its own version (about 300 MB, roughly a minute). A git clone builds from source so that what is in the folder is what runs (a few minutes the first time). Either way, later starts take seconds.

The dashboard listens on this computer only. To open it from a phone on the same network, set `CRYPTOSCHOLE_BIND=0.0.0.0` in `.env` (there is no login, so only do this on a network you trust).

</details>

## What it does

| Venue | What the engine does | Money |
|---|---|---|
| **Kalshi** | Prices BTC/ETH binary contracts (hourly above/below, hourly range buckets, 15-minute up/down) with Black–Scholes `N(d₂)`, adjusted for the 60-second settlement average. When the model beats the ask by more than fees and a safety margin, it records a **would-be trade**, filled against the real live order book, and scores it against the real settlement. | Never real |
| **Kraken** | Runs a **synthetic option replicator** (delta hedging a virtual option) and a **delta hedge of the Kalshi book** on Kraken's official paper engine (`kraken-cli`: live prices, simulated money). | Never real |

It is built to teach as it trades. Every number the engine acts on can be inspected, and every trade says why it happened:

> Bought 41.02 NO @ $0.49: model 0.55, fee 1.8¢, edge 4.2¢ ≥ 3.0¢

### The nine pages

The dashboard is written to be read by someone new to all of this: large type, a light theme by default (dark is one click away), green ▲ for up and red ▼ for down. Every card has a **What is this?** button that explains it in a sentence or two, every page has **How to read this page**, and the dense tables sit behind **Show** buttons until you want them.

| Page | What it is for |
|---|---|
| **Overview** | Equity per venue and combined, today's P&L against the loss limit, open positions, strategy cards with one-click pause, latest decisions, health, headlines |
| **Kalshi Desk** | The hero chart (model probability vs market across strikes, with spot and ±1σ), the strike ladder with signal chips, the would-be trade blotter, settled results |
| **Kraken Desk** | Price chart with fill and news markers, spot and futures paper accounts, the replicator panel (option vs replica, hedging error, gamma P&L, live PDE terms), the delta-hedge panel |
| **Black–Scholes Lab** | Sliders for S, K, σ, τ, r: price, all Greeks, payoff and value curves, binary vs vanilla, the PDE decomposition; one switch loads the live inputs |
| **Calibration & Results** | Is the model any good? Brier score and log loss vs the market, reliability diagram, would-be P&L, why trades were skipped, a plain-English verdict, and backtests |
| **Strategies** | Create, edit, start, pause, stop. The form is generated from each strategy's parameter schema, with presets and inline validation |
| **News** | Headlines only (title, source, time, coin tags) from CoinDesk, Cointelegraph, The Block and Decrypt |
| **Decision Log** | Searchable audit trail. Each row opens to the full input snapshot and the risk manager's verdict |
| **Settings** | Key status (never values), risk limits, vol weights, model choice, news sources, paper account reset |

Press **Ctrl+K** (⌘K) anywhere for the command palette. Screenshots of every page are in [docs/screenshots](docs/screenshots).

| | |
|---|---|
| ![Overview](docs/screenshots/01-overview.png) | ![Calibration and results](docs/screenshots/05-calibration.png) |
| ![Kraken Desk](docs/screenshots/03-kraken-desk.png) | ![Black–Scholes Lab](docs/screenshots/04-black-scholes-lab.png) |

## Safety: why this cannot trade real money

1. **Kraken.** Every call goes through one wrapper with a deny-by-default argv allowlist: `paper …`, `futures paper …`, paper workspaces, and public market data. `order`, `futures order`, `workspace promote`, `withdraw`, `deposit`, `earn`, `subaccount` and anything needing credentials raise `LiveTradingForbidden` before a process is spawned. The child process gets no `KRAKEN_*` variables, every mutating reply must carry `mode: paper`, and the app **refuses to start** if a Kraken credential is in the environment.
2. **Kalshi.** Production hosts are read-only: only `GET` is ever sent to them, never signed. Anything that changes state is allowed only to the demo exchange. Production credentials are not accepted anywhere.
3. A permanent **PAPER MODE** badge is on every page. There is no "go live" control because there is nothing for it to switch on.
4. A **kill switch** (top bar, or `POST /api/kill`) cancels all paper and demo orders, stops every strategy, and stays latched across restarts until you re-arm it.
5. A **risk manager** checks every order: position per market, exposure per event (all the strikes on one coin that settle together are one bet), exposure per venue, daily loss (auto-pause), orders per minute, stale data, and a cooldown after losses. Defaults are in [config/risk.yaml](config/risk.yaml).
6. Secrets live only in `.env` (git-ignored), are never logged, and never reach the browser. Settings shows "configured ✓", never the value.

Each of these has tests: see `backend/tests/test_safety_kraken.py`, `test_safety_kalshi.py`, `test_risk.py`, `test_api.py`.

## The math, briefly

For a contract that pays $1 if the settlement value is above K, with spot S, annualized vol σ and τ to expiry:

```
d2 = [ln(S/K) + (r − σ²/2)·τ] / (σ·√τ)          p = Φ(d2)
```

Kalshi settles on the **average of the last 60 one-second index values**, which removes variance. With w = 60 s:

- τ ≥ w: use the effective variance `σ²·(τ − 2w/3)` (the averaged window contributes w/3, not w).
- τ < w: part of the window is already observed (mean Ā over w − τ seconds). The final average is Normal with mean `((w−τ)·Ā + τ·S)/w` and sd `(τ/w)·S·σ_s·√(τ/3)`.

Those are the continuous-time formulas. What Kalshi averages is 60 discrete one-second prints, so the engine uses the exact sums: with k prints still to come, the next one d seconds away, the variance of their sum is `d·k² + (k−1)·k·(2k−1)/6` (in units of σ_s²), which is `k(k+1)(2k+1)/6` when d = 1. Before the window this is `σ²·(τ − c)` with c within half a second of 2w/3; inside the final minute it differs from the continuous formula by up to 5%, in a direction that depends on which second the last print falls on. Kalshi's rules say "the sixty seconds … before" the close, so the default puts the last print one second before it (`pricing.averaging_last_print_offset_seconds` in `config/app.yaml`).

A trade needs `edge = p − ask − fee − slippage ≥ min_edge` (default 3¢), where the fee is `ceil_to_cent(0.07 × C × P × (1−P))`, and is sized by fractional Kelly: `f* = (p − c)/(1 − c)`, scaled by 0.25. Strikes on the same coin and expiry are close to one bet, so they share one budget (`max_exposure_per_event_usd`, default $50) instead of each getting a full Kelly stake.

σ is a blend of Deribit's DVOL (implied) and realized estimators (EWMA on 1 s and 1 m returns, Parkinson, Garman–Klass), weighted toward realized as expiry approaches. The spot proxy for the settlement index is the median of Kraken, Coinbase, Bitstamp and Gemini.

Three models are scored side by side: lognormal, Student-t (fat tails), and the market's own mid as the baseline. The formulas are in [backend/cryptoschole/pricing](backend/cryptoschole/pricing), each with tests against textbook values, finite differences, and a Monte Carlo check of the averaging adjustment.

## Optional keys

Everything works with no keys. Two things can be switched on in `.env`:

| Key | Enables |
|---|---|
| `KALSHI_DEMO_API_KEY_ID` + `KALSHI_DEMO_PRIVATE_KEY_PATH` | Demo mode: real orders on Kalshi's **demo** exchange (mock funds). Create a key at <https://demo.kalshi.co>, put the PEM in `./keys/`, then choose Demo in Settings. Shadow mode stays the default because demo liquidity is synthetic. |
| `ANTHROPIC_API_KEY` | Optional bullish / bearish / neutral tags on headlines (off by default; turn on in Settings). Only headline text is sent. The model is set in `config/news.yaml`. |

## Configuration

All settings are YAML in [config/](config), validated on load, and most can be changed from the Settings page without a restart.

| File | Contents |
|---|---|
| `app.yaml` | Assets, Kalshi series and polling, Kraken paper accounts, pricing model, vol blend, spot venues |
| `risk.yaml` | Pre-trade limits |
| `strategies.yaml` | Strategies created on the very first launch |
| `news.yaml` | Feeds, coin keywords, optional sentiment |

## For developers

```bash
git clone https://github.com/jackstev-edu/CryptoSchole && cd CryptoSchole
./launch-cryptoschole.sh              # or: "Launch CryptoSchole.bat"   → http://localhost:8787
```

```bash
make dev            # hot-reload backend (8787) + frontend (5173)
make test           # ruff + pytest, eslint + tsc + vitest
make live-test      # opt-in: hits the real public endpoints (read-only)
make e2e            # Playwright smoke tests against a running app
make screenshots    # refresh docs/screenshots
```

Without `make` (Windows): `cd backend && uv run pytest`, `cd frontend && npm test`.

**Releasing.** `python scripts/version.py set X.Y.Z`, commit, push, wait for CI, then `git tag vX.Y.Z && git push origin vX.Y.Z`. The Release workflow checks the tag against the `VERSION` file, publishes the image for that version, and attaches installers stamped with it. Installed copies only ever move from one release to the next.

- **Backend:** Python 3.12, FastAPI, asyncio, httpx, websockets, pydantic v2, numpy/scipy, SQLite (SQLModel, WAL), structlog.
- **Frontend:** Vite, React 19, TypeScript (strict), Tailwind CSS v4, shadcn-style components on Radix, TanStack Query, lightweight-charts, Recharts.
- **Runtime:** one Linux container on port 8787, with named volumes for the SQLite ledger and the `kraken-cli` paper state.
- **Strategies are plugins:** implement `on_tick`, `on_bar`, `on_fill`, `on_timer` and return order intents. The same class runs live and in the backtester, which replays history through the same engine, risk checks and fill logic.

Architecture, file tree and milestones: [PLAN.md](PLAN.md). Every judgment call and every place the live docs differed from the brief: [DECISIONS.md](DECISIONS.md).

On native Windows (no Docker, no WSL) `kraken-cli` is not available, so the Kraken venue runs on a built-in simulator and the UI says so. The launcher's Docker and WSL paths use the real paper engine.

## Troubleshooting

| Symptom | Fix |
|---|---|
| "Docker Desktop did not finish starting" | Open Docker Desktop, wait for "Engine running", launch again. If it asks to enable WSL 2 or virtualization, accept and restart. |
| Port 8787 is in use | Set `CRYPTOSCHOLE_PORT=8790` in `.env` and launch again. |
| A health dot is amber or red | Hover it: it names the source and how old its data is. The engine will not trade on stale inputs; it resumes by itself. |
| "The app refuses to start: Kraken credentials are present" | Remove every `KRAKEN_…KEY` / `…SECRET` line from `.env` and from your shell. |
| Nothing is trading | Check the engine toggle (top bar), the kill switch, and that a strategy is running. The Decision Log and "Trades not taken, and why" on the Calibration page say what the engine saw. |

## Known limitations

This is a teaching and research tool. Treat every result with these in mind:

- **Constant volatility.** Black–Scholes assumes σ is constant over the option's life. Crypto vol clusters and jumps; a single blended σ is a blunt instrument, especially minutes before expiry.
- **Jumps and fat tails.** Log returns are not normal. The Student-t variant fattens the tails but still has no jump process; a sudden move can cross several strikes at once.
- **The spot proxy is not the settlement index.** Kalshi settles on CF Benchmarks' real-time index. The engine uses the median of four exchanges. The difference (the *basis*) is measured after every settlement and shown on the Calibration page; near the strike, a few dollars of basis decides the outcome.
- **Paper fills are not real fills.** Shadow fills walk the real book, but your order would have changed that book, and others would have reacted. Maker fills use a pessimistic queue rule. `kraken-cli` paper fills at the quote with no depth or partial fills.
- **Latency.** Public Kalshi data is polled and cached for a few seconds. A real taker order would arrive later than the simulated one.
- **The trimmed-mean adjustment is an approximation** (off by default), as is the handling of a 15-minute contract's strike before Kalshi publishes it.
- **Demo-exchange liquidity is synthetic.** Demo mode proves the order plumbing, not the economics. It was implemented and unit-tested against the documented request and response formats, but not exercised against the live demo exchange in this build (no demo key was available).
- **Backtests use 1-minute bars with optimistic fills**, and Kraken's public history limits them to roughly the last 12 hours.
- **Small samples lie.** Checkpoints that settle together rise and fall together, so the verdict counts settlement times, not checkpoints. It reports the Brier difference (model − market) with a 95% interval from a bootstrap over whole settlement times, and only says "better" or "worse" when there are at least 20 of them and the interval excludes zero. BTC and ETH settling in the same minute count as one.
- **Correlation is only capped within one settlement time.** The per-event limit stops many strikes of one expiry being sized as separate bets. Bets on neighbouring hours, or on BTC and ETH at once, are still sized independently.
- **Hedging short-dated binaries is expensive.** Their delta is large near the strike: a $25 near-the-money position is about $4k of coin at 50 minutes, $9k at 10 minutes and $23k at 2 minutes. The delta hedge is off by default, and when on it only hedges positions with more than 30 minutes to run and a modest gamma.

Nothing here is financial advice, and nothing here can trade real money.

## License

No license file has been added yet; that choice is the repository owner's. `kraken-cli` is © Payward, Inc., MIT-licensed, and is downloaded from its official releases with checksum verification.
