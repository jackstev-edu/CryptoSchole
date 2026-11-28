"""Checkpoints: at fixed times before expiry, log what the model and the market each said.

These are measurements, not trades: they are recorded whether or not the engine is
trading, and scored once Kalshi publishes the result.
"""

from __future__ import annotations

import structlog
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from .. import clock
from ..db import Checkpoint, Database
from ..services.kalshi_data import KalshiData
from ..services.pricing import PricingService
from ..settings import ConfigStore

log = structlog.get_logger(__name__)

#: A checkpoint is taken the first time tau drops to its mark, and no later than this many seconds after.
GRACE_SECONDS = 45.0


class CheckpointRecorder:
    def __init__(self, config: ConfigStore, db: Database, kalshi: KalshiData, pricing: PricingService) -> None:
        self.config = config
        self.db = db
        self.kalshi = kalshi
        self.pricing = pricing
        self._done: set[tuple[str, float]] = set()
        self._tickers: set[str] = set()
        with db.session() as s:
            for ticker, minutes, outcome in s.exec(select(Checkpoint.ticker, Checkpoint.minutes, Checkpoint.outcome)).all():
                self._done.add((ticker, minutes))
                if outcome is None:
                    self._tickers.add(ticker)

    def open_tickers(self) -> set[str]:
        """Tickers with unscored checkpoints: these must stay tracked until they settle."""
        return set(self._tickers)

    def forget(self, ticker: str) -> None:
        self._tickers.discard(ticker)

    def record_due(self, now: float | None = None) -> int:
        now = clock.now() if now is None else now
        marks = sorted(self.config.app.kalshi.checkpoints_minutes, reverse=True)
        written = 0
        for market in self.kalshi.tracked_markets():
            if not market.is_open or not market.strike_known:
                continue
            tau = market.close_ts - now
            for minutes in marks:
                mark = minutes * 60.0
                if not (mark - GRACE_SECONDS < tau <= mark) or (market.ticker, minutes) in self._done:
                    continue
                quote = self.pricing.quote(market, now)
                if quote is None or quote.p("lognormal") is None:
                    continue
                self._done.add((market.ticker, minutes))
                row = Checkpoint(
                    ticker=market.ticker, series_ticker=market.series_ticker, event_ticker=market.event_ticker, asset=market.asset,
                    minutes=minutes, ts=now, tau_s=tau, spot=quote.spot, sigma=quote.sigma,
                    p_lognormal=quote.p("lognormal"), p_student_t=quote.p("student_t") or quote.p("lognormal"),
                    p_market=quote.p("market"),
                    yes_bid=None if quote.yes_bid is None else float(quote.yes_bid),
                    yes_ask=None if quote.yes_ask is None else float(quote.yes_ask),
                    inputs=quote.snapshot(),
                )
                try:
                    with self.db.session() as s:
                        s.add(row)
                        s.commit()
                    self._tickers.add(market.ticker)
                    written += 1
                except IntegrityError:
                    pass  # another run already took this checkpoint
        return written

    def score(self, ticker: str, result: str) -> int:
        """Attach the outcome to every checkpoint of a settled market."""
        outcome = 1 if result == "yes" else 0
        with self.db.session() as s:
            rows = s.exec(select(Checkpoint).where(Checkpoint.ticker == ticker, Checkpoint.outcome.is_(None))).all()
            for row in rows:
                row.outcome = outcome
                s.add(row)
            s.commit()
        self.forget(ticker)
        return len(rows)
