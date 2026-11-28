"""Black–Scholes vanilla pricing against textbook values, parity, Greeks vs finite differences, PDE."""

from __future__ import annotations

import math

import pytest

from cryptoschole.pricing import bs


def test_hull_textbook_example() -> None:
    # Hull, Options Futures & Other Derivatives: S=42, K=40, r=10%, sigma=20%, T=0.5
    d1, d2 = bs.d1_d2(42, 40, 0.20, 0.5, 0.10)
    assert d1 == pytest.approx(0.7693, abs=1e-4)
    assert d2 == pytest.approx(0.6278, abs=1e-4)
    assert bs.price(42, 40, 0.20, 0.5, 0.10, "call") == pytest.approx(4.76, abs=0.005)
    assert bs.price(42, 40, 0.20, 0.5, 0.10, "put") == pytest.approx(0.81, abs=0.005)


def test_atm_reference_values() -> None:
    # S=K=100, r=5%, sigma=20%, T=1: the standard reference set.
    g = bs.greeks(100, 100, 0.20, 1.0, 0.05, "call")
    assert g.price == pytest.approx(10.4506, abs=1e-4)
    assert g.delta == pytest.approx(0.6368, abs=1e-4)
    assert g.gamma == pytest.approx(0.018762, abs=1e-6)
    assert g.vega == pytest.approx(37.524, abs=1e-3)
    assert g.theta == pytest.approx(-6.4140, abs=1e-4)
    assert g.rho == pytest.approx(53.2325, abs=1e-4)
    p = bs.greeks(100, 100, 0.20, 1.0, 0.05, "put")
    assert p.price == pytest.approx(5.5735, abs=1e-4)
    assert p.delta == pytest.approx(-0.3632, abs=1e-4)
    assert p.theta == pytest.approx(-1.6579, abs=1e-4)


def test_normal_cdf_and_pdf() -> None:
    assert bs.cdf(0) == 0.5
    assert bs.cdf(1.96) == pytest.approx(0.9750021, abs=1e-7)
    assert bs.cdf(-8) == pytest.approx(6.22096e-16, rel=1e-4)  # accurate in the tail
    assert bs.pdf(0) == pytest.approx(0.3989423, abs=1e-7)


@pytest.mark.parametrize(("S", "K", "sigma", "tau", "r"), [
    (100, 100, 0.2, 1.0, 0.05), (59000, 60000, 0.55, 1 / 365, 0.0), (42, 40, 0.2, 0.5, 0.1),
    (100, 150, 0.8, 0.02, 0.03), (100, 60, 0.3, 2.0, 0.0),
])
def test_put_call_parity(S, K, sigma, tau, r) -> None:
    call = bs.price(S, K, sigma, tau, r, "call")
    put = bs.price(S, K, sigma, tau, r, "put")
    assert call - put == pytest.approx(S - K * math.exp(-r * tau), rel=1e-10, abs=1e-9)
    # delta parity: call delta − put delta = 1 ; gamma and vega are identical
    gc, gp = bs.greeks(S, K, sigma, tau, r, "call"), bs.greeks(S, K, sigma, tau, r, "put")
    assert gc.delta - gp.delta == pytest.approx(1.0, abs=1e-12)
    assert gc.gamma == pytest.approx(gp.gamma) and gc.vega == pytest.approx(gp.vega)


@pytest.mark.parametrize("kind", ["call", "put"])
@pytest.mark.parametrize(("S", "K", "sigma", "tau", "r"), [
    (100, 100, 0.2, 1.0, 0.05), (59000, 59500, 0.6, 2 / 365, 0.0), (80, 100, 0.35, 0.25, 0.02),
])
def test_greeks_match_finite_differences(kind, S, K, sigma, tau, r) -> None:
    g = bs.greeks(S, K, sigma, tau, r, kind)
    h = S * 1e-4

    def v(s=S, vol=sigma, t=tau, rate=r):
        return bs.price(s, K, vol, t, rate, kind)

    assert g.delta == pytest.approx((v(s=S + h) - v(s=S - h)) / (2 * h), rel=1e-6, abs=1e-9)
    assert g.gamma == pytest.approx((v(s=S + h) - 2 * v() + v(s=S - h)) / h**2, rel=1e-4, abs=1e-10)
    assert g.vega == pytest.approx((v(vol=sigma + 1e-5) - v(vol=sigma - 1e-5)) / 2e-5, rel=1e-6)
    dt = tau * 1e-5
    assert g.theta == pytest.approx((v(t=tau - dt) - v(t=tau + dt)) / (2 * dt), rel=1e-5)  # dV/dt = −dV/dtau
    assert g.rho == pytest.approx((v(rate=r + 1e-6) - v(rate=r - 1e-6)) / 2e-6, rel=1e-5, abs=1e-6)


@pytest.mark.parametrize("kind", ["call", "put"])
@pytest.mark.parametrize("r", [0.0, 0.05])
def test_pde_terms_sum_to_zero(kind, r) -> None:
    terms = bs.pde_terms(59000, 60000, 0.55, 3 / 365, r, kind)
    scale = abs(terms.theta) + abs(terms.gamma_term)
    assert abs(terms.residual) < 1e-9 * scale
    # with r = 0 the PDE is exactly "theta pays for gamma"
    if r == 0:
        assert terms.carry == 0 and terms.discount == 0
        assert terms.theta == pytest.approx(-terms.gamma_term)


def test_expiry_and_zero_vol_return_intrinsic() -> None:
    assert bs.price(105, 100, 0.2, 0.0) == 5
    assert bs.price(95, 100, 0.2, 0.0) == 0
    assert bs.price(95, 100, 0.2, 0.0, kind="put") == 5
    assert bs.greeks(105, 100, 0.2, 0.0).delta == 1.0
    assert bs.greeks(105, 100, 0.2, 0.0, kind="put").delta == 0.0


def test_implied_vol_round_trip() -> None:
    target = bs.price(59000, 60000, 0.62, 5 / 365)
    assert bs.implied_vol(target, 59000, 60000, 5 / 365) == pytest.approx(0.62, abs=1e-6)
    assert bs.implied_vol(1e9, 100, 100, 1.0) is None


def test_whalley_wilmott_band_scales_as_cube_root() -> None:
    gamma = bs.greeks(100, 100, 0.2, 0.25).gamma
    narrow = bs.whalley_wilmott_band(100, gamma, 0.001, 1.0, 0.25)
    wide = bs.whalley_wilmott_band(100, gamma, 0.008, 1.0, 0.25)
    assert wide == pytest.approx(2 * narrow)  # 8x the cost → 2x the band
    assert bs.whalley_wilmott_band(100, gamma, 0.001, 8.0, 0.25) == pytest.approx(narrow / 2)
    with pytest.raises(ValueError):
        bs.whalley_wilmott_band(100, gamma, 0.001, 0.0, 0.25)
