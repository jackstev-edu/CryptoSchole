/**
 * Black–Scholes in the browser, for the Lab page. Mirrors backend/cryptoschole/pricing.
 * S spot, K strike, sigma annualized vol, tau time to expiry in YEARS, r rate.
 */

export type OptionKind = "call" | "put";

const SQRT_2PI = Math.sqrt(2 * Math.PI);

export function pdf(x: number): number {
  return Math.exp(-0.5 * x * x) / SQRT_2PI;
}

/** Complementary error function, fractional error < 1.2e-7 everywhere (Numerical Recipes erfcc). */
export function erfc(x: number): number {
  const z = Math.abs(x);
  const t = 1 / (1 + 0.5 * z);
  const poly =
    -z * z -
    1.26551223 +
    t *
      (1.00002368 +
        t *
          (0.37409196 +
            t *
              (0.09678418 +
                t * (-0.18628806 + t * (0.27886807 + t * (-1.13520398 + t * (1.48851587 + t * (-0.82215223 + t * 0.17087277))))))));
  const r = t * Math.exp(poly);
  return x >= 0 ? r : 2 - r;
}

/** Standard normal distribution function. */
export function cdf(x: number): number {
  return 0.5 * erfc(-x / Math.SQRT2);
}

export function d1d2(S: number, K: number, sigma: number, tau: number, r = 0): [number, number] {
  const vol = sigma * Math.sqrt(tau);
  const d1 = (Math.log(S / K) + (r + 0.5 * sigma * sigma) * tau) / vol;
  return [d1, d1 - vol];
}

export function price(S: number, K: number, sigma: number, tau: number, r = 0, kind: OptionKind = "call"): number {
  if (tau <= 0 || sigma <= 0) {
    const fwd = S - K * Math.exp(-r * Math.max(tau, 0));
    return kind === "call" ? Math.max(fwd, 0) : Math.max(-fwd, 0);
  }
  const [d1, d2] = d1d2(S, K, sigma, tau, r);
  const disc = Math.exp(-r * tau);
  return kind === "call" ? S * cdf(d1) - K * disc * cdf(d2) : K * disc * cdf(-d2) - S * cdf(-d1);
}

export interface Greeks {
  price: number;
  delta: number;
  gamma: number;
  /** per 1.00 of vol */
  vega: number;
  /** dV/dt per YEAR */
  theta: number;
  rho: number;
}

export function greeks(S: number, K: number, sigma: number, tau: number, r = 0, kind: OptionKind = "call"): Greeks {
  if (tau <= 0 || sigma <= 0) {
    const itm = kind === "call" ? S > K : S < K;
    return { price: price(S, K, sigma, tau, r, kind), delta: itm ? (kind === "call" ? 1 : -1) : 0, gamma: 0, vega: 0, theta: 0, rho: 0 };
  }
  const [d1, d2] = d1d2(S, K, sigma, tau, r);
  const disc = Math.exp(-r * tau);
  const root = Math.sqrt(tau);
  const gamma = pdf(d1) / (S * sigma * root);
  const vega = S * pdf(d1) * root;
  const decay = (-S * pdf(d1) * sigma) / (2 * root);
  if (kind === "call") {
    return { price: price(S, K, sigma, tau, r, kind), delta: cdf(d1), gamma, vega, theta: decay - r * K * disc * cdf(d2), rho: K * tau * disc * cdf(d2) };
  }
  return { price: price(S, K, sigma, tau, r, kind), delta: cdf(d1) - 1, gamma, vega, theta: decay + r * K * disc * cdf(-d2), rho: -K * tau * disc * cdf(-d2) };
}

export interface PDETerms {
  theta: number;
  /** r·S·Δ */
  carry: number;
  /** ½σ²S²Γ */
  gammaTerm: number;
  /** −r·V */
  discount: number;
  residual: number;
}

/** The four terms of the Black–Scholes PDE; their sum is ≈ 0. */
export function pdeTerms(S: number, K: number, sigma: number, tau: number, r = 0, kind: OptionKind = "call"): PDETerms {
  const g = greeks(S, K, sigma, tau, r, kind);
  const carry = r * S * g.delta;
  const gammaTerm = 0.5 * sigma * sigma * S * S * g.gamma;
  const discount = -r * g.price;
  return { theta: g.theta, carry, gammaTerm, discount, residual: g.theta + carry + gammaTerm + discount };
}

/** Cash-or-nothing binary paying $1 if S_T > K: value e^{-rτ}·N(d2), and its Greeks. */
export interface BinaryGreeks {
  price: number;
  prob: number;
  delta: number;
  gamma: number;
  vega: number;
  theta: number;
}

export function binary(S: number, K: number, sigma: number, tau: number, r = 0): BinaryGreeks {
  if (tau <= 0 || sigma <= 0) {
    const p = S > K ? 1 : 0;
    return { price: p, prob: p, delta: 0, gamma: 0, vega: 0, theta: 0 };
  }
  const [d1, d2] = d1d2(S, K, sigma, tau, r);
  const disc = Math.exp(-r * tau);
  const root = Math.sqrt(tau);
  const density = disc * pdf(d2);
  const prob = cdf(d2);
  // dV/dt = r·V − e^{-rτ}·φ(d2)·∂d2/∂τ   with ∂d2/∂τ = (r − σ²/2)/(σ√τ) − d2/(2τ)
  const dd2dTau = (r - 0.5 * sigma * sigma) / (sigma * root) - d2 / (2 * tau);
  return {
    price: disc * prob,
    prob,
    delta: density / (S * sigma * root),
    gamma: (-density * d1) / (S * S * sigma * sigma * tau),
    vega: (-density * d1) / sigma,
    theta: r * disc * prob - density * dd2dTau,
  };
}

/**
 * Probability that the average of the final `w` seconds is above K (Kalshi settlement).
 * Uses the effective variance σ²(τ − 2w/3); tauSeconds must be ≥ w.
 */
export function probAboveAveraged(S: number, K: number, sigma: number, tauSeconds: number, w = 60): number {
  const YEAR = 365 * 24 * 3600;
  const eff = Math.max(tauSeconds - (2 * w) / 3, 1e-9);
  const v = (sigma * sigma * eff) / YEAR;
  return cdf((Math.log(S / K) - 0.5 * v) / Math.sqrt(v));
}

/** Evenly spaced numbers, inclusive. */
export function linspace(lo: number, hi: number, n: number): number[] {
  if (n < 2) return [lo];
  const step = (hi - lo) / (n - 1);
  return Array.from({ length: n }, (_, i) => lo + i * step);
}
