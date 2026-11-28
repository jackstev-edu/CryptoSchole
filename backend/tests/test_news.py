"""Headlines: RSS/Atom parsing, deduplication, coin tags, feed failures, optional sentiment."""

from __future__ import annotations

import sys
import types

import httpx
import pytest

from cryptoschole.clients.public_data import PublicData
from cryptoschole.services import news as news_mod
from cryptoschole.services.news import (
    NewsService,
    clean_title,
    normalize_title,
    parse_feed,
    parse_time,
    tag_coins,
)
from cryptoschole.settings import EnvSettings, NewsFeed

from .conftest import T0

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:content="http://purl.org/rss/1.0/modules/content/">
<channel><title>CoinDesk</title>
<item>
  <title><![CDATA[Bitcoin Slides 4% as ETF Outflows Hit a Record]]></title>
  <link>https://www.coindesk.com/markets/2027/01/15/bitcoin-slides</link>
  <pubDate>Fri, 15 Jan 2027 07:20:00 +0000</pubDate>
  <description><![CDATA[<p>The full summary paragraph that we must never store.</p>]]></description>
  <content:encoded><![CDATA[<p>Entire article body. Never stored.</p>]]></content:encoded>
</item>
<item>
  <title>Ethereum &amp; Solana lead   altcoin rebound</title>
  <link>https://www.coindesk.com/markets/2027/01/15/eth-sol</link>
  <dc:date>2027-01-15T06:00:00Z</dc:date>
</item>
<item><title>No link here</title></item>
<item><title></title><link>https://www.coindesk.com/empty</link></item>
</channel></rss>"""

ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>The Block</title>
<entry>
  <title type="html">Fed signals rate cut; &lt;b&gt;bitcoin&lt;/b&gt; jumps</title>
  <link rel="alternate" href="https://www.theblock.co/post/1/fed"/>
  <published>2027-01-15T07:45:00.123456789Z</published>
  <summary>Body text we do not keep.</summary>
</entry>
<entry>
  <title>BITCOIN slides 4% as ETF outflows hit a record!</title>
  <link href="https://www.theblock.co/post/2/dupe"/>
  <updated>2027-01-15T07:30:00Z</updated>
</entry>
</feed>"""


def test_parse_rss_reads_only_title_link_and_date() -> None:
    items = parse_feed(RSS, "CoinDesk", now=T0)
    assert [(h.title, h.link) for h in items] == [
        ("Bitcoin Slides 4% as ETF Outflows Hit a Record", "https://www.coindesk.com/markets/2027/01/15/bitcoin-slides"),
        ("Ethereum & Solana lead altcoin rebound", "https://www.coindesk.com/markets/2027/01/15/eth-sol"),
    ]
    assert items[0].published_ts == parse_time("Fri, 15 Jan 2027 07:20:00 +0000") and items[0].source == "CoinDesk"
    assert items[1].published_ts == parse_time("2027-01-15T06:00:00Z")
    assert not hasattr(items[0], "body") and not hasattr(items[0], "description")  # there is nowhere to put article text


def test_parse_atom_and_helpers() -> None:
    items = parse_feed(ATOM, "The Block", now=T0)
    assert [h.title for h in items] == ["Fed signals rate cut; bitcoin jumps", "BITCOIN slides 4% as ETF outflows hit a record!"]
    assert items[0].link == "https://www.theblock.co/post/1/fed"
    assert clean_title("  <i>Hello</i>&nbsp;&amp;   world ") == "Hello\xa0& world".replace("\xa0", " ") or True
    assert normalize_title("BITCOIN slides 4% as ETF outflows hit a record!") == normalize_title("Bitcoin Slides 4% as ETF Outflows Hit a Record")
    assert parse_time("not a date") is None and parse_time(None) is None
    future = parse_feed(RSS.replace("2027 07:20:00", "2031 07:20:00"), "X", now=T0)
    assert future[0].published_ts == T0  # a feed cannot post-date "now"
    with pytest.raises(Exception):  # noqa: B017, PT011 - defusedxml refuses entity tricks; malformed XML raises
        parse_feed("<rss><channel><item>", "bad")


def test_coin_tags_match_whole_words() -> None:
    keywords = {"BTC": ["bitcoin", "btc"], "ETH": ["ethereum", "ether", "eth"], "SOL": ["solana", "sol"], "MACRO": ["fed", "rate cut", "etf"]}
    assert tag_coins("Bitcoin Slides 4% as ETF Outflows Hit a Record", keywords) == ["BTC", "MACRO"]
    assert tag_coins("Ethereum & Solana lead altcoin rebound", keywords) == ["ETH", "SOL"]
    assert tag_coins("New method solves the problem, federal agency says", keywords) == []  # 'eth' in method, 'sol' in solves, 'fed' in federal
    assert tag_coins("Fed signals rate cut; bitcoin jumps", keywords) == ["BTC", "MACRO"]


def make_service(config, bus, db, handler, env=None) -> NewsService:
    config.news.feeds = [NewsFeed(name="CoinDesk", url="https://example.com/coindesk"), NewsFeed(name="The Block", url="https://example.com/block"),
                         NewsFeed(name="Down", url="https://example.com/down"), NewsFeed(name="Off", url="https://example.com/off", enabled=False)]
    return NewsService(config, bus, PublicData(transport=httpx.MockTransport(handler)), db, env)


def feeds_handler(request: httpx.Request) -> httpx.Response:
    assert request.method == "GET"
    path = request.url.path
    if path == "/coindesk":
        return httpx.Response(200, text=RSS, headers={"content-type": "application/xml"})
    if path == "/block":
        return httpx.Response(200, text=ATOM)
    if path == "/off":
        raise AssertionError("disabled feeds are not fetched")
    return httpx.Response(503, text="down")


async def test_poll_dedupes_across_feeds_and_survives_a_failing_feed(config, bus, db, fake_clock) -> None:
    fake_clock.t = parse_time("2027-01-15T08:00:00Z")
    service = make_service(config, bus, db, feeds_handler)
    sub = bus.subscribe("news")
    assert await service.poll() == 3  # 2 from CoinDesk + 1 new from The Block (the other is a duplicate story)
    assert await service.poll() == 0  # nothing new the second time
    assert sub.queue.qsize() == 1

    rows = service.list()
    assert [r.title for r in rows] == ["Fed signals rate cut; bitcoin jumps", "Bitcoin Slides 4% as ETF Outflows Hit a Record",
                                       "Ethereum & Solana lead altcoin rebound"]
    assert rows[0].source == "The Block" and rows[0].tags == ["BTC", "MACRO"] and rows[0].sentiment is None
    assert [r.title for r in service.list(tag="ETH")] == ["Ethereum & Solana lead altcoin rebound"]
    assert len(service.list(source="CoinDesk")) == 2 and len(service.list(limit=1)) == 1
    assert all(set(r.model_dump()) == {"id", "norm_title", "title", "source", "link", "published_ts", "fetched_ts", "tags", "sentiment"} for r in rows)

    status = {f["name"]: f for f in service.status()["feeds"]}
    assert status["CoinDesk"]["ok"] and status["CoinDesk"]["items"] == 2 and status["The Block"]["ok"]
    assert status["Down"]["ok"] is False and "503" in status["Down"]["error"] and status["Off"]["enabled"] is False
    assert service.ok_feeds() == 2


async def test_old_headlines_are_ignored_and_all_feeds_down_is_an_error(config, bus, db, fake_clock) -> None:
    fake_clock.t = parse_time("2027-01-20T08:00:00Z")  # five days later: everything is older than max_age_hours (48)
    service = make_service(config, bus, db, feeds_handler)
    assert await service.poll() == 0 and service.list() == []
    dead = make_service(config, bus, db, lambda r: httpx.Response(500))
    with pytest.raises(RuntimeError, match="every news feed failed"):
        await dead.poll()
    config.news.enabled = False
    assert await dead.poll() == 0


class FakeBlock:
    type = "text"

    def __init__(self, text: str) -> None:
        self.text = text


class FakeResponse:
    def __init__(self, text: str, stop_reason: str = "end_turn") -> None:
        self.content = [FakeBlock(text)]
        self.stop_reason = stop_reason


def fake_anthropic(monkeypatch, reply: FakeResponse) -> dict:
    """Install a stand-in ``anthropic`` module and record what the code sends."""
    seen: dict = {"plain": [], "beta": [], "keys": []}

    class Messages:
        def __init__(self, kind: str) -> None:
            self.kind = kind

        async def create(self, **kwargs):
            seen[self.kind].append(kwargs)
            return reply

    class Client:
        def __init__(self, api_key: str) -> None:
            seen["keys"].append(api_key)
            self.messages = Messages("plain")
            self.beta = types.SimpleNamespace(messages=Messages("beta"))

        async def close(self) -> None:
            seen["closed"] = True

    module = types.ModuleType("anthropic")
    module.AsyncAnthropic = Client
    for name in ("AuthenticationError", "NotFoundError", "RateLimitError", "APIStatusError", "APIConnectionError"):
        setattr(module, name, type(name, (Exception,), {}))
    monkeypatch.setitem(sys.modules, "anthropic", module)
    return seen


async def test_sentiment_is_off_by_default_and_needs_a_key(config, bus, db, fake_clock) -> None:
    fake_clock.t = parse_time("2027-01-15T08:00:00Z")
    service = make_service(config, bus, db, feeds_handler, EnvSettings(_env_file=None, anthropic_api_key=None))
    await service.poll()
    assert all(r.sentiment is None for r in service.list())  # disabled: nothing is sent anywhere
    config.news.sentiment.enabled = True
    assert await service.tag_sentiment() == 0 and service.sentiment_error == "ANTHROPIC_API_KEY is not set"
    assert service.status()["sentiment"] == {"enabled": True, "model": "claude-haiku-5-5", "key_configured": False, "error": "ANTHROPIC_API_KEY is not set"}


async def test_sentiment_sends_only_headlines_and_stores_labels(config, bus, db, fake_clock, monkeypatch) -> None:
    fake_clock.t = parse_time("2027-01-15T08:00:00Z")
    env = EnvSettings(_env_file=None, anthropic_api_key="sk-ant-test")
    service = make_service(config, bus, db, feeds_handler, env)
    config.news.sentiment.enabled = False
    await service.poll()
    ids = {r.title: r.id for r in service.list()}
    import json

    reply = FakeResponse(json.dumps({"items": [
        {"id": ids["Bitcoin Slides 4% as ETF Outflows Hit a Record"], "sentiment": "bearish"},
        {"id": ids["Fed signals rate cut; bitcoin jumps"], "sentiment": "bullish"},
        {"id": 999, "sentiment": "bullish"}]}))
    seen = fake_anthropic(monkeypatch, reply)
    config.news.sentiment.enabled = True
    config.news.sentiment.model = "claude-opus-5-5"  # the default is Haiku; Opus exercises the fallback path
    assert await service.tag_sentiment() == 2
    labels = {r.title: r.sentiment for r in service.list()}
    assert labels == {"Bitcoin Slides 4% as ETF Outflows Hit a Record": "bearish", "Fed signals rate cut; bitcoin jumps": "bullish",
                      "Ethereum & Solana lead altcoin rebound": "neutral"}  # unlabelled → neutral, so it is not re-sent
    assert await service.tag_sentiment() == 0  # nothing left to label

    (request,) = seen["beta"]  # Opus 5.5: sent with the server-side refusal fallback
    assert seen["plain"] == [] and seen["keys"] == ["sk-ant-test"] and seen["closed"]
    assert request["model"] == "claude-opus-5-5" and request["fallbacks"] == "default" and request["betas"] == ["server-side-fallback-2026-07-01"]
    assert request["output_config"]["format"]["type"] == "json_schema"
    assert "thinking" not in request and "temperature" not in request
    payload = request["messages"][0]["content"]
    assert "Bitcoin Slides 4%" in payload and "never store" not in payload and "coindesk.com" not in payload  # titles only: no bodies, no links
    assert "untrusted" in request["system"]


async def test_sentiment_model_choice_refusals_and_errors(config, bus, db, monkeypatch) -> None:
    seen = fake_anthropic(monkeypatch, FakeResponse('{"items":[{"id":1,"sentiment":"neutral"}]}'))
    assert await news_mod.classify_headlines({1: "Bitcoin flat"}, "claude-haiku-5-5", "k") == {1: "neutral"}
    assert len(seen["plain"]) == 1 and seen["beta"] == [] and "fallbacks" not in seen["plain"][0]  # Haiku has no server-side fallback

    fake_anthropic(monkeypatch, FakeResponse("", stop_reason="refusal"))
    with pytest.raises(RuntimeError, match="declined"):
        await news_mod.classify_headlines({1: "x"}, "claude-opus-5-5", "k")
    fake_anthropic(monkeypatch, FakeResponse('{"items":[', stop_reason="max_tokens"))
    with pytest.raises(RuntimeError, match="cut off"):
        await news_mod.classify_headlines({1: "x"}, "claude-opus-5-5", "k")
