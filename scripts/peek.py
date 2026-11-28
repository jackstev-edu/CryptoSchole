"""Developer helper: print a compact view of a running CryptoSchole (default http://localhost:8787)."""
import json
import sys
import urllib.request

base = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8787"
s = json.load(urllib.request.urlopen(f"{base}/api/state", timeout=20))
print("equity", {k: (None if v["equity"] is None else round(v["equity"], 2)) for k, v in s["equity"].items()}, "day_pnl", round(s["day_pnl"], 2))
print("spot", {k: (v["price"], v["fresh_venues"]) for k, v in s["spot"].items()})
print("vol", {k: (round(v["sigma_1h"], 3), v["dvol"], v["source"]) for k, v in s["vol"].items()})
print("kraken", s["kraken"]["engine"], s["kraken"]["spot_equity"], s["kraken"]["futures_equity"], s["kraken"]["positions"])
print("positions", len(s["positions"]))
for p in s["positions"][:8]:
    print("  ", p["symbol"], p["side"], p["qty"], p["avg_price"], "mark", p["mark"], "edge", round(p["entry_edge"] or 0, 3))
for d in s["decisions"][:8]:
    print(" ", d["status"], "|", d["why"][:210])
for st in s["strategies"]:
    print(" strat", st["id"], st["status"], json.dumps(st["state"].get("last_scan") or st["state"].get("view") or {})[:300])
print("news", [n["title"][:50] for n in s["news"][:3]])
print("events", [(e["label"], e["tracked"]) for e in s["next_events"]])
