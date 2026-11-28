"""REST + WebSocket API on an offline runtime: commands, queries, validation, and no leaked secrets."""

from __future__ import annotations

import json
from decimal import Decimal as Dec

import pytest
from fastapi.testclient import TestClient

from cryptoschole import clock
from cryptoschole.engine.strategies.base import KALSHI, OrderIntent
from cryptoschole.main import create_app
from cryptoschole.safety import LiveTradingForbidden
from cryptoschole.settings import EnvSettings

SECRET = "sk-ant-super-secret-value-123"
PEM_MARKER = "-----BEGIN PRIVATE KEY-----"


@pytest.fixture
def env(tmp_path) -> EnvSettings:
    return EnvSettings(
        _env_file=None, cryptoschole_offline=True, cryptoschole_data_dir=tmp_path / "data", cryptoschole_config_dir=tmp_path / "config",
        cryptoschole_frontend_dist=tmp_path / "dist", cryptoschole_log_level="WARNING", anthropic_api_key=SECRET,
        kalshi_demo_api_key_id="demo-key-id-abc", kalshi_demo_private_key="not a real pem",
    )


@pytest.fixture
def client(env):
    with TestClient(create_app(env)) as c:
        yield c


def test_health_and_placeholder_page(client) -> None:
    body = client.get("/api/health").json()
    assert body["status"] == "ok" and body["paper_only"] is True and body["engine"]["kill_switch"]["engaged"] is False
    assert body["engine"]["kalshi_mode"] == "shadow" and body["engine"]["kraken_engine"] == "simulator"
    page = client.get("/")
    assert page.status_code == 200 and "PAPER MODE" in page.text  # no built frontend in this test
    assert client.get("/kalshi").status_code == 200  # client-side routes fall back to the app shell
    assert client.get("/api/nope").status_code == 404


def test_refuses_to_start_with_kraken_credentials(env, monkeypatch) -> None:
    monkeypatch.setenv("KRAKEN_API_KEY", "abc")
    with pytest.raises(LiveTradingForbidden):
        create_app(env)


def test_static_frontend_is_served_when_built(env, tmp_path) -> None:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>app shell</html>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("outside dist", encoding="utf-8")
    with TestClient(create_app(env)) as c:
        assert c.get("/").text == "<html>app shell</html>"
        assert c.get("/strategies").text == "<html>app shell</html>"
        asset = c.get("/assets/app.js")
        assert asset.text == "console.log(1)" and "immutable" in asset.headers["cache-control"]
        assert "outside dist" not in c.get("/..%2Fsecret.txt").text  # no path traversal out of dist


def test_state_bundle_shape(client) -> None:
    state = client.get("/api/state").json()
    assert set(state) >= {"health", "equity", "day_pnl", "kalshi", "spot", "vol", "positions", "strategies", "kraken", "risk", "decisions", "fills", "news"}
    assert state["equity"]["kalshi"]["equity"] == 1000.0 and state["equity"]["kraken_spot"]["equity"] is None  # the simulator has not been polled offline
    assert {s["id"]: s["status"] for s in state["strategies"]} == {"kalshi-edge": "running", "kalshi-hedge": "stopped", "replicator-btc": "stopped"}
    assert state["risk"]["limits"]["max_daily_loss_usd"] == 150.0


def test_engine_toggle_and_kill_switch(client) -> None:
    assert client.post("/api/engine/stop").json()["running"] is False
    assert client.post("/api/engine/start").json()["running"] is True

    killed = client.post("/api/kill", json={"reason": "test"}).json()
    assert killed["engaged"] is True and killed["stopped"] == ["kalshi-edge"]
    assert client.get("/api/health").json()["engine"]["kill_switch"]["reason"] == "test"
    # latched: nothing can be started until it is re-armed
    assert client.post("/api/engine/start").status_code == 409
    assert client.post("/api/strategies/kalshi-edge/start").status_code == 409
    assert client.post("/api/strategies", json={"type": "replicator", "start": True}).status_code == 409

    rearmed = client.post("/api/kill/rearm").json()
    assert rearmed["kill_switch"]["engaged"] is False and rearmed["strategies"]["kalshi-edge"] == "stopped"
    assert client.post("/api/strategies/kalshi-edge/start").json()["status"] == "running"
    log = client.get("/api/decisions", params={"action": "kill"}).json()["decisions"]
    assert len(log) == 1 and "KILL SWITCH engaged (test)" in log[0]["why"]
    assert client.post("/api/kill").json()["engaged"] is True  # body is optional


def test_strategy_crud_with_inline_validation(client) -> None:
    listing = client.get("/api/strategies").json()
    types = {t["type"]: t for t in listing["types"]}
    assert set(types) == {"kalshi_edge", "replicator", "kalshi_delta_hedge"}
    assert types["kalshi_edge"]["schema"]["properties"]["min_edge"]["description"].startswith("Minimum edge")
    assert types["replicator"]["presets"] and types["replicator"]["defaults"]["quantity"] == 0.05

    created = client.post("/api/strategies", json={"type": "kalshi_edge", "name": "Fat tails", "params": {"model": "student_t", "min_edge": 0.05}}).json()
    assert created["id"] == "kalshi-edge-1" and created["status"] == "stopped" and created["params"]["model"] == "student_t"

    bad = client.post("/api/strategies", json={"type": "kalshi_edge", "params": {"min_edge": 9, "kelly_fraction": 0, "bogus": 1}})
    assert bad.status_code == 422
    assert {e["field"] for e in bad.json()["detail"]} == {"min_edge", "kelly_fraction", "bogus"}
    assert client.post("/api/strategies", json={"type": "nope"}).status_code == 422
    assert client.post("/api/strategies", json={}).status_code == 422

    updated = client.put(f"/api/strategies/{created['id']}", json={"name": "Renamed", "params": {"min_edge": 0.04}}).json()
    assert updated["name"] == "Renamed" and updated["params"]["min_edge"] == 0.04 and updated["params"]["model"] == "lognormal"
    assert client.put(f"/api/strategies/{created['id']}", json={"params": {"min_edge": -1}}).status_code == 422
    assert client.put("/api/strategies/missing", json={}).status_code == 404

    assert client.post(f"/api/strategies/{created['id']}/start").json()["status"] == "running"
    assert client.post(f"/api/strategies/{created['id']}/pause").json()["status"] == "paused"
    assert client.post(f"/api/strategies/{created['id']}/stop").json()["status"] == "stopped"
    assert client.post(f"/api/strategies/{created['id']}/explode").status_code == 404
    assert client.post("/api/strategies/missing/start").status_code == 404
    assert client.delete(f"/api/strategies/{created['id']}").json() == {"deleted": created["id"]}
    assert client.delete(f"/api/strategies/{created['id']}").status_code == 404


def test_secrets_never_reach_the_frontend(client, env) -> None:
    settings = client.get("/api/settings").json()
    assert settings["keys"] == {"kalshi_demo": True, "anthropic": True}  # configured ✓, never the value
    assert settings["paper_only"] is True
    # the unparsable demo key did not stop the app; it is reported without detail
    assert settings["kalshi"] == {"mode": "shadow", "demo_available": False, "demo_error": "Kalshi demo key could not be loaded: ValueError"}
    for path in ("/api/settings", "/api/state", "/api/health", "/api/strategies", "/api/news", "/api/kraken", "/api/decisions", "/api/openapi.json"):
        text = client.get(path).text
        assert SECRET not in text and "demo-key-id-abc" not in text and "not a real pem" not in text and PEM_MARKER not in text, path
    assert SECRET not in repr(env) and SECRET not in str(env.model_dump())


def test_settings_update_validates_persists_and_applies(client, env) -> None:
    ok = client.put("/api/settings/risk", json={"max_daily_loss_usd": 75, "kalshi": {"max_position_per_market_usd": 20}}).json()
    assert ok["value"]["max_daily_loss_usd"] == 75 and ok["value"]["kalshi"]["max_position_per_market_usd"] == 20
    assert ok["value"]["kalshi"]["max_total_exposure_usd"] == 400  # untouched fields keep their values
    assert client.get("/api/state").json()["risk"]["limits"]["max_daily_loss_usd"] == 75  # hot-reloaded
    assert "max_daily_loss_usd: 75" in (env.cryptoschole_config_dir / "risk.yaml").read_text(encoding="utf-8")

    bad = client.put("/api/settings/risk", json={"max_daily_loss_usd": -5})
    assert bad.status_code == 422 and bad.json()["detail"][0]["field"] == "max_daily_loss_usd"
    assert client.put("/api/settings/app", json={"vol": {"implied_weight": 7}}).status_code == 422
    assert client.put("/api/settings/strategies", json={}).status_code == 404

    vol = client.put("/api/settings/app", json={"vol": {"implied_weight": 0.3}, "pricing": {"model": "student_t"}, "kalshi": {"bankroll_usd": 2500}}).json()
    assert vol["value"]["vol"]["implied_weight"] == 0.3 and vol["value"]["pricing"]["model"] == "student_t"
    assert client.get("/api/state").json()["equity"]["kalshi"]["equity"] == 2500.0

    # asking for demo mode without a usable demo key stays in shadow mode and says why
    demo = client.put("/api/settings/app", json={"kalshi": {"mode": "demo"}}).json()
    assert "staying in shadow mode" in demo["note"] and client.get("/api/health").json()["engine"]["kalshi_mode"] == "shadow"
    news = client.put("/api/settings/news", json={"sentiment": {"enabled": True}}).json()
    assert news["value"]["sentiment"]["enabled"] is True and len(news["value"]["feeds"]) == 4


def test_queries_on_an_empty_ledger(client) -> None:
    assert client.get("/api/kalshi/events").json()["events"] == []
    assert client.get("/api/kalshi/events/NOPE/ladder").status_code == 404
    assert client.get("/api/kalshi/positions").json()["positions"] == []
    assert client.get("/api/kalshi/trades").json() == {"trades": []}
    assert client.get("/api/kalshi/settlements").json() == {"settlements": []}
    report = client.get("/api/calibration", params={"model": "student_t", "series": "KXBTCD"}).json()
    assert report["verdict"]["headline"] == "No settled markets yet." and report["calibration"]["model"] == "student_t"
    assert report["checkpoint_marks"] == [50, 30, 15, 5, 1]
    assert client.get("/api/news").json()["news"] == []
    assert client.get("/api/equity").json()["series"]["kalshi"][-1][1] == 1000.0
    assert client.get("/api/spot/btc/history").json() == {"asset": "BTC", "points": [], "price": None}
    assert client.get("/api/spot/btc/bars").json()["bars"] == []
    assert client.get("/api/vol/BTC/history").json()["points"] == []
    assert client.get("/api/kraken").json()["engine"] == "simulator"
    assert client.get("/api/kraken/fills").json() == {"fills": []}
    assert client.get("/api/replicator/replicator-btc/series").json()["points"] == []
    assert client.get("/api/replicator/missing/series").status_code == 404
    assert client.get("/api/lab/live").json()["asset"] == "BTC"
    assert client.get("/api/backtest").json() == {"runs": []} and client.get("/api/backtest/1").status_code == 404
    assert client.post("/api/backtest", json={"kind": "kalshi_edge", "params": {"min_edge": 9}}).status_code == 422


def test_decision_log_search_and_snapshots(client) -> None:
    runtime = client.app.state.runtime
    engine = runtime.engine
    engine._log("kalshi-edge", "filled", "Bought 12 YES @ $0.41: model 0.47, fee 1.7¢, edge 4.3¢ ≥ 3.0¢", venue="kalshi", symbol="KXBTCD-X-T59000",
                action="buy", side="yes", qty=Dec("12"), price=Dec("0.41"), mode="shadow", snapshot={"S": 59000.0, "sigma": 0.55, "edge": 0.043})
    engine._log("kalshi-hedge", "filled", "Sold 0.0637 PF_XBTUSD @ $59,000.00", venue="kraken_futures", symbol="PF_XBTUSD", action="sell", mode="sim")
    rows = client.get("/api/decisions").json()["decisions"]
    assert [r["symbol"] for r in rows] == ["PF_XBTUSD", "KXBTCD-X-T59000"]
    assert rows[1]["snapshot"] == {"S": 59000.0, "sigma": 0.55, "edge": 0.043} and rows[1]["qty"] == 12.0 and rows[1]["price"] == 0.41
    assert [r["symbol"] for r in client.get("/api/decisions", params={"q": "edge 4.3"}).json()["decisions"]] == ["KXBTCD-X-T59000"]
    assert [r["symbol"] for r in client.get("/api/decisions", params={"q": "pf_xbt"}).json()["decisions"]] == ["PF_XBTUSD"]
    assert len(client.get("/api/decisions", params={"venue": "kalshi", "status": "filled", "strategy": "kalshi-edge"}).json()["decisions"]) == 1
    page = client.get("/api/decisions", params={"limit": 1}).json()
    assert len(page["decisions"]) == 1 and page["next_before_id"] == rows[0]["id"]
    assert client.get("/api/decisions", params={"limit": 1, "before_id": page["next_before_id"]}).json()["decisions"][0]["symbol"] == "KXBTCD-X-T59000"


def test_paper_reset_clears_trading_but_keeps_calibration(client) -> None:
    runtime = client.app.state.runtime
    from cryptoschole.db import Checkpoint, Fill, Position

    with runtime.db.session() as s:
        s.add(Position(symbol="T", side="yes", qty=Dec("5"), avg_price=Dec("0.4"), cost=Dec("2")))
        s.add(Fill(venue="kalshi", symbol="T", side="yes", qty=Dec("5"), price=Dec("0.4")))
        s.add(Checkpoint(ticker="T", series_ticker="KXBTCD", event_ticker="E", minutes=30, ts=clock.now(), tau_s=1800, spot=1.0, sigma=0.5,
                         p_lognormal=0.5, p_student_t=0.5, outcome=1))
        s.commit()
    assert client.get("/api/kalshi/positions").json()["positions"][0]["qty"] == 5.0
    assert client.post("/api/paper/reset", json={"which": "everything"}).status_code == 422
    assert client.post("/api/paper/reset", json={"which": "all"}).json() == {"reset": ["kalshi", "spot", "futures"]}
    assert client.get("/api/kalshi/positions").json()["positions"] == []
    assert client.get("/api/calibration").json()["calibration"]["overall"]["n_all"] == 1  # measurements survive a reset


def test_websocket_pushes_bus_events(client) -> None:
    runtime = client.app.state.runtime
    with client.websocket_connect("/ws") as ws:
        hello = json.loads(ws.receive_text())
        assert hello["topic"] == "hello" and hello["data"]["paper_only"] is True
        runtime.bus.publish("fill", {"venue": "kalshi", "symbol": "T", "qty": Dec("12"), "price": Dec("0.41")})
        runtime.bus.publish("internal-only", {"secret": 1})  # not a public topic: never forwarded
        runtime.bus.publish("engine", {"running": False})
        first, second = json.loads(ws.receive_text()), json.loads(ws.receive_text())
        assert first == {"topic": "fill", "data": {"venue": "kalshi", "symbol": "T", "qty": 12.0, "price": 0.41}}
        assert second == {"topic": "engine", "data": {"running": False}}


async def test_ladder_from_a_live_world(world) -> None:
    """The ladder endpoint logic, exercised directly against the trading world fixture."""
    from types import SimpleNamespace

    from cryptoschole.api import routes

    world.add_market(58899.99, "0.6500", "0.6700")
    cheap = world.add_market(58999.99, "0.4000", "0.4100")
    world.add_market(59099.99, "0.3300", "0.3500")
    await world.ready_kraken()
    world.engine.create_strategy("kalshi_edge", "Edge", {}, strategy_id="edge", status="running")
    await world.adapter.execute(OrderIntent("edge", KALSHI, cheap.ticker, "buy", Dec("10"), side="yes", limit_price=Dec("0.41")))
    runtime = SimpleNamespace(kalshi=world.kalshi, pricing=world.pricing, portfolio=world.portfolio, engine=world.engine, spot=world.spot,
                              vol=world.vol, config=world.config)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(runtime=runtime)))
    ladder = await routes.kalshi_ladder(request, "KXBTCD-E")
    assert ladder["event"]["asset"] == "BTC" and ladder["model"] == "lognormal" and ladder["spot"] == 59000.0
    assert ladder["sigma_move"] == pytest.approx(59000 * 0.6 * (1800 / (365 * 86400)) ** 0.5)
    rows = {row["floor"]: row for row in ladder["rows"]}
    assert list(rows) == [58899.99, 58999.99, 59099.99]
    buy = rows[58999.99]
    assert buy["signal"] == "buy_yes" and buy["best_side"] == "yes" and "edge" in buy["signal_reason"]
    assert buy["yes_ask"] == 0.41 and buy["no_ask"] == 0.60 and buy["position"] == [{"side": "yes", "qty": 10.0, "avg_price": 0.41}]
    assert buy["edge_yes"] == pytest.approx(buy["p_model"] - 0.41 - buy["fee_yes"] - 0.005)
    assert rows[59099.99]["signal"] == "none" and "below the 3¢ minimum" in rows[59099.99]["signal_reason"]
    assert len(ladder["curve"]) == 61 and ladder["curve"][0]["p_lognormal"] > ladder["curve"][-1]["p_lognormal"]
    market_view = await routes.kalshi_ladder(request, "KXBTCD-E", model="market")
    assert all(row["signal"] == "none" for row in market_view["rows"])
    json.dumps(ladder)
    events = routes._events(runtime)
    assert events[0]["event_ticker"] == "KXBTCD-E" and events[0]["tracked"] == 3 and "BTC · above / below" in events[0]["label"]


def test_other_websites_cannot_drive_the_api_through_the_browser(client) -> None:
    """No login, so cross-site state changes are refused; the dashboard, curl and scripts still work."""
    cross = [{"Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example"}, {"Sec-Fetch-Site": "same-site"},
             {"Origin": "https://evil.example"}, {"Origin": "null"}]
    for headers in cross:
        for path in ("/api/kill", "/api/engine/stop", "/api/strategies/kalshi-edge/stop"):
            assert client.post(path, headers=headers).status_code == 403, (headers, path)
        assert client.put("/api/settings/risk", json={"max_daily_loss_usd": 1}, headers=headers).status_code == 403
        assert client.post("/api/paper/reset", json={"which": "all"}, headers=headers).status_code == 403
    health = client.get("/api/health").json()
    assert health["engine"]["kill_switch"]["engaged"] is False and health["engine"]["running"] is True  # nothing happened

    # the dashboard (same origin), a forwarded host (Codespaces), and plain curl are all fine
    assert client.post("/api/engine/stop", headers={"Sec-Fetch-Site": "same-origin", "Origin": "http://testserver"}).status_code == 200
    assert client.post("/api/engine/start", headers={"Origin": "http://testserver"}).status_code == 200
    assert client.post("/api/engine/stop", headers={"Origin": "https://abc-8787.app.github.dev", "X-Forwarded-Host": "abc-8787.app.github.dev"}).status_code == 200
    assert client.post("/api/engine/start").status_code == 200
    assert client.get("/api/state", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 200  # reads are protected by the browser's own CORS rules


def test_other_websites_cannot_read_the_live_feed(client) -> None:
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws", headers={"Origin": "https://evil.example"}) as ws:
            ws.receive_text()
    with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as ws:
        assert json.loads(ws.receive_text())["topic"] == "hello"
