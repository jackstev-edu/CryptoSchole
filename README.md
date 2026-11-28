# CryptoSchole

[![CI](https://github.com/jackstev-edu/CryptoSchole/actions/workflows/ci.yml/badge.svg)](https://github.com/jackstev-edu/CryptoSchole/actions/workflows/ci.yml)
[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/jackstev-edu/CryptoSchole?quickstart=1)

A Black–Scholes **paper-trading** engine and dashboard for Kalshi crypto contracts and Kraken.
**Simulated money only.** There is no code path that can place a real-money order.

## 🚀 Launch

**Windows — nothing installed yet?** Download **[Install-CryptoSchole.bat](https://github.com/jackstev-edu/CryptoSchole/releases/latest/download/Install-CryptoSchole.bat)** and double-click it.
That is the whole install. It downloads CryptoSchole, installs Docker Desktop if you don't have it (it asks first), opens the dashboard, and offers a desktop icon.

**Windows — already have this folder?** Install Docker Desktop once (the launcher offers to do it for you), then double-click **`Launch CryptoSchole.bat`** (it offers to put a CryptoSchole icon on your desktop).

**Mac / Linux:** double-click `Launch CryptoSchole.command` / run `./launch-cryptoschole.sh` — or, with nothing downloaded yet, paste this into Terminal:

```bash
curl -fsSL https://raw.githubusercontent.com/jackstev-edu/CryptoSchole/main/scripts/install.sh | bash
```

**No install (browser):**
[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/jackstev-edu/CryptoSchole?quickstart=1)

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
- **Update:** double-click `Update CryptoSchole.bat` (your settings are kept).
- **Where is it?** `C:\Users\<you>\CryptoSchole`.
- **No keys needed.** Do not add Kraken API keys anywhere; the app refuses to start if it finds one.

</details>

_The rest of this README is filled in as the build progresses — see [PLAN.md](PLAN.md)._
