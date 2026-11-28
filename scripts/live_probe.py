"""Developer probe: run the market-data services against the real public endpoints for a few
seconds and print what the engine would see. Read-only; no keys.

    cd backend && uv run python ../scripts/live_probe.py [seconds]
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from cryptoschole.bus import EventBus  # noqa: E402
from cryptoschole.clients.kalshi_http import PROD_BASE, KalshiHTTP  # noqa: E402
from cryptoschole.clients.public_data import PublicData  # noqa: E402
from cryptoschole.logging import configure_logging  # noqa: E402
from cryptoschole.services.kalshi_data import KalshiData  # noqa: E402
from cryptoschole.services.pricing import PricingService  # noqa: E402
from cryptoschole.services.spot import SpotService  # noqa: E402
from cryptoschole.services.vol import VolService  # noqa: E402
from cryptoschole.settings import REPO_ROOT, ConfigStore  # noqa: E402


async def main(seconds: float) -> None:
    configure_logging("WARNING")
    config = ConfigStore(REPO_ROOT / "config")
    bus, data, http = EventBus(), PublicData(), KalshiHTTP(PROD_BASE)
    spot = SpotService(config, bus, data)
    vol = VolService(config, bus, data, spot)
    kalshi = KalshiData(config, bus, http, spot.price, lambda a, t: vol.sigma(a, t).sigma)
    pricing = PricingService(config, spot, vol)
    await spot.start()
    await vol.start()
    await asyncio.sleep(6)
    await kalshi.start()
    await asyncio.sleep(seconds)

    for asset, s in spot.status().items():
        print(f"{asset}: proxy={s['price']} venues={ {k: round(v['mid'], 2) for k, v in s['venues'].items()} }")
    for asset, v in vol.status().items():
        print(f"{asset} vol: dvol={v['dvol']} sigma_1h={v['sigma_1h']:.4f} w_implied={v['implied_weight_1h']:.3f} comps={ {k: (None if x is None else round(x, 3)) for k, x in v['components'].items()} }")
    print("series:", {k: (v["asset"], v["frequency"]) for k, v in kalshi.status()["series"].items()})
    for event in kalshi.events.values():
        tracked = sorted((m for m in event.markets.values() if m.tracked), key=lambda m: m.strike or 0)
        print(f"\n{event.event_ticker}  kind={event.kind}  markets={len(event.markets)} tracked={len(tracked)}  closes in {event.close_ts - __import__('time').time():.0f}s")
        for m in tracked:
            q = pricing.quote(m)
            if q is None:
                continue
            p = q.probs
            fmt = lambda x: "  -  " if x is None else f"{float(x):.3f}"  # noqa: E731
            print(f"  {m.ticker:32s} {m.strike_type:16s} bid {fmt(q.yes_bid)} ask {fmt(q.yes_ask)}  logn {fmt(p['lognormal'])}  t {fmt(p['student_t'])}  mid {fmt(p['market'])}"
                  f"  delta {q.greeks.delta if q.greeks else 0:+.2e}  book={'y' if m.book else 'n'}")
    print("\nhealth:", {k: (v['age'], v['last_error']) for k, v in kalshi.status()['loops'].items()})
    await kalshi.stop()
    await vol.stop()
    await spot.stop()
    await data.aclose()
    await http.aclose()


if __name__ == "__main__":
    asyncio.run(main(float(sys.argv[1]) if len(sys.argv) > 1 else 14))
