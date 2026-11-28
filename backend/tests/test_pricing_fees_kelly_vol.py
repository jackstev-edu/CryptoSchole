"""Fee rounding, edge after costs, Kelly sizing, price ticks and vol estimators."""

from __future__ import annotations

import math
import random
from decimal import Decimal as Dec

import pytest

from cryptoschole.clock import SECONDS_PER_YEAR as YEAR
from cryptoschole.pricing import vol
from cryptoschole.pricing.fees import FeeSchedule, ceil_to_cent, maker_fee, taker_fee
from cryptoschole.pricing.kelly import edge_after_costs, kelly_contracts, kelly_fraction
from cryptoschole.pricing.ticks import PriceGrid

# ----------------------------------------------------------------------------- fees


@pytest.mark.parametrize(("count", "price", "expected"), [
    (1, "0.50", "0.02"),      # 0.07 × 0.25 = 0.0175 → 2¢
    (100, "0.50", "1.75"),    # exactly 175¢: no bump
    (10, "0.41", "0.17"),     # 0.07 × 10 × 0.41 × 0.59 = 0.16933 → 17¢
    (12, "0.41", "0.21"),     # 0.203196 → 21¢
    (1, "0.99", "0.01"),      # 0.000693 → rounds UP to 1¢
    (1, "0.01", "0.01"),
    (3, "0.05", "0.01"),      # 0.009975 → 1¢
    ("12.26", "0.33", "0.19"),  # fractional contracts: 0.18975... → 19¢
])
def test_taker_fee_rounds_up_to_the_cent(count, price, expected) -> None:
    assert taker_fee(count, price) == Dec(expected)


def test_fee_is_exact_decimal_not_float() -> None:
    assert ceil_to_cent(Dec("1.7500")) == Dec("1.75")  # an exact cent never bumps
    assert ceil_to_cent(Dec("1.75000001")) == Dec("1.76")
    assert isinstance(taker_fee(7, "0.37"), Dec)
    assert taker_fee(0, "0.5") == 0 and taker_fee(5, "0") == 0 and taker_fee(5, "1") == 0


def test_maker_fee_and_series_metadata() -> None:
    assert maker_fee(100, "0.50") == Dec("0.44")  # 0.0175 × 25 = 0.4375 → 44¢
    plain = FeeSchedule.from_series({"fee_type": "quadratic", "fee_multiplier": 1})
    assert plain.fee(100, "0.5") == Dec("1.75")
    assert plain.fee(100, "0.5", maker=True) == 0  # makers pay nothing on plain quadratic series
    with_maker = FeeSchedule.from_series({"fee_type": "quadratic_with_maker_fees", "fee_multiplier": 1})
    assert with_maker.fee(100, "0.5", maker=True) == Dec("0.44")
    combo = FeeSchedule.from_series({"fee_type": "quadratic_with_combo_maker_fees", "fee_multiplier": 1})
    assert combo.fee(100, "0.5", maker=True) == Dec("0.88")
    half = FeeSchedule.from_series({"fee_type": "quadratic", "fee_multiplier": 0.5})
    assert half.fee(100, "0.5") == Dec("0.88")  # 0.035 × 25 = 0.875 → 88¢
    assert FeeSchedule.from_series(None).taker_rate == Dec("0.07")
    assert plain.fee_per_contract(12, "0.41") == Dec("0.21") / 12


# ----------------------------------------------------------------------------- edge + Kelly


def test_edge_after_costs_both_sides() -> None:
    fees = FeeSchedule()
    yes = edge_after_costs("yes", 0.47, Dec("0.41"), fees=fees, count=12, slippage_buffer=0.005)
    assert yes.fee_per_contract == pytest.approx(0.21 / 12)
    assert yes.edge == pytest.approx(0.47 - 0.41 - 0.0175 - 0.005)
    no = edge_after_costs("no", 0.47, Dec("0.58"), fees=fees, count=10)
    assert no.p_model == pytest.approx(0.53)
    assert no.edge == pytest.approx(0.53 - 0.58 - float(fees.fee(10, "0.58")) / 10)
    assert yes.all_in_cost == pytest.approx(0.41 + 0.0175)


def test_kelly_fraction_formula() -> None:
    assert kelly_fraction(0.6, 0.5) == pytest.approx(0.2)        # (0.6 − 0.5)/(1 − 0.5)
    assert kelly_fraction(0.47, 0.4275) == pytest.approx((0.47 - 0.4275) / (1 - 0.4275))
    assert kelly_fraction(0.4, 0.5) == 0.0                       # no edge → no bet
    assert kelly_fraction(0.9, 1.0) == 0.0 and kelly_fraction(0.9, 0.0) == 0.0
    # Kelly maximizes expected log growth: nudging the stake either way must not improve it
    p, c = 0.6, 0.5
    f = kelly_fraction(p, c)

    def growth(x: float) -> float:
        return p * math.log(1 + x * (1 - c) / c) + (1 - p) * math.log(1 - x)

    assert growth(f) > growth(f * 0.9) and growth(f) > growth(f * 1.1)


def test_kelly_contracts_scaling_and_caps() -> None:
    # f* = 0.2, quarter Kelly on $1000 = $50 stake at 50¢ all-in → 100 contracts
    assert kelly_contracts(0.6, 0.5, 1000, kelly_scale=0.25) == Dec("100.00")
    assert kelly_contracts(0.6, 0.5, 1000, kelly_scale=0.25, max_cost=20) == Dec("40.00")
    assert kelly_contracts(0.6, 0.5, 1000, kelly_scale=0.25, max_contracts=25) == Dec("25")
    assert kelly_contracts(0.4, 0.5, 1000) == 0
    assert kelly_contracts(0.6, 0.5, 0) == 0
    assert kelly_contracts(0.52, 0.5, 100, kelly_scale=0.25) == Dec("2.00")  # floored to 0.01 contracts
    assert kelly_contracts(0.9, 0.3, 100, kelly_scale=0.25) == Dec("71.42")


# ----------------------------------------------------------------------------- ticks


def test_price_grid_linear_and_tapered() -> None:
    linear = PriceGrid.from_market({"price_ranges": [{"start": "0.0000", "end": "1.0000", "step": "0.0100"}]})
    assert linear.round("0.4149", "down") == Dec("0.41") and linear.round("0.4101", "up") == Dec("0.42")
    assert linear.is_valid("0.41") and not linear.is_valid("0.415")
    tapered = PriceGrid.from_market({"price_ranges": [
        {"start": "0.0000", "end": "0.1000", "step": "0.0010"},
        {"start": "0.1000", "end": "0.9000", "step": "0.0100"},
        {"start": "0.9000", "end": "1.0000", "step": "0.0010"},
    ]})
    assert tapered.step_at(Dec("0.021")) == Dec("0.001") and tapered.step_at(Dec("0.5")) == Dec("0.01")
    assert tapered.is_valid("0.021") and tapered.is_valid("0.979") and not tapered.is_valid("0.455")
    assert tapered.round("0.0214", "down") == Dec("0.021") and tapered.round("0.4567", "up") == Dec("0.46")
    assert tapered.min_step == Dec("0.001")
    assert PriceGrid.from_market({}).round("1.7") == Dec(1)  # clamped; default grid is 1¢
    assert PriceGrid.from_market({"price_ranges": [{"start": "x"}]}).min_step == Dec("0.01")


# ----------------------------------------------------------------------------- vol


def _gbm(sigma: float, n: int, dt: float, seed: int = 1, s0: float = 59000.0) -> list[float]:
    rng = random.Random(seed)
    step = sigma * math.sqrt(dt / YEAR)
    path = [s0]
    for _ in range(n):
        path.append(path[-1] * math.exp(step * rng.gauss(0, 1) - 0.5 * step * step))
    return path


def test_ewma_recovers_the_true_vol() -> None:
    path = _gbm(0.6, 20000, 1.0)
    est = vol.EWMAVol(0.999)  # long memory so the estimate is tight
    for a, b in zip(path, path[1:], strict=False):
        est.update(math.log(b / a), 1.0)
    assert est.value == pytest.approx(0.6, rel=0.08)
    assert vol.EWMAVol().value is None
    # the dt normalization makes a 60 s grid give the same answer as a 1 s grid
    coarse = vol.EWMAVol(0.99)
    for a, b in zip(path[::60], path[60::60], strict=False):
        coarse.update(math.log(b / a), 60.0)
    assert coarse.value == pytest.approx(0.6, rel=0.25)
    with pytest.raises(ValueError):
        vol.EWMAVol(1.0)


def test_ewma_recursion_is_riskmetrics() -> None:
    est = vol.EWMAVol(0.94)
    est.update(0.001, 1.0)
    est.update(0.002, 1.0)
    assert est.rate == pytest.approx(0.94 * 0.001**2 + 0.06 * 0.002**2)
    est.update(float("nan"), 1.0)
    est.update(0.1, 0.0)
    assert est.count == 2


def test_range_estimators_recover_the_true_vol() -> None:
    path = _gbm(0.5, 60 * 600, 1.0, seed=3)
    bars = [path[i : i + 61] for i in range(0, len(path) - 60, 60)]
    o = [b[0] for b in bars]
    h = [max(b) for b in bars]
    low = [min(b) for b in bars]
    c = [b[-1] for b in bars]
    assert vol.close_to_close(c, 60.0) == pytest.approx(0.5, rel=0.12)
    # discretely sampled highs/lows understate the true range, so the range estimators read a little low
    assert vol.parkinson(h, low, 60.0) == pytest.approx(0.5, rel=0.2)
    assert vol.garman_klass(o, h, low, c, 60.0) == pytest.approx(0.5, rel=0.2)
    assert vol.parkinson([1.0], [1.0], 60.0) is None and vol.garman_klass([1], [1], [1], [1], 60.0) is None


def test_blend_fades_toward_realized_as_expiry_nears() -> None:
    comps = {"ewma_1m": 0.40}
    kw = {"implied": 0.60, "components": comps, "weights": {"ewma_1m": 1.0}}
    far = vol.blend(tau_seconds=8 * 3600, **kw)
    assert far.implied_weight == 0.5 and far.sigma == pytest.approx(0.5) and far.source == "blend"
    mid = vol.blend(tau_seconds=2 * 3600, **kw)
    assert mid.implied_weight == pytest.approx(0.25) and mid.sigma == pytest.approx(0.25 * 0.6 + 0.75 * 0.4)
    near = vol.blend(tau_seconds=0, **kw)
    assert near.implied_weight == 0 and near.sigma == pytest.approx(0.40)
    assert vol.implied_weight_for_tau(0.5, 3600, 4 * 3600) == pytest.approx(0.125)


def test_blend_handles_missing_inputs_and_bounds() -> None:
    weights = {"ewma_1s": 0.2, "ewma_1m": 0.4, "parkinson": 0.2, "garman_klass": 0.2}
    only_two = vol.blend(implied=None, components={"ewma_1s": 0.5, "ewma_1m": 0.8, "parkinson": None, "garman_klass": None},
                         weights=weights, tau_seconds=3600)
    assert only_two.source == "realized" and only_two.sigma == pytest.approx((0.2 * 0.5 + 0.4 * 0.8) / 0.6)
    assert vol.blend(implied=0.55, components={}, weights=weights, tau_seconds=3600).source == "implied"
    nothing = vol.blend(implied=None, components={}, weights=weights, tau_seconds=3600, floor=0.05)
    assert nothing.source == "floor" and nothing.sigma == 0.05
    assert vol.blend(implied=9.0, components={"ewma_1m": 9.0}, weights=weights, tau_seconds=1e6, cap=3.0).sigma == 3.0
    assert vol.blend(implied=0.5, components={"ewma_1m": 0.4}, weights=weights, tau_seconds=10, manual=0.77).sigma == 0.77
