import { describe, expect, it } from "vitest";
import { binary, cdf, d1d2, greeks, linspace, pdeTerms, pdf, price, probAboveAveraged } from "./bs";

describe("normal distribution", () => {
  it("matches reference values", () => {
    expect(cdf(0)).toBeCloseTo(0.5, 7);
    expect(cdf(1.96)).toBeCloseTo(0.9750021, 6);
    expect(cdf(-1.96)).toBeCloseTo(0.0249979, 6);
    expect(cdf(-6)).toBeGreaterThan(0);
    expect(pdf(0)).toBeCloseTo(0.3989423, 7);
  });
});

describe("Black–Scholes vanilla", () => {
  it("reproduces Hull's textbook example", () => {
    const [d1, d2] = d1d2(42, 40, 0.2, 0.5, 0.1);
    expect(d1).toBeCloseTo(0.7693, 4);
    expect(d2).toBeCloseTo(0.6278, 4);
    expect(price(42, 40, 0.2, 0.5, 0.1, "call")).toBeCloseTo(4.76, 2);
    expect(price(42, 40, 0.2, 0.5, 0.1, "put")).toBeCloseTo(0.81, 2);
  });

  it("reproduces the ATM reference Greeks", () => {
    const g = greeks(100, 100, 0.2, 1, 0.05, "call");
    expect(g.price).toBeCloseTo(10.4506, 3);
    expect(g.delta).toBeCloseTo(0.6368, 4);
    expect(g.gamma).toBeCloseTo(0.018762, 5);
    expect(g.vega).toBeCloseTo(37.524, 2);
    expect(g.theta).toBeCloseTo(-6.414, 3);
    expect(g.rho).toBeCloseTo(53.2325, 2);
  });

  it("satisfies put–call parity", () => {
    for (const [S, K, s, t, r] of [
      [100, 100, 0.2, 1, 0.05],
      [59000, 60000, 0.55, 1 / 365, 0],
      [100, 150, 0.8, 0.02, 0.03],
    ] as const) {
      const lhs = price(S, K, s, t, r, "call") - price(S, K, s, t, r, "put");
      const rhs = S - K * Math.exp(-r * t);
      expect(Math.abs(lhs - rhs)).toBeLessThan(1e-5 * S);
    }
  });

  it("has Greeks that match finite differences", () => {
    const [S, K, s, t, r] = [59000, 59500, 0.6, 2 / 365, 0.01];
    const g = greeks(S, K, s, t, r, "call");
    const h = S * 1e-4;
    const v = (x: number) => price(x, K, s, t, r, "call");
    expect(g.delta).toBeCloseTo((v(S + h) - v(S - h)) / (2 * h), 4); // erfc approximation is good to ~1e-7
    expect(g.gamma).toBeCloseTo((v(S + h) - 2 * v(S) + v(S - h)) / (h * h), 7);
  });

  it("returns intrinsic value at expiry", () => {
    expect(price(105, 100, 0.2, 0)).toBe(5);
    expect(price(95, 100, 0.2, 0, 0, "put")).toBe(5);
    expect(greeks(105, 100, 0.2, 0).delta).toBe(1);
  });
});

describe("PDE decomposition", () => {
  it("sums to approximately zero", () => {
    for (const kind of ["call", "put"] as const) {
      const t = pdeTerms(59000, 60000, 0.55, 3 / 365, 0.04, kind);
      expect(Math.abs(t.residual)).toBeLessThan(1e-6 * (Math.abs(t.theta) + Math.abs(t.gammaTerm)));
    }
  });

  it("is theta against gamma when r = 0", () => {
    const t = pdeTerms(59000, 60000, 0.55, 3 / 365, 0);
    expect(t.carry).toBe(0);
    expect(t.theta).toBeCloseTo(-t.gammaTerm, 6);
  });
});

describe("binary", () => {
  it("prices e^{-rT}·N(d2)", () => {
    const b = binary(42, 40, 0.2, 0.5, 0.1);
    expect(b.prob).toBeCloseTo(0.7349, 3);
    expect(b.price).toBeCloseTo(0.6991, 3);
  });

  it("has Greeks that match finite differences", () => {
    const [S, K, s, t, r] = [59000, 59100, 0.55, 1 / 8760, 0.02];
    const b = binary(S, K, s, t, r);
    const h = S * 1e-5;
    const v = (x: number, tt = t, vol = s) => binary(x, K, vol, tt, r).price;
    expect(b.delta).toBeCloseTo((v(S + h) - v(S - h)) / (2 * h), 7);
    expect(b.vega).toBeCloseTo((v(S, t, s + 1e-5) - v(S, t, s - 1e-5)) / 2e-5, 4);
    const dt = t * 1e-4;
    expect(b.theta / ((v(S, t - dt) - v(S, t + dt)) / (2 * dt))).toBeCloseTo(1, 3);
  });

  it("is less uncertain when the settlement is averaged", () => {
    const plain = probAboveAveraged(59000, 59100, 0.6, 900, 0);
    const averaged = probAboveAveraged(59000, 59100, 0.6, 900, 60);
    expect(averaged).toBeLessThan(plain);
    expect(probAboveAveraged(59000, 59100, 0.6, 900, 60)).toBeCloseTo(probAboveAveraged(59000, 59100, 0.6, 860, 0), 10);
  });
});

describe("linspace", () => {
  it("includes both ends", () => {
    expect(linspace(0, 1, 5)).toEqual([0, 0.25, 0.5, 0.75, 1]);
    expect(linspace(3, 9, 1)).toEqual([3]);
  });
});
