"""Binary pricing: textbook digital, both averaging regimes, Student-t, strike types, Greeks, up/down."""

from __future__ import annotations

import math
import random

import pytest

from cryptoschole.clock import SECONDS_PER_YEAR as YEAR
from cryptoschole.pricing import binary, bs
from cryptoschole.pricing.binary import AveragingSpec

NO_AVG = AveragingSpec(window_seconds=0.0)
W60 = AveragingSpec(window_seconds=60.0, sample_seconds=0.0)  # the continuous textbook formulas
ON_CLOSE = AveragingSpec(window_seconds=60.0, last_print_offset_seconds=0.0)  # 60 prints, the last one on the close
BEFORE_CLOSE = AveragingSpec(window_seconds=60.0)  # default: 60 prints, the last one a second before the close


def test_cash_or_nothing_matches_textbook_n_d2() -> None:
    # Hull's example again: digital call = e^{-rT} N(d2) = 0.9512 × 0.7349
    S, K, sigma, T, r = 42.0, 40.0, 0.20, 0.5, 0.10
    p = binary.prob_above(S, K, sigma, T * YEAR, r=r, spec=NO_AVG)
    assert p == pytest.approx(bs.cdf(0.6278), abs=1e-4)
    assert binary.fair_price(p, T * YEAR, r) == pytest.approx(0.6991, abs=2e-4)
    # below = 1 − above ; range = difference of two digitals
    assert binary.prob_between(S, 0.0, K, sigma, T * YEAR, r=r, spec=NO_AVG) == pytest.approx(1 - p)
    hi = binary.prob_above(S, 45.0, sigma, T * YEAR, r=r, spec=NO_AVG)
    assert binary.prob_between(S, K, 45.0, sigma, T * YEAR, r=r, spec=NO_AVG) == pytest.approx(p - hi)


def test_at_the_money_is_just_under_one_half() -> None:
    p = binary.prob_above(59000, 59000, 0.5, 3600, spec=NO_AVG)
    assert 0.495 < p < 0.5  # the −sigma²tau/2 drift of the lognormal


def test_regime_one_uses_tau_minus_two_thirds_w() -> None:
    sigma, tau = 0.6, 900.0
    assert binary.effective_variance(sigma, tau, W60) == pytest.approx(sigma**2 * (tau - 40.0) / YEAR)
    # so the averaged contract equals an un-averaged one with 40 fewer seconds
    assert binary.prob_above(59000, 59100, sigma, tau, spec=W60) == pytest.approx(
        binary.prob_above(59000, 59100, sigma, tau - 40.0, spec=NO_AVG))
    # less variance → an out-of-the-money strike is less likely
    assert binary.prob_above(59000, 59100, sigma, tau, spec=W60) < binary.prob_above(59000, 59100, sigma, tau, spec=NO_AVG)
    with pytest.raises(ValueError):
        binary.effective_variance(sigma, 30.0, W60)


def test_regime_two_mean_and_sd_formula() -> None:
    S, sigma, tau, a_obs = 59000.0, 0.6, 20.0, 58990.0
    mean, sd = binary.averaged_normal(S, sigma, tau, a_obs, W60)
    assert mean == pytest.approx((40 * a_obs + 20 * S) / 60)
    sigma_s = sigma / math.sqrt(YEAR)
    assert sd == pytest.approx((20 / 60) * S * sigma_s * math.sqrt(20 / 3))
    K = 59000.0
    assert binary.prob_above(S, K, sigma, tau, obs_mean=a_obs, spec=W60) == pytest.approx(1 - bs.cdf((K - mean) / sd))
    # the observed part dominates: a low running mean drags the probability down
    assert binary.prob_above(S, K, sigma, tau, obs_mean=58900.0, spec=W60) < 0.01
    assert binary.prob_above(S, K, sigma, tau, obs_mean=59100.0, spec=W60) > 0.99


def test_regimes_agree_at_the_window_boundary() -> None:
    S, K, sigma = 59000.0, 59010.0, 0.7
    for spec in (W60, ON_CLOSE, BEFORE_CLOSE):
        edge = spec.first_print_before_close  # the first print is taken this long before the close
        before = binary.prob_above(S, K, sigma, edge + 0.001, spec=spec)
        just_inside = binary.prob_above(S, K, sigma, edge - 0.001, obs_mean=S, spec=spec)
        assert before == pytest.approx(just_inside, abs=2e-4)


def test_discrete_prints_use_the_exact_sum_of_squares() -> None:
    """k prints still to come, the next one a full second away: Var(sum) = k(k+1)(2k+1)/6."""
    for k in (1, 7, 30, 59):
        seconds, weight = binary.averaging_terms(float(k), ON_CLOSE)
        assert seconds == pytest.approx(k * (k + 1) * (2 * k + 1) / 6 / 3600) and weight == pytest.approx(k / 60)
        # one second later in the default convention (last print a second before the close)
        assert binary.averaging_terms(k + 1.0, BEFORE_CLOSE) == pytest.approx((seconds, weight))
    # at 30 prints that is about 5% more variance than the continuous tau³/3 ...
    assert binary.averaging_terms(30.0, ON_CLOSE)[0] / binary.averaging_terms(30.0, W60)[0] == pytest.approx(9455 / 9000)
    # ... and about 5% LESS when the last print is a second before the close: the convention matters
    assert binary.averaging_terms(30.0, BEFORE_CLOSE)[0] / binary.averaging_terms(30.0, W60)[0] == pytest.approx(8555 / 9000)
    # before the window: tau − c, with c either side of the continuous 2w/3 = 40 s
    assert binary.averaging_terms(900.0, ON_CLOSE) == pytest.approx((900 - 59 * 241 / 360, 1.0))
    assert binary.averaging_terms(900.0, BEFORE_CLOSE) == pytest.approx((899 - 59 * 241 / 360, 1.0))
    assert binary.effective_variance(0.6, 900.0, BEFORE_CLOSE) == pytest.approx(0.36 * (899 - 59 * 241 / 360) / YEAR)
    # once every print is in, nothing is left to vary
    assert binary.averaging_terms(0.5, BEFORE_CLOSE) == (0.0, 0.0)
    assert binary.prob_above(59000, 59001, 0.6, 0.5, obs_mean=59002.0) == 1.0
    assert BEFORE_CLOSE.prints == 60 and BEFORE_CLOSE.first_print_before_close == 60.0 and ON_CLOSE.first_print_before_close == 59.0


def test_discrete_variance_is_continuous_and_increasing_in_tau() -> None:
    for spec in (ON_CLOSE, BEFORE_CLOSE):
        previous = -1.0
        for i in range(1, 1300):
            tau = i * 0.05
            seconds, weight = binary.averaging_terms(tau, spec)
            assert seconds >= previous and 0.0 <= weight <= 1.0
            assert seconds - max(previous, 0.0) < 0.06  # no jumps as prints roll off
            previous = seconds


def test_discrete_sd_matches_monte_carlo_in_both_conventions() -> None:
    """Simulate one-second prints; the sd of the final average matches the formula, not its neighbours."""
    rng = random.Random(11)
    S, sigma, tau, n_paths = 59000.0, 0.8, 30, 40000
    step = S * sigma / math.sqrt(YEAR)
    on_close, before_close = [], []
    for _ in range(n_paths):
        s, path = S, []
        for _ in range(tau):
            s += step * rng.gauss(0, 1)
            path.append(s)
        on_close.append((30 * S + sum(path)) / 60)  # prints 1..30 s ahead
        before_close.append((31 * S + sum(path[:-1])) / 60)  # prints 1..29 s ahead; the one at "now" is S

    def sd(values: list[float]) -> float:
        mean = sum(values) / len(values)
        return math.sqrt(sum((v - mean) ** 2 for v in values) / (len(values) - 1))

    assert binary.averaged_normal(S, sigma, tau, S, ON_CLOSE)[1] == pytest.approx(sd(on_close), rel=0.012)
    assert binary.averaged_normal(S, sigma, tau, S, BEFORE_CLOSE)[1] == pytest.approx(sd(before_close), rel=0.012)
    # the two conventions are about 5% apart in sd, so the test can tell them apart
    assert sd(on_close) / sd(before_close) == pytest.approx(math.sqrt(9455 / 8555), rel=0.02)


def test_expiry_and_degenerate_inputs() -> None:
    assert binary.prob_above(59000, 58999, 0.5, 0.0) == 1.0
    assert binary.prob_above(59000, 59001, 0.5, 0.0) == 0.0
    assert binary.prob_above(59000, 59001, 0.5, -5.0, obs_mean=59002.0) == 1.0  # settled on the observed average
    assert binary.prob_above(59000, 58000, 0.0, 600.0) == 1.0
    assert binary.prob_above(59000, 0.0, 0.5, 600.0) == 1.0
    assert binary.prob_above(59000, math.inf, 0.5, 600.0) == 0.0


def test_averaging_formula_matches_monte_carlo() -> None:
    """Simulate 1-second paths and average the last 60 values: both regimes within MC error."""
    rng = random.Random(7)
    S, sigma, n_paths = 59000.0, 0.8, 4000
    sigma_s = sigma / math.sqrt(YEAR)

    def simulate(tau: int, observed: list[float]) -> float:
        hits = 0
        k = strike
        for _ in range(n_paths):
            s, tail = S, list(observed)
            for _ in range(tau):
                s *= math.exp(sigma_s * rng.gauss(0, 1) - 0.5 * sigma_s**2)
                tail.append(s)
            hits += sum(tail[-60:]) / 60 >= k
        return hits / n_paths

    strike = S * math.exp(0.6 * sigma_s * math.sqrt(300))
    assert binary.prob_above(S, strike, sigma, 300, spec=W60) == pytest.approx(simulate(300, []), abs=0.03)
    assert binary.prob_above(S, strike, sigma, 300, spec=ON_CLOSE) == pytest.approx(binary.prob_above(S, strike, sigma, 300, spec=W60), abs=1e-3)

    observed = [S - 3.0] * 40  # 40 s of the window already seen, running mean S − 3
    strike = S + 1.0
    model = binary.prob_above(S, strike, sigma, 20, obs_mean=S - 3.0, spec=W60)
    assert model == pytest.approx(simulate(20, observed), abs=0.03)


def test_trimmed_mean_flag_reduces_variance_slightly() -> None:
    plain = binary.effective_variance(0.6, 120.0, W60)
    trimmed = binary.effective_variance(0.6, 120.0, AveragingSpec(60.0, trimmed=True, trimmed_variance_factor=0.92, sample_seconds=0.0))
    for spec in (ON_CLOSE, BEFORE_CLOSE):
        cut = AveragingSpec(60.0, True, 0.92, spec.sample_seconds, spec.last_print_offset_seconds)
        assert 0.9 < binary.effective_variance(0.6, 120.0, cut) / binary.effective_variance(0.6, 120.0, spec) < 1.0
    assert trimmed < plain and trimmed > 0.9 * plain


def test_student_t_has_fatter_tails_and_same_centre() -> None:
    S, sigma, tau = 59000.0, 0.6, 1800.0
    sd = math.sqrt(binary.effective_variance(sigma, tau))
    far = S * math.exp(4 * sd)
    near = S * math.exp(0.5 * sd)
    assert binary.prob_above(S, far, sigma, tau, model="student_t", nu=4) > 5 * binary.prob_above(S, far, sigma, tau)
    assert binary.prob_above(S, near, sigma, tau, model="student_t", nu=4) < binary.prob_above(S, near, sigma, tau)
    centre = S * math.exp(-0.5 * sd * sd)
    assert binary.prob_above(S, centre, sigma, tau, model="student_t", nu=4) == pytest.approx(0.5)
    # as nu → infinity the t converges to the normal
    assert binary.prob_above(S, near, sigma, tau, model="student_t", nu=1e6) == pytest.approx(
        binary.prob_above(S, near, sigma, tau), abs=1e-5)
    with pytest.raises(ValueError):
        binary.prob_above(S, near, sigma, tau, model="student_t", nu=2.0)


@pytest.mark.parametrize(("kind", "floor", "cap", "expected"), [
    ("greater", 59199.99, None, (59199.995, math.inf)),      # "$59,200 or above"
    ("greater_or_equal", 59220.92, None, (59220.915, math.inf)),
    ("less", None, 52200.0, (0.0, 52199.995)),               # "$52,199.99 or below"
    ("between", 70700.0, 70799.99, (70699.995, 70799.995)),  # "$70,700 to 70,799.99"
])
def test_yes_interval_is_exact_for_each_strike_type(kind, floor, cap, expected) -> None:
    assert binary.yes_interval(kind, floor, cap) == pytest.approx(expected)


def test_adjacent_contracts_partition_probability() -> None:
    """above/below/range buckets of one event must sum to exactly 1."""
    S, sigma, tau = 59150.0, 0.55, 2400.0
    lo = binary.yes_interval("less", None, 59000.0)
    mid1 = binary.yes_interval("between", 59000.0, 59099.99)
    mid2 = binary.yes_interval("between", 59100.0, 59199.99)
    hi = binary.yes_interval("greater", 59199.99, None)
    total = sum(binary.prob_between(S, a, b, sigma, tau) for a, b in (lo, mid1, mid2, hi))
    assert total == pytest.approx(1.0, abs=1e-12)
    with pytest.raises(ValueError):
        binary.yes_interval("custom", 1.0, 2.0)


@pytest.mark.parametrize(("S", "K", "sigma", "tau"), [
    (59000.0, 59100.0, 0.55, 3000.0), (59000.0, 58800.0, 0.9, 600.0), (1650.0, 1655.0, 0.7, 1500.0),
])
def test_binary_greeks_match_finite_differences(S, K, sigma, tau) -> None:
    g = binary.interval_greeks(S, K, math.inf, sigma, tau)

    def p(s=S, vol=sigma, t=tau):
        return binary.prob_above(s, K, vol, t)

    h = S * 1e-5
    assert g.prob == pytest.approx(p())
    assert g.delta == pytest.approx((p(s=S + h) - p(s=S - h)) / (2 * h), rel=1e-5)
    assert g.gamma == pytest.approx((p(s=S + h) - 2 * p() + p(s=S - h)) / h**2, rel=2e-3, abs=1e-12)
    assert g.vega == pytest.approx((p(vol=sigma + 1e-5) - p(vol=sigma - 1e-5)) / 2e-5, rel=1e-5)
    assert g.theta == pytest.approx((p(t=tau - 0.5) - p(t=tau + 0.5)) / 1.0, rel=1e-3)
    assert not g.clamped
    # documented closed form: delta = phi(d2) / (S sigma sqrt(tau_eff))
    v = binary.effective_variance(sigma, tau)
    d2 = (math.log(S / K) - 0.5 * v) / math.sqrt(v)
    assert g.delta == pytest.approx(bs.pdf(d2) / (S * math.sqrt(v)))


def test_range_greeks_are_differences_and_sign_flips_across_the_bucket() -> None:
    sigma, tau = 0.55, 1800.0
    below = binary.interval_greeks(58900.0, 59000.0, 59100.0, sigma, tau)
    above = binary.interval_greeks(59200.0, 59000.0, 59100.0, sigma, tau)
    assert below.delta > 0 > above.delta
    lo = binary.interval_greeks(58900.0, 59000.0, math.inf, sigma, tau)
    hi = binary.interval_greeks(58900.0, 59100.0, math.inf, sigma, tau)
    assert below.delta == pytest.approx(lo.delta - hi.delta)


def test_greeks_are_clamped_near_expiry() -> None:
    S, K, sigma = 59000.0, 59000.01, 0.6
    one_second = binary.interval_greeks(S, K, math.inf, sigma, 1.0, obs_mean=S, min_tau_s=30.0)
    at_floor = binary.interval_greeks(S, K, math.inf, sigma, 30.0, obs_mean=S, min_tau_s=30.0)
    assert one_second.clamped and not at_floor.clamped
    assert one_second.delta == pytest.approx(at_floor.delta)  # never larger than at the floor
    assert math.isfinite(one_second.gamma)
    unclamped = binary.interval_greeks(S, K, math.inf, sigma, 2.0, obs_mean=S, min_tau_s=0.5)  # one print still to come
    assert unclamped.delta > 2 * one_second.delta  # the spike the clamp protects against


def test_up_down_states() -> None:
    S, sigma = 59000.0, 0.6
    open_ts, close_ts = 1_000_000.0, 1_000_900.0
    known = binary.prob_up_down(S, sigma, now=open_ts + 300, open_ts=open_ts, close_ts=close_ts, strike=58950.0)
    assert known.state == "known" and known.strike == 58950.0
    assert known.prob == pytest.approx(binary.prob_above(S, 58950.0, sigma, 600.0))

    est = binary.prob_up_down(S, sigma, now=open_ts + 5, open_ts=open_ts, close_ts=close_ts, start_window_mean=59020.0)
    assert est.state == "estimated" and est.strike == 59020.0 and est.prob < 0.5

    future = binary.prob_up_down(S, sigma, now=open_ts - 600, open_ts=open_ts, close_ts=close_ts)
    assert future.state == "future" and future.strike is None
    assert 0.49 < future.prob < 0.5

    # inside the starting window, with price now above the part already observed → "up" is favoured
    forming = binary.prob_up_down(S, sigma, now=open_ts - 20, open_ts=open_ts, close_ts=close_ts,
                                  start_window_mean=58980.0, start_window_observed_s=40.0)
    assert forming.state == "forming" and forming.prob > 0.5
    assert forming.strike == pytest.approx((40 * 58980.0 + 20 * S) / 60)
    flat = binary.prob_up_down(S, sigma, now=open_ts - 20, open_ts=open_ts, close_ts=close_ts,
                               start_window_mean=S, start_window_observed_s=40.0)
    assert flat.prob == pytest.approx(0.5)
